"""Leitura da câmera numa thread, guardando só o quadro mais recente.

Sem isso, quando o processamento é mais lento que a câmera, os quadros se acumulam e a
imagem analisada fica atrasada. Aceita câmera de rede (rtsp://...), webcam (índice "0")
ou arquivo de vídeo.

Câmera RTSP com o ffmpeg instalado (App do HA): o ffmpeg decodifica na placa de vídeo (VAAPI),
reduz a imagem e o número de quadros por segundo e entrega as imagens prontas. Assim dá para
ler a câmera direto, mesmo em HEVC de 3 MP a 30 quadros, sem pesar no processador e sem o atraso
de uma conversão intermediária (o go2rtc convertendo para 5 quadros atrasava a imagem uns 3 s).
Se a placa de vídeo falhar, o ffmpeg decodifica no processador; sem ffmpeg, fica o OpenCV.
"""

from __future__ import annotations

import functools
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import deque

import cv2
import numpy as np

from ..i18n import joined, t
from ..log import log, note
from .compact import CompactImage

OPEN_TIMEOUT_MS = 10000  # limite para abrir o stream
READ_TIMEOUT_MS = 10000  # limite para cada leitura (stream travado não prende a thread)
NO_FRAME_RECONNECT = 15.0  # s sem nenhum quadro bom: fecha e reconecta
# no começo de cada conexão, até a primeira imagem-chave, o decodificador entrega imagens de uma cor
# só (verdes), que davam "Pouca luz" falso por alguns segundos: são descartadas. A imagem boa vem em até
# ~3 s ou não vem mais: em uso, 29 de 198 aberturas ficaram lisas até o stream fechar, com as imagens
# chegando no ritmo. Por isso, lisa por BLANK_PATIENCE s (o dobro a cada nova tentativa, para a câmera que
# demora a mandar imagem-chave), o App reabre o stream.
BLANK_PATIENCE = 5.0
MAX_BLANK_PATIENCE = 40.0
COLOR_TIMEOUT = 1.0  # s de espera pelo padrão de cor da primeira imagem
BLANK_TRIES = 2  # lisa mas não verde depois de tantas tentativas: é a cena mesmo (lente tampada), e passa


def blank_patience(tries: int) -> float:
    """Quanto esperar por uma imagem de verdade, depois de `tries` conexões seguidas só com imagem lisa."""
    return min(BLANK_PATIENCE * 2 ** min(tries, 10), MAX_BLANK_PATIENCE)


Image = np.ndarray | CompactImage  # em BGR, ou como sai da placa de vídeo


class BlankVideo(Exception):
    """O ffmpeg só entrega imagem lisa: o decodificador não se recupera sozinho, é preciso reabrir."""


def pixels(frame: Image) -> np.ndarray:
    """Amostra da imagem: um pixel a cada 16 (todos, se ela for pequena)."""
    step = 16 if min(frame.shape[:2]) >= 160 else 1
    if isinstance(frame, CompactImage):
        return frame.sample(max(step, 2)).reshape(-1, 3).astype(np.int16)
    return frame[::step, ::step].reshape(-1, 3).astype(np.int16)


def green(frame: Image) -> bool:
    """Quase tudo verde puro (Y, U e V zerados): imagem vazia do decodificador, nunca uma cena."""
    b, g, r = pixels(frame).T
    return bool(((b < 20) & (r < 20) & (g > 100)).mean() > 0.8)


def blank(frame: Image) -> bool:
    """Imagem vazia do decodificador (ainda sem imagem-chave): verde puro ou de uma cor só.

    A imagem vazia vem com Y, U e V zerados, que em BGR é (0, ~135, 0): verde puro, às vezes com
    pedaços da cena. Uma cena de verdade nunca tem quase tudo verde puro nem uma cor só.
    """
    if float(pixels(frame).std(axis=0).max()) < 2.0:  # uma cor só (em cada canal)
        return True
    return green(frame)


