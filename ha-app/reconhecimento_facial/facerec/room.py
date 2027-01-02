"""Os vídeos de um ambiente e o processamento de cada quadro: o mesmo no App do HA e no computador.

Com um stream só, o vídeo (`source`) faz tudo. Com dois (`detect_source`):
- o secundário fica sempre aberto: dita o ritmo, acha e acompanha os rostos, mede o movimento e a
  luz e dá o quadrado do vídeo;
- o principal só abre quando precisa (movimento, rosto, alguém no ambiente, cadastro) e fecha
  depois de DETAIL_IDLE s sem nada disso; com ele aberto, o reconhecimento usa o recorte dele.
  Se o recorte dele para de achar o rosto que o secundário vê com folga (ver STUCK_DETAIL_AFTER),
  o leitor dele travou e é reaberto.
"""

from __future__ import annotations

import dataclasses
import time
from collections.abc import Callable, Sequence

import cv2
import numpy as np

from . import stats
from .engine import DETAIL_IDLE, FrameResult
from .i18n import t
from .log import note, record
from .records import CPU, DELAYS, MINUTES
from .presence import PresenceState
from .cpu_parts import CpuParts
from .vision.camera import Camera, process_cpu_seconds
from .vision.compact import CompactImage, whole
from .vision.dual import SYNC_TOLERANCE, scale_face, stretch

MAIN_MISSING = 15.0  # s com o principal aberto e sem imagem até contar como câmera desconectada
FRAME_GAP = 2.0  # s entre imagens que ainda é o ritmo normal; mais que isso, o App ficou sem ver o ambiente
LONG_MINUTE = 180.0  # s: mais que isso entre dois resumos é tempo com tudo desligado, e não entra na média
IN_VIEW = 1.5  # s desde o último quadro com o rosto para contar como "na imagem agora"


