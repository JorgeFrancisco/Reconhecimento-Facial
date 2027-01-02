"""Vídeo do último Juntar amostras de cada pessoa, para conferir depois o que a câmera viu.

Só grava com o interruptor "Gravar vídeo do Juntar amostras" ligado (vem desligado) e só enquanto o Juntar amostras
está ativo: quem para a gravação é o App, quando ele termina. Outro ffmpeg copia o stream principal como a câmera manda, sem recodificar: a qualidade é a original e quase
não gasta processador. Sem áudio. Fica na pasta escolhida na aba Ajustes, um arquivo por ID, e é apagado KEEP depois do fim. O
prazo é contado pela data do arquivo: vale também para o que ficou de antes de o App reiniciar.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import IO

from facerec.i18n import t
from facerec.log import error_text, log, note
from facerec.vision.camera import READ_TIMEOUT_MS, hide_password

from . import mode, storage

# opção video_folder -> (pasta, como ela aparece para quem a procura). A primeira é a de fábrica
FOLDERS = {'app': (storage.DATA / 'videos', t('na pasta videos, junto dos dados do App'))} if mode.STANDALONE else {
    'app': (storage.DATA / 'videos', t('só no App')),
    'media': (Path('/media/reconhecimento_facial'), t('na pasta Mídia do Home Assistant')),
    'share': (storage.SHARE / 'videos', t('na pasta share do Home Assistant')),
}
KEEP = 3600.0  # s que o vídeo fica guardado
CHECK_INTERVAL = 20.0  # s entre conferências do prazo
OVERTIME = 20.0  # s além do tempo máximo do Juntar amostras: trava de segurança, se ninguém parar a gravação
STOP_WAIT = 3.0  # s para o ffmpeg fechar o arquivo
MIN_FREE = 2 * 1024**3  # bytes livres no disco para começar a gravar
MAX_SIZE = 1024**3  # bytes de um vídeo (6 min de uma câmera de 3 MP dão perto de 200 MB)
OURS = re.compile(r'(FACE-\w+)\.(mp4|part)')  # só estes arquivos são do App; .part: ainda gravando


def record_command(source: str, target: Path, seconds: float) -> list[str]:
    """Linha de comando do ffmpeg. Em fragmentos, o vídeo abre mesmo se a gravação for interrompida."""
    cmd = ['ffmpeg', '-hide_banner', '-nostdin', '-nostats', '-loglevel', 'error']
    if source.startswith('rtsp'):
        cmd += ['-rtsp_transport', 'tcp', '-timeout', str(READ_TIMEOUT_MS * 1000)]
    return cmd + ['-i', source, '-t', f'{seconds:.0f}', '-map', '0:v:0', '-c', 'copy', '-fs', str(MAX_SIZE),
                  '-movflags', '+frag_keyframe+empty_moov+default_base_moof', '-f', 'mp4', '-y', str(target)]


class GuidedVideo:
    def __init__(self, folder: str = '') -> None:
        self.folder = folder  # opção video_folder: vale para os próximos vídeos
        self._part = Path()  # arquivo sendo gravado
        self.identity_id = ''  # de quem é o vídeo sendo gravado ('' = nenhum)
        self._proc: subprocess.Popen | None = None
        self._errors: IO[bytes] | None = None
        self._until = 0.0  # o máximo que a gravação pode durar
        self._checked_at: float | None = None
        self.clean()

    @property
    def recording(self) -> bool:
        return self._proc is not None

    def _chosen(self) -> tuple[Path, str]:
        return FOLDERS.get(self.folder) or next(iter(FOLDERS.values()))

    @property
    def place(self) -> str:
        return self._chosen()[1]

    def start(self, identity_id: str, source: str, room: str, seconds: float) -> None:
        """Começa a gravar, até `stop` (`seconds` é o máximo que o Juntar amostras pode durar). O vídeo anterior da pessoa só sai quando o novo termina."""
        self.stop()
        folder = self._chosen()[0]
        folder.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(folder).free < MIN_FREE:
            log(t('Vídeo do Juntar amostras não gravado: menos de 2 GB livres no disco'))
            return
        self._part = folder / f'{identity_id}.part'
        errors = tempfile.TemporaryFile()
        try:
            self._proc = subprocess.Popen(record_command(source, self._part, seconds + OVERTIME),
                                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors)
        except OSError:
            errors.close()
            raise
        self._errors, self.identity_id, self._until = errors, identity_id, time.monotonic() + seconds + OVERTIME
        note(f'Vídeo do Juntar amostras: gravando {room} para {identity_id}')

    def stop(self, discard: bool = False) -> None:
        """Para de gravar e guarda o vídeo no lugar do anterior, ou joga fora (`discard`)."""
        proc, errors, identity_id = self._proc, self._errors, self.identity_id
        if proc is None or errors is None:
            return
        self._proc, self._errors, self.identity_id = None, None, ''
        with errors:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(STOP_WAIT)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            errors.seek(0)
            said = errors.read()[-2000:].decode(errors='replace').strip().splitlines()
        part = self._part
        if discard:
            part.unlink(missing_ok=True)
            note('Vídeo do Juntar amostras descartado')
        elif not part.exists() or part.stat().st_size == 0:
            part.unlink(missing_ok=True)
            log(t('Vídeo do Juntar amostras não gravado: {said}', said=hide_password(said[-1]) if said else t('a câmera não mandou vídeo')))
        else:
            size = part.stat().st_size / 1024**2
            ready = part.with_suffix('.mp4')
            os.replace(part, ready)
            for old in self._of(identity_id):
                if old != ready:  # o anterior, gravado com outra pasta escolhida
                    old.unlink(missing_ok=True)
            note(f'Vídeo do Juntar amostras gravado {next((place for folder, place in FOLDERS.values() if folder == part.parent), "")}: '
                f'{ready.name} ({size:.0f} MB), apagado em 1 hora')

    def forget(self, identity_id: str) -> bool:
        """Apaga o vídeo do ID, pronto ou ainda gravando (o botão, ou o ID foi apagado). Diz se havia algum."""
        recording = self.recording and self.identity_id == identity_id
        if recording:
            self.stop(discard=True)
        found = self._of(identity_id)
        for kept in found:
            kept.unlink(missing_ok=True)
            note(f'{kept.name} apagado antes do prazo')
        return bool(found) or recording

    def tick(self) -> None:
        now = time.monotonic()
        if self._proc is not None and (self._proc.poll() is not None or now >= self._until):
            self.stop()  # a câmera caiu, ou o ffmpeg passou do máximo
        if self._checked_at is None or now - self._checked_at >= CHECK_INTERVAL:
            self._checked_at = now
            self.clean()

    def _files(self) -> list[Path]:
        """De todas as pastas: trocar a escolha não deixa vídeo para trás."""
        return sorted(p for folder, _ in FOLDERS.values() if folder.is_dir() for p in folder.iterdir() if OURS.fullmatch(p.name) and p.is_file())

    def _of(self, identity_id: str) -> list[Path]:
        return [p for p in self._files() if p.name == f'{identity_id}.mp4']

    def clean(self) -> None:
        """Apaga os vencidos. O que não der para apagar agora é tentado de novo na próxima conferência."""
        for path in self._files():
            if self.recording and path == self._part:
                continue
            try:
                age = time.time() - path.stat().st_mtime
                if age < 0:  # o relógio voltou: sem isto, o prazo duraria a diferença a mais
                    os.utime(path)
                elif age >= KEEP:
                    path.unlink()
                    note(f'{path.name} apagado: o vídeo do Juntar amostras fica 1 hora')
            except OSError as e:
                if (text := error_text(t('apagar o vídeo {name}', name=path.name), e)) is not None:
                    log(text)

    def kept(self, identity_id: str) -> tuple[Path, float] | None:
        """O vídeo guardado da pessoa e quando será apagado."""
        return next(((p, p.stat().st_mtime + KEEP) for p in self._of(identity_id)), None)