MAX_FAILED_READS = 100  # leituras seguidas com falha antes de reconectar
FIRST_RETRY = 5  # s até tentar de novo; dobra a cada falha
MAX_RETRY = 120  # s (não martela o go2rtc nem a câmera)
MAX_WIDTH = 1920  # largura máxima das imagens entregues pelo ffmpeg (a câmera de 3 MP tem 2304)
RENDER_DEVICE = '/dev/dri/renderD128'  # placa de vídeo para o ffmpeg (VAAPI)
# a saída do ffmpeg ("Video: rawvideo (...), bgr24(...), 1920x1080 ..."): largura e altura das imagens
OUTPUT_SIZE = re.compile(r'rawvideo\b.*?\b(\d{1,5})x(\d{1,5})\b')
CREDENTIALS = re.compile(r'(\w+://)\S*@')  # usuário e senha numa URL (rtsp://admin:senha@...)


def hide_password(text: str) -> str:
    """Tira usuário e senha das URLs antes de ir para o log (a URL direta da câmera tem a senha)."""
    return CREDENTIALS.sub(r'\1***@', text)


# showinfo: o número e o horário (no relógio da câmera) de cada imagem entregue
SHOWINFO = re.compile(r'Parsed_showinfo.*?\bn:\s*(\d+)\s+pts:\s*(-?\d+)\s+pts_time:\s*(-?[\d.]+(?:e[+-]?\d+)?)')
# a base de tempo do pts. O pts_time não serve: o ffmpeg do Debian (5.1) o escreve com 6 algarismos, então
# ele passa a segundos inteiros aos 100 mil s de conexão (27,8 h) e a "1e+06" aos 11,6 dias
TIME_BASE = re.compile(r'Parsed_showinfo.*?config in time_base:\s*(\d+)/(\d+)')
# o padrão de cor das imagens entregues, que a conversão de nv12 para BGR precisa seguir
IMAGE_COLOR = re.compile(r'Parsed_showinfo.*?color_range:(\S+) color_space:(\S+)')
HARDWARE_ERROR = ('vaapi', 'hwaccel', 'hardware', 'va_', 'libva', 'hwdownload', 'device creation')


def ffmpeg_command(source: str, fps: float, max_width: int = MAX_WIDTH, hardware: bool = True,
                   device: str = RENDER_DEVICE, gpu_scale: bool = False,
                   compact: bool = False) -> list[str]:
    """Linha de comando do ffmpeg: lê a câmera e entrega imagens BGR cruas, já reduzidas, na saída.

    Na placa de vídeo, ela decodifica e as imagens ficam nela até o filtro de quadros descartar as
    que sobram. Com `gpu_scale`, a placa de vídeo também reduz a imagem, e só a imagem pronta vem
    para a memória. Sem ele, a imagem inteira vem para a memória e é reduzida no processador: no
    J4125 isso gastava quase um núcleo por câmera de 3 MP. Nem todo driver reduz: o iHD, padrão do
    J4125, recusa ("the requested VAProfile is not supported"); o i965 aceita.

    Os quadros que sobram são descartados com `select` (pega um quadro se já passou o intervalo
    desde o último), e não com o filtro `fps`: este segura as imagens para alinhar o ritmo pelo
    horário do vídeo, e o principal da iM4 chegava ~3 s atrasado (medido pelo relógio na imagem
    contra o relógio da câmera; com `select`, menos de 1 s, o mesmo que sem filtro nenhum).

    Sem `-fflags nobuffer`: ele joga fora o que chega enquanto o ffmpeg analisa o vídeo, e com isso a
    primeira imagem-chave. O decodificador começava sem base e esperava a próxima, 4 s depois. Medido na
    iM4 (27/12/2026): primeira imagem em 4,4 s com ele e em 1,8 s sem, com o mesmo atraso depois.

    `-fpsprobesize 0`: sem ele, o ffmpeg só entrega a primeira imagem depois de contar vários quadros para
    estimar o ritmo do vídeo, que aqui não serve para nada (quem escolhe os quadros é o `select`). Medido
    na iM4 (27/12/2026), decodificando no processador: 0,43 s até a primeira imagem, contra 1,05 s.

    A imagem que sai da placa (nv12) passa por yuv420p antes de virar BGR: a conversão direta de
    nv12 para BGR do ffmpeg tinge a imagem (azul +2, vermelho -2). Com o infravermelho ligado, a
    imagem cinza da câmera chegava com cor 2,0 e o App não reconhecia o infravermelho (o limite é
    1,0); passando por yuv420p, a mesma imagem chega com cor 0,0.

    Com `compact` e `gpu_scale`, a imagem vai em nv12, como sai da placa: o App converte só o rosto.
    """
    cmd = ['ffmpeg', '-hide_banner', '-nostdin', '-nostats', '-loglevel', 'info']
    if source.startswith('rtsp'):
        cmd += ['-rtsp_transport', 'tcp', '-timeout', str(READ_TIMEOUT_MS * 1000), '-fpsprobesize', '0']
    cmd += ['-flags', 'low_delay']
    width = f'min(iw\\,{max_width})'  # nunca aumenta a imagem (a vírgula escapada é do filtro)
    keep, times = pick_frames(fps), times_filter()
    if hardware:
        cmd += ['-hwaccel', 'vaapi', '-hwaccel_device', device, '-hwaccel_output_format', 'vaapi']
        if gpu_scale and compact:
            video = f'{keep},scale_vaapi=w={width}:h=-2:format=nv12,hwdownload,format=nv12,{times}'
        elif gpu_scale:
            video = f'{keep},scale_vaapi=w={width}:h=-2:format=nv12,hwdownload,format=nv12,{TRUE_COLOR},{times}'
        else:
            video = f'{keep},hwdownload,format=nv12,scale=w={width}:h=-2,{TRUE_COLOR},{times}'
    else:
        video = f'{keep},scale=w={width}:h=-2,{times}'
    # passthrough: cada quadro escolhido sai na hora, sem o ffmpeg repetir ou segurar quadros
    return cmd + ['-i', source, '-an', '-vf', video, '-fps_mode', 'passthrough',
                  '-pix_fmt', 'nv12' if hardware and gpu_scale and compact else 'bgr24', '-f', 'rawvideo', 'pipe:1']