class RoomVideo:
    def __init__(self, camera, engine, fps: float, mirror: bool = False) -> None:
        self.camera, self.engine = camera, engine
        self.fps = fps + 1  # um quadro a mais por segundo do que o App analisa: sempre há um novo
        self.mirror = mirror  # webcam: mostrada espelhada (só com um stream)
        self.video: Camera | None = None  # principal (ou o único stream)
        self.detect: Camera | None = None  # secundário (opção detect_source), sempre aberto
        self.on = False  # reconhecimento do ambiente ligado
        self.main_size: tuple[int, int] | None = None  # altura e largura do principal (última imagem)
        self.main_at = 0.0  # última imagem do principal, ou quando ele foi aberto (relógio monotônico)
        self._detail_since: float | None = None  # desde quando o principal está aberto (só com dois streams)
        self._detail_time = 0.0  # s aberto, até a próxima leitura das estatísticas
        self.last_seq = 0
        # tempo sem imagem não é ausência (ver presence_state); tudo no relógio monotônico
        self.seen_at = 0.0  # último quadro novo que deu para analisar por inteiro
        self.unseen = 0.0  # quanto tempo sem ver o ambiente o último quadro encerrou (0: ritmo normal)
        self.main_image: tuple | None = None  # leitor e número da última imagem nova do principal
        self.main_new_at = 0.0  # quando ela chegou, ou quando o principal foi aberto
        # imagem e rostos do mesmo momento, para a lista e a malha (ver live_faces)
        self._frame: np.ndarray | CompactImage | None = None
        self.faces: list = []
        self.faces_at = 0.0

    def faces_in_view(self, now: float) -> list:
        """Os rostos que estão na imagem agora (`now` no relógio monotônico)."""
        return self.faces if now - self.faces_at < IN_VIEW else []

    # ---------------------------------------------------------- streams ---
    @property
    def pacing(self) -> Camera | None:
        """O stream que fica sempre aberto e dita o ritmo."""
        return self.detect if self.detect is not None else self.video

    @property
    def frame(self) -> np.ndarray | None:
        """A última imagem analisada, em BGR (o principal só é convertido quando alguém pede)."""
        self._frame = whole(self._frame)
        return self._frame

    @frame.setter
    def frame(self, image) -> None:
        self._frame = image

    @property
    def connected(self) -> bool:
        return self.pacing is not None and self.pacing.connected and not self._main_missing()

    def _main_missing(self) -> bool:
        """Dois streams: o secundário acha os rostos, mas sem o principal ninguém é reconhecido (e,
        antes da primeira imagem dele, nada é analisado): o ambiente parecia vazio com gente nele.
        Fechado para economizar não conta: ele reabre no primeiro movimento."""
        if self.detect is None:
            return False
        return self.main_size is None or (self.video is not None and time.monotonic() - self.main_at >= MAIN_MISSING)

    def open(self) -> None:
        note(f'Reconhecimento {self.camera.of_room}: abrindo o vídeo')
        self.on, self.last_seq, self.seen_at = True, 0, time.monotonic()
        if self.camera.detect_source:
            self.detect = Camera(self.camera.detect_source, max_fps=self.fps)
            self.engine.detail_watch.restart(time.time())  # o tempo desligado não é tempo sem movimento
        else:
            self.video = Camera(self.camera.source, max_fps=self.fps)

    def close(self) -> None:
        note(f'Reconhecimento {self.camera.of_room}: vídeo fechado')
        self.on = False
        for video in (self.video, self.detect):
            if video is not None:
                video.stop()
        self.video = self.detect = None
        self._detail_open(False)
        self.engine.pause()
        self.frame, self.faces, self.faces_at = None, [], 0.0

    def sync_detail(self) -> None:
        """Com dois streams: abre o principal com movimento, rosto ou alguém no ambiente, e fecha
        depois de DETAIL_IDLE s sem nada disso (o secundário continua vendo tudo).

        Enquanto o principal não mandou nenhuma imagem, ele fica aberto: sem o tamanho dele, nenhum
        quadro é analisado (ver step), e o motor nunca veria o movimento ou o rosto que o reabriria.
        """
        if not self.on or self.detect is None:
            return
        if self.video is not None and (stuck := self.engine.detail_stuck()):  # imagem inútil chegando no ritmo: só reabrir o leitor resolve
            note(f'Reconhecimento {self.camera.of_room}: reabrindo o stream principal ({stuck})')
            self.video.stop()
            self.video = Camera(self.camera.source, max_fps=self.fps, compact=True)
            self.engine.detail_reopened()
            return
        wanted = self.engine.wants_detail() or self.main_size is None
        if wanted and self.video is None:
            note(f'Reconhecimento {self.camera.of_room}: abrindo o stream principal')
            self.video = Camera(self.camera.source, max_fps=self.fps, compact=True)
            self.main_at = self.main_new_at = time.monotonic()
            self._detail_open(True)
            self.engine.forget_detail_misses()
        elif not wanted and self.video is not None:
            note(f'Reconhecimento {self.camera.of_room}: stream principal fechado '
                f'({DETAIL_IDLE / 60:.0f} min sem movimento e ninguém no ambiente)')
            self.video.stop()
            self.video = None
            self._detail_open(False)

    def _detail_open(self, is_open: bool) -> None:
        now = time.monotonic()
        if self._detail_since is not None:
            self._detail_time += now - self._detail_since
        self._detail_since = now if is_open else None

    def take_detail_time(self) -> float:
        """Segundos com o principal aberto desde a última chamada."""
        self._detail_open(self._detail_since is not None)
        spent, self._detail_time = self._detail_time, 0.0
        return spent

    def videos(self) -> list[tuple[str, Camera]]:
        """Os streams abertos, com o nome para o log."""
        found = [(self.camera.room, self.video)] if self.video is not None else []
        if self.detect is not None:
            found.append((f'{self.camera.room} secundário', self.detect))
        return found

    def wait(self, timeout: float = 1.0) -> bool:
        """Espera um quadro novo do stream que dita o ritmo (o programa do computador)."""
        pacing = self.pacing
        if pacing is None:
            time.sleep(timeout)
            return False
        return pacing.wait(self.last_seq, timeout)[0] is not None

    # --------------------------------------------------------- presença ---
    def presence_state(self) -> PresenceState:
        """Quem está no ambiente. Só um quadro novo pode dizer que alguém saiu: entre um e outro, a
        presença e a contagem ficam paradas no momento do último.

        Sem câmera, quem estava no ambiente continua por até o tempo da presença e então dá lugar a
        "Sem câmera", mas não é esquecido: quando a imagem volta, o tempo que faltava continua.
        """
        presence, now = self.engine.presence, time.time()
        if not self.on:
            return presence.update(now)
        if not self.connected and presence.expired(now):
            return PresenceState([], [], t('Sem câmera'), '—')
        return presence.update(now - max(0.0, time.monotonic() - self.seen_at))

    def _room_seen(self) -> None:
        """Um quadro novo foi analisado: o tempo sem imagem antes dele não conta como ausência."""
        seen, self.unseen = time.monotonic(), 0.0
        if self.detect is not None and self.video is not None:
            seen = self.main_new_at  # sem imagem nova do principal, um rosto não seria reconhecido
        if seen <= self.seen_at:
            return
        if seen - self.seen_at > max(FRAME_GAP, 2 / (self.fps - 1)):  # no menor fps das opções, 2 s é o normal
            self.unseen = seen - self.seen_at
            self.engine.presence.extend(self.unseen, time.time())
        self.seen_at = seen

    # ----------------------------------------------------------- quadro ---
    def step(self) -> tuple[FrameResult, tuple[int, int]] | None:
        """Analisa o quadro novo, se houver: (resultado, altura e largura das coordenadas dos rostos)."""
        pacing = self.pacing
        if not self.on or pacing is None:
            return None
        detail, synced, size = None, True, None
        if self.detect is not None:  # dois streams: o secundário dita o ritmo, o principal dá o detalhe
            frame, seq = pacing.read()
            if self.video is not None:
                detail, main_seq = self.video.read()
                if detail is not None and self.main_image != (self.video, main_seq):
                    self.main_image, self.main_new_at = (self.video, main_seq), time.monotonic()
            if self.video is not None and detail is not None:
                self.main_size, self.main_at = detail.shape[:2], time.monotonic()
                synced = abs(pacing.frame_time - self.video.frame_time) <= SYNC_TOLERANCE
            size = self.main_size
            if size is None:  # o principal ainda não chegou nenhuma vez: as caixas precisam da escala dele
                return None
        else:
            frame, seq = pacing.read()
        if frame is None or seq == self.last_seq:
            return None
        self.last_seq = seq
        if self.mirror and self.detect is None and isinstance(frame, np.ndarray):  # a webcam não usa o formato compacto
            frame = cv2.flip(frame, 1)
        result = self.engine.process(frame, detail=detail, detail_synced=synced, detail_size=size)
        self._room_seen()
        if result.detected:
            self.frame, self.faces = self.live_faces(frame, detail, synced, size, result.faces)
            self.faces_at = time.monotonic()
        return result, (size if size is not None else frame.shape[:2])

    def live_faces(self, frame, detail, synced: bool, size, faces: list) -> tuple:
        """Imagem e rostos para a lista e a malha, sempre do mesmo momento.

        Com o principal em sincronia, o detalhe dele. Atrasado ou fechado, o secundário (na
        proporção do principal), que está em dia com o quadrado: um pouco menos de detalhe, mas a
        malha não fica para trás nem some.
        """
        if self.detect is None:
            return frame, faces
        if detail is not None and synced:
            return detail, faces
        height, width = size
        small = stretch(frame, width / height)
        sx, sy = small.shape[1] / width, small.shape[0] / height
        return small, [dataclasses.replace(v, face=scale_face(v.face, sx, sy)) for v in faces]