TRUE_COLOR = 'format=yuv420p'  # nv12 direto para BGR tinge a imagem cinza (veja ffmpeg_command)


@functools.lru_cache(maxsize=1)
def times_filter() -> str:
    """Filtro que escreve o número e o horário de cada imagem, sem a soma de verificação dos pixels.

    A soma vem ligada, percorre a imagem inteira e não serve para nada aqui: cerca de 1 dos 2,9 ms de CPU
    de cada imagem 1920x1080, medido num notebook. Um ffmpeg que não tenha a opção se recusaria a abrir o
    vídeo, então ela só entra se ele disser que tem.
    """
    try:
        text = subprocess.run(['ffmpeg', '-hide_banner', '-h', 'filter=showinfo'], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, errors='replace', timeout=15).stdout
    except (OSError, subprocess.SubprocessError):
        text = ''
    return 'showinfo=checksum=0' if re.search(r'^\s*checksum\s', text, re.MULTILINE) else 'showinfo'


def pick_frames(fps: float) -> str:
    """Filtro que deixa passar até `fps` quadros por segundo, sem atrasar nenhum.

    Pega o primeiro quadro e depois cada quadro que chega com pelo menos 95% do intervalo desde o
    último escolhido (a folga evita perder um quadro por variação pequena no horário).
    """
    return f"select='isnan(prev_selected_t)+gte(t-prev_selected_t\\,{0.95 / fps:.3f})'"


def output_size(line: str) -> tuple[int, int] | None:
    """Largura e altura das imagens, da linha do ffmpeg que descreve a saída."""
    match = OUTPUT_SIZE.search(line)
    return (int(match.group(1)), int(match.group(2))) if match else None


def hardware_failed(messages: list[str]) -> bool:
    """O ffmpeg parou por causa da placa de vídeo (e não por câmera fora do ar)."""
    text = ' '.join(messages).lower()
    return any(word in text for word in HARDWARE_ERROR)


def process_cpu_seconds(pid: int | str = 'self') -> float | None:
    """CPU gasta até agora por um processo (todas as threads), em segundos; None fora do Linux."""
    try:
        with open(f'/proc/{pid}/stat') as f:
            fields = f.read().rsplit(')', 1)[1].split()
        return (int(fields[11]) + int(fields[12])) / os.sysconf('SC_CLK_TCK')  # utime + stime
    except (OSError, ValueError, IndexError, AttributeError):
        return None


@functools.lru_cache(maxsize=1)
def video_card_drivers() -> tuple[tuple[str, str, bool], ...]:
    """Drivers da placa de vídeo (vainfo): (driver, linha de resumo, se redimensiona); '' é o padrão."""
    if not shutil.which('vainfo') or not os.path.exists(RENDER_DEVICE):
        return ()
    return tuple(_probe_driver(driver) for driver in ('', 'iHD', 'i965'))


def _probe_driver(driver: str) -> tuple[str, str, bool]:
    label = driver or t('padrão')
    env = dict(os.environ, **({'LIBVA_DRIVER_NAME': driver} if driver else {}))
    try:
        out = subprocess.run(['vainfo', '--display', 'drm', '--device', RENDER_DEVICE], env=env,
                             capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return driver, joined(': ', (label, str(exc))), False
    lines = (out.stdout + out.stderr).splitlines()
    name = next((ln.split(':', 1)[1].strip() for ln in lines if 'Driver version' in ln), None)
    if name is None:
        last = next((ln for ln in reversed(lines) if ln.strip()), t('sem mensagem'))
        return driver, t('{label}: não abriu ({last})', label=label, last=last), False
    hevc = any('VAProfileHEVCMain' in ln and 'VLD' in ln for ln in lines)
    h264 = any('H264' in ln and 'VLD' in ln for ln in lines)
    scale = any('VAEntrypointVideoProc' in ln for ln in lines)
    yes_no = {True: t('sim'), False: t('não')}
    return driver, t('{label}: {name}; decodifica HEVC {hevc}, H.264 {h264}; redimensiona {scale}', label=label, name=name, hevc=yes_no[hevc],
                     h264=yes_no[h264], scale=yes_no[scale]), scale


def video_card_report() -> list[str]:
    """Uma linha por driver da placa de vídeo, para o log."""
    return [line for _, line, _ in video_card_drivers()]


def scaling_driver() -> str | None:
    """Driver que reduz a imagem na placa de vídeo ('' = o padrão já reduz); None se nenhum reduz."""
    return next((driver for driver, _, scale in video_card_drivers() if scale), None)


class _FfmpegMessages:
    """Lê as mensagens do ffmpeg (senão o cano enche e ele trava): o tamanho da saída e as últimas linhas."""

    def __init__(self) -> None:
        self.size: tuple[int, int] | None = None
        self.size_ready = threading.Event()
        self.color: tuple[bool, str] | None = None  # (faixa inteira 0-255, padrão) das imagens
        self.color_ready = threading.Event()
        self.tail: deque[str] = deque(maxlen=25)
        self.pts: dict[int, float] = {}  # número da imagem -> horário dela no vídeo (s)

    def drain(self, stream) -> None:
        output, time_base = False, None
        for raw in iter(stream.readline, b''):
            line = raw.decode(errors='replace').strip()
            if not line:
                continue
            if (info := SHOWINFO.search(line)) is not None:  # uma linha por imagem: fora das mensagens
                pts = int(info.group(2)) * time_base if time_base else float(info.group(3))
                self.pts[int(info.group(1))] = pts
                if len(self.pts) > 300:
                    del self.pts[min(self.pts)]
                continue
            if (base := TIME_BASE.search(line)) is not None and int(base.group(2)):
                time_base = int(base.group(1)) / int(base.group(2))
            if self.color is None and (found := IMAGE_COLOR.search(line)) is not None:
                self.color = (found.group(1) == 'pc', found.group(2))
                self.color_ready.set()
            if 'Parsed_showinfo' in line:  # uma linha de cor por imagem: tiraria os erros da lista
                continue
            self.tail.append(line)
            output = output or line.startswith('Output #0')
            if output and self.size is None and (size := output_size(line)):
                self.size = size
                self.size_ready.set()
        self.size_ready.set()  # o ffmpeg terminou: ninguém espera mais pelo tamanho nem pela cor
        self.color_ready.set()


def open_webcam(index: int) -> cv2.VideoCapture:
    return cv2.VideoCapture(index, cv2.CAP_DSHOW if sys.platform == 'win32' else cv2.CAP_ANY)


class Camera:
    def __init__(self, source: str, webcam_size: tuple[int, int] = (640, 480), max_fps: float = 5.0,
                 compact: bool = False) -> None:
        self.source = source
        self.compact = compact  # entrega CompactImage em vez de BGR, se a placa de vídeo reduzir a imagem
        self.is_webcam = source.isdigit()
        self.max_fps = max_fps  # só vale com o ffmpeg (o OpenCV entrega todos os quadros)
        # câmera RTSP com ffmpeg instalado: ffmpeg na placa de vídeo, se houver uma
        self.use_ffmpeg = source.startswith('rtsp') and shutil.which('ffmpeg') is not None
        self.hardware = os.path.exists(RENDER_DEVICE)
        # driver que também reduz a imagem na placa de vídeo (None: reduz no processador)
        self.scale_driver = scaling_driver() if self.use_ffmpeg and self.hardware else None
        self._proc: subprocess.Popen | None = None
        self._cpu_mark: tuple[int, float, float] | None = None  # (pid, CPU gasto, hora) da última medida
        self.frame_time = 0.0  # quando a imagem atual foi filmada, no relógio monotônico (com o ffmpeg)
        self._blank_since: float | None = None  # começo da imagem lisa nesta conexão
        self._clock_base: float | None = None  # chegada - horário no vídeo da imagem que chegou mais rápido
        self._blank_tries = 0  # conexões seguidas que só deram imagem lisa
        self._delays: list[float] = []  # atraso de cada imagem desde a última medida (s)
        self.webcam_size = webcam_size
        self.status = t('Conectando...')
        self.connected = False
        self.frame: Image | None = None
        self.seq = 0
        self.cond = threading.Condition()
        self.running = True
        if not self.is_webcam:
            os.environ.setdefault('OPENCV_FFMPEG_CAPTURE_OPTIONS', 'rtsp_transport;tcp')
        threading.Thread(target=self._loop, name='receber imagens', daemon=True).start()

    def _open(self) -> cv2.VideoCapture | None:
        if self.is_webcam:
            cap = open_webcam(int(self.source))
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter.fourcc(*'MJPG'))
            # 640x480: a webcam entrega 30 fps; em 1280x720 cai para 5 fps
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.webcam_size[0])
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.webcam_size[1])
        else:
            cap = cv2.VideoCapture(
                self.source,
                cv2.CAP_FFMPEG,
                [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, OPEN_TIMEOUT_MS, cv2.CAP_PROP_READ_TIMEOUT_MSEC, READ_TIMEOUT_MS],
            )
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        if cap.isOpened():
            return cap
        cap.release()
        return None

    def _loop(self) -> None:
        if self.use_ffmpeg:
            self._ffmpeg_loop()
            return
        wait = FIRST_RETRY
        while self.running:
            cap = self._open()
            if cap is None:
                self.status = t('Câmera indisponível, nova tentativa em {wait} s', wait=wait)
                log(self.status)
                time.sleep(wait)
                wait = min(wait * 2, MAX_RETRY)
                continue
            note('Câmera conectada')
            self.status, self.connected, wait = t('Conectado'), True, FIRST_RETRY
            failures, last_ok = 0, time.monotonic()
            while self.running and failures < MAX_FAILED_READS and time.monotonic() - last_ok < NO_FRAME_RECONNECT:
                ok, frame = cap.read()
                if not ok:
                    failures += 1
                    time.sleep(0.02)
                    continue
                failures, last_ok = 0, time.monotonic()
                with self.cond:
                    self.frame, self.seq = frame, self.seq + 1
                    self.cond.notify_all()
            self._disconnected()
            cap.release()
            if self.running:
                self.status = t('Vídeo parou, reconectando')
                log(self.status)
                time.sleep(wait)

    def _ffmpeg_loop(self) -> None:
        wait = FIRST_RETRY
        while self.running:
            try:
                frames, messages = self._run_ffmpeg()
            except BlankVideo as e:
                self._disconnected()
                self._blank_tries += 1
                self.status = t('Vídeo sem imagem, reconectando')
                log(joined(': ', (self.status, e.args[0])))
                time.sleep(1.0)
                continue
            except Exception as e:  # noqa: BLE001 - ex.: sem memória para abrir o ffmpeg; sem isto a câmera nunca mais voltava
                frames, messages = 0, [f'{type(e).__name__}: {e}']
            self._disconnected()
            if not self.running:
                return
            detail = hide_password(messages[-1]) if messages else t('sem detalhe')
            if frames == 0 and self.scale_driver is not None and hardware_failed(messages):
                self.scale_driver = None  # tenta de novo reduzindo a imagem no processador
                log(t('Placa de vídeo não reduziu a imagem; reduzindo no processador. Últimas mensagens do ffmpeg:'))
                for line in messages:
                    log(f'  ffmpeg: {hide_password(line)}')
                continue
            if frames == 0 and self.hardware and hardware_failed(messages):
                self.hardware = False  # tenta de novo já no processador
                log(t('Placa de vídeo não decodificou a câmera; usando o processador. Últimas mensagens do ffmpeg:'))
                for line in messages:
                    log(f'  ffmpeg: {hide_password(line)}')
                continue
            if frames == 0:
                if detail.startswith('Stream #'):  # o ffmpeg só descreveu o vídeo: a conexão abriu, e nada veio
                    detail = t('a câmera respondeu, mas não enviou nenhuma imagem')
                self.status = t('Câmera indisponível, nova tentativa em {wait} s', wait=wait)
                log(joined('', (self.status, ' (', detail, ')')))
                time.sleep(wait)
                wait = min(wait * 2, MAX_RETRY)
                continue
            wait = FIRST_RETRY
            self.status = t('Vídeo parou, reconectando')
            log(joined('', (self.status, ' (', detail, ')')))
            time.sleep(wait)

    def _disconnected(self) -> None:
        """Sem vídeo: a última imagem deixa de valer (senão o rosto de quem estava nela seria usado para
        reconhecer quem aparecesse no mesmo lugar até a câmera voltar)."""
        self.connected = False
        with self.cond:
            self.frame = None

    def _run_ffmpeg(self) -> tuple[int, list[str]]:
        """Roda o ffmpeg até a câmera parar: quantas imagens chegaram e as últimas mensagens dele."""
        gpu_scale = self.hardware and self.scale_driver is not None
        cmd = ffmpeg_command(self.source, self.max_fps, hardware=self.hardware, gpu_scale=gpu_scale,
                             compact=self.compact)
        compact = self.compact and gpu_scale
        opened = time.monotonic()
        env = dict(os.environ, LIBVA_DRIVER_NAME=self.scale_driver) if gpu_scale and self.scale_driver else None
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        self._proc = proc
        messages = _FfmpegMessages()
        threading.Thread(target=messages.drain, args=(proc.stderr,), name='horários das imagens', daemon=True).start()
        last_ok = [time.monotonic()]  # nunca o relógio do sistema, que o NTP adianta ou atrasa

        def watchdog() -> None:  # câmera travada sem fechar a conexão: fecha e reconecta
            while proc.poll() is None:
                time.sleep(1.0)
                if not self.running or time.monotonic() - last_ok[0] > NO_FRAME_RECONNECT:
                    proc.kill()

        threading.Thread(target=watchdog, daemon=True).start()
        frames, delivered = 0, 0
        self._blank_since = self._clock_base = None
        try:
            messages.size_ready.wait(OPEN_TIMEOUT_MS / 1000 + NO_FRAME_RECONNECT)
            if messages.size is None:
                return 0, list(messages.tail)
            width, height = messages.size
            size = CompactImage.size(width, height) if compact else width * height * 3
            while self.running:
                buf = self._read_image(proc.stdout, size)
                if buf is None:
                    return frames, list(messages.tail)
                if compact:
                    if frames == 0:  # escrito junto com a primeira imagem
                        messages.color_ready.wait(COLOR_TIMEOUT)
                    frame: Image = CompactImage(buf, width, height, *(messages.color or (False, '')))
                else:
                    frame = np.frombuffer(buf, np.uint8).reshape(height, width, 3)
                last_ok[0] = arrived = time.monotonic()
                self._stamp(messages.pts.pop(frames, None), arrived)
                frames += 1
                if self._still_blank(frame, arrived, frames, messages) and delivered == 0:
                    continue  # ainda sem imagem-chave
                delivered += 1
                if delivered == 1:
                    note(f'Câmera conectada (ffmpeg decodificando {self._decoder(gpu_scale)}, {width}x{height}, '
                        f'{self._color_text(messages.color) if compact else ""}até {self.max_fps:g} quadros/s), abriu em {arrived - opened:.1f} s')
                    self.status, self.connected = t('Conectado'), True
                with self.cond:
                    self.frame, self.seq = frame, self.seq + 1
                    self.cond.notify_all()
            return frames, list(messages.tail)
        finally:
            proc.kill()
            proc.wait()

    @staticmethod
    def _color_text(color: tuple[bool, str] | None) -> str:
        if color is None:
            return 'formato compacto, cor não informada, '
        return f'formato compacto, cor {color[1]} {"0-255" if color[0] else "16-235"}, '

    @staticmethod
    def _read_image(stdout, size: int) -> bytearray | None:
        """Uma imagem inteira da saída do ffmpeg; None se ele terminou."""
        buf = bytearray(size)
        view, got = memoryview(buf), 0
        while got < size:
            n = stdout.readinto(view[got:])
            if not n:
                return None
            got += n
        return buf

    def _stamp(self, pts: float | None, arrived: float) -> None:
        """Quando a imagem foi filmada (`frame_time`), pelo horário dela no vídeo."""
        if pts is None:
            self.frame_time = arrived
            return
        # o relógio do vídeo anda junto com o real: chegada - horário no vídeo só cresce
        # quando as imagens chegam atrasadas. A imagem que chegou mais rápido é a referência.
        base = arrived - pts
        self._clock_base = base if self._clock_base is None else min(self._clock_base, base)
        self.frame_time = self._clock_base + pts
        self._delays.append(arrived - self.frame_time)

    def _still_blank(self, frame: Image, arrived: float, frames: int, messages: _FfmpegMessages) -> bool:
        """Imagem lisa que ainda pode virar imagem boa; lisa por tempo demais, manda reabrir (BlankVideo)."""
        if not blank(frame):
            self._blank_since, self._blank_tries = None, 0
            return False
        if self._blank_tries >= BLANK_TRIES and not green(frame):
            return False  # é a cena mesmo (lente tampada)
        if self._blank_since is None:
            self._blank_since = arrived
        lasted = arrived - self._blank_since
        if lasted >= blank_patience(self._blank_tries) and frames > 1:
            color = ', '.join(f'{v:.0f}' for v in pixels(frame).mean(axis=0))
            kind = t('verde') if green(frame) else t('de uma cor só')
            last = ' | '.join(hide_password(m) for m in list(messages.tail)[-3:])
            raise BlankVideo(t('imagem {kind} (BGR {color}) por {lasted:.0f} s, em {frames} imagens. Últimas mensagens do ffmpeg: {last}', kind=kind, color=color,
                               lasted=lasted, frames=frames, last=last))
        return True

    def _decoder(self, gpu_scale: bool) -> str:
        """Onde o ffmpeg decodifica, para o log."""
        if not self.hardware:
            return 'no processador'
        where = 'na placa de vídeo, ' + ('reduzindo nela' if gpu_scale else 'reduzindo no processador')
        return where + (f' (driver {self.scale_driver})' if gpu_scale and self.scale_driver else '')

    def take_delay(self) -> tuple[float, float] | None:
        """Atraso das imagens desde a última chamada: (médio, máximo) em s; None sem medida.

        É o atraso a mais em relação à imagem que chegou mais rápido desde a conexão: mostra o vídeo
        ficando para trás (rede lenta, retransmissões), não a demora fixa da câmera.
        """
        delays, self._delays = self._delays, []
        return (sum(delays) / len(delays), max(delays)) if delays else None

    @property
    def pid(self) -> int | None:
        """O processo do ffmpeg, se está rodando."""
        proc = self._proc
        return proc.pid if proc is not None and proc.poll() is None else None

    def ffmpeg_cpu(self) -> float | None:
        """CPU do ffmpeg desde a última chamada, em % de um núcleo (None sem ffmpeg ou na primeira medida)."""
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return None
        spent, now = process_cpu_seconds(proc.pid), time.time()
        if spent is None:
            return None
        mark, self._cpu_mark = self._cpu_mark, (proc.pid, spent, now)
        if mark is None or mark[0] != proc.pid or now <= mark[2]:
            return None
        return 100 * (spent - mark[1]) / (now - mark[2])

    def read(self) -> tuple[Image | None, int]:
        """Quadro mais recente e o número dele, sem esperar."""
        with self.cond:
            return self.frame, self.seq

    def wait(self, last_seq: int, timeout: float = 2.0) -> tuple[Image | None, int]:
        """Espera um quadro mais novo que `last_seq` (até `timeout` s)."""
        with self.cond:
            self.cond.wait_for(lambda: self.seq > last_seq or not self.running, timeout=timeout)
            return self.frame, self.seq

    def stop(self) -> None:
        self.running = False
        with self.cond:
            self.cond.notify_all()