SHORTEST_MINUTE = 50.0  # s desde a última medida do processador: cada ambiente conta o próprio minuto, e a medida é uma só para todos


class MinuteReport:
    """Resumo de cada minuto no log: o do motor de cada ambiente, a CPU e o atraso de cada stream.

    `keep` recebe os mesmos números, para as estatísticas: (ambiente, ou '' para o App; contador) -> valor, e os
    segundos medidos (0 se não deu para medir o processador; None se ainda não era hora de medir).
    """

    def __init__(self, cpu_parts: CpuParts | None = None, keep: Callable[[dict[tuple[str, str], float], float | None], None] | None = None) -> None:
        self._cpu_mark: tuple | None = None
        self.cpu_parts, self.keep = cpu_parts, keep

    def run(self, rooms: Sequence[RoomVideo]) -> None:
        numbers: dict[tuple[str, str], float] = {}
        reported, now = False, 0.0
        for room in rooms:
            now = time.time()
            report = room.engine.stats_report(now)
            if report and room.on:  # desligado: sem resumo de minuto zerado
                record(MINUTES, room.camera.slug, report, [room.engine.minute_row])
                reported = True
                if self.keep is not None:
                    numbers.update(room_numbers(room))
        if reported:
            spent: dict[tuple[str, str], float] = {}
            seconds: float | None = None
            if self._cpu_mark is None or not 0 <= now - self._cpu_mark[1] < SHORTEST_MINUTE:
                spent, seconds = self.log_cpu(rooms)
            if self.keep is not None:
                self.keep({**numbers, **spent}, seconds)

    def log_cpu(self, rooms: Sequence[RoomVideo]) -> tuple[dict[tuple[str, str], float], float]:
        """CPU do último minuto, em % de um núcleo: o App (Python) e o ffmpeg de cada stream.

        Devolve os segundos de CPU, para as estatísticas, e quanto tempo foi medido."""
        spent, now = process_cpu_seconds(), time.time()
        mark, self._cpu_mark = self._cpu_mark, (spent, now)
        parts, used, numbers, seconds = [], [], {}, 0.0
        if spent is not None and mark is not None and mark[0] is not None and 0 < now - mark[1] < LONG_MINUTE:
            seconds = now - mark[1]
            numbers['', stats.APP_CPU] = spent - mark[0]
            percent = 100 * (spent - mark[0]) / seconds
            parts.append(f'App {percent:.0f}%')
            used.append({'kind': 'App', 'name': 'App', 'percent': round(percent, 1)})
        for room in rooms:
            for name, video in room.videos():
                cpu = video.ffmpeg_cpu()
                if cpu is not None:
                    parts.append(f'ffmpeg {name} {cpu:.0f}%')
                    used.append({'kind': 'Vídeo', 'name': name, 'percent': round(cpu, 1)})
                    key = room.camera.slug, stats.VIDEO_CPU
                    numbers[key] = numbers.get(key, 0.0) + cpu / 100 * seconds
        if parts:
            record(CPU, '', f'[CPU 1 min, % de um núcleo] {", ".join(parts)}', used)
        numbers.update(self._log_parts(seconds))
        log_delays(rooms)
        return numbers, seconds

    def _log_parts(self, seconds: float) -> dict[tuple[str, str], float]:
        """Quanto cada parte do App gastou no último minuto."""
        inside = self.cpu_parts.take() if self.cpu_parts is not None else None
        if not inside or not seconds:
            return {}
        share = sorted(((100 * v / seconds, name) for name, v in inside.items()), reverse=True)
        share = [(v, name) for v, name in share if v >= 0.05]
        record(CPU, '', '[CPU do App por parte] ' + ', '.join(f'{name} {v:.1f}%' for v, name in share),
               [{'kind': 'Parte do App', 'name': name, 'percent': round(v, 1)} for v, name in share])
        return {('', stats.PART + name): v for name, v in inside.items()}


def log_delays(rooms: Sequence[RoomVideo]) -> None:
    """O atraso de cada vídeo no último minuto."""
    delays, late = [], []
    for room in rooms:
        for name, video in room.videos():
            delay = video.take_delay()
            if delay is not None:
                delays.append(f'{name} médio {delay[0]:.1f} s, máximo {delay[1]:.1f} s')
                late.append({'name': name, 'average': round(delay[0], 2), 'longest': round(delay[1], 2)})
    if delays:
        record(DELAYS, '', f'[Atraso do vídeo 1 min] {"; ".join(delays)}', late)


def room_numbers(room: RoomVideo) -> dict[tuple[str, str], float]:
    """Os contadores do último minuto do ambiente, para as estatísticas."""
    slug, minute = room.camera.slug, room.engine.minute
    names = {stats.DETECTIONS: 'detections', stats.DETECTION_MS: 'ms_det', stats.FOUND: 'found', stats.READ: 'faces',
             stats.READ_MS: 'ms_rec', stats.OBJECTS: 'objects', stats.EXCLUDED: 'excluded'}
    return {**{(slug, name): minute[key] for name, key in names.items()}, (slug, stats.DETAIL): room.take_detail_time(),
            **{(slug, stats.REJECTED + why): n for why, n in minute['rejected'].items()}}
