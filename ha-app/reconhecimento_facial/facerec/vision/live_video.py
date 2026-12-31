"""O vídeo da câmera para a página, como a câmera o manda: outro ffmpeg só o reembala em MP4, sem recodificar.

Quase não gasta processador e mostra todos os quadros, não só os que o App analisa. O MP4 sai em fragmentos de um
quadro, para o navegador tocar enquanto chega. Nada é gravado. Só H.264: o que todo navegador toca.
"""

from __future__ import annotations

import subprocess
import threading
import time
from collections.abc import Iterator

from .camera import READ_TIMEOUT_MS

MAX_VIEWERS = 6  # páginas vendo ao mesmo tempo, somando as câmeras
CHUNK = 64 * 1024
MAX_HEADER = 256 * 1024  # bytes até o início do vídeo; além disso, não é o que se espera
MAX_TIME = 3600.0  # s de uma transmissão: a página abre outra em seguida

_viewers = threading.BoundedSemaphore(MAX_VIEWERS)


class NoVideo(Exception):
    """Sem vídeo para mostrar: a página fica com as imagens."""


def copy_command(source: str) -> list[str]:
    cmd = ['ffmpeg', '-hide_banner', '-nostdin', '-nostats', '-loglevel', 'error']
    if source.startswith('rtsp'):
        cmd += ['-rtsp_transport', 'tcp', '-timeout', str(READ_TIMEOUT_MS * 1000), '-fpsprobesize', '0']
    return cmd + ['-i', source, '-map', '0:v:0', '-c', 'copy', '-movflags', '+frag_every_frame+empty_moov+default_base_moof',
                  '-flush_packets', '1', '-f', 'mp4', 'pipe:1']


def codec_of(header: bytes) -> str | None:
    """O nome do formato para o navegador ("avc1.4D4016"), tirado do começo do MP4. None: ainda não chegou."""
    at = header.find(b'avcC')
    if at >= 0:
        return f'avc1.{header[at + 5:at + 8].hex().upper()}' if len(header) >= at + 8 else None
    if b'hvcC' in header:
        raise NoVideo('a câmera não manda H.264')
    return None


class LiveVideo:
    """Uma transmissão. Quem abre fecha (`with`): sem isso, o ffmpeg continuaria lendo a câmera."""

    def __init__(self, source: str) -> None:
        self.source, self.codec = source, ''
        self._proc: subprocess.Popen | None = None
        self._first = b''

    def __enter__(self) -> LiveVideo:
        if not _viewers.acquire(blocking=False):
            raise NoVideo('páginas demais vendo as câmeras')
        try:
            self._proc = subprocess.Popen(copy_command(self.source), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                          stderr=subprocess.DEVNULL, bufsize=0)
            while not self.codec:
                data = self._read()
                self._first += data
                self.codec = codec_of(self._first) or ''
                if not data or len(self._first) > MAX_HEADER:
                    raise NoVideo('a câmera não mandou vídeo')
        except BaseException:
            self._close()
            raise
        return self

    def __exit__(self, *_error) -> None:
        self._close()

    def _read(self) -> bytes:
        assert self._proc is not None and self._proc.stdout is not None
        return self._proc.stdout.read(CHUNK) or b''  # sem buffer: devolve o que já chegou

    def pieces(self) -> Iterator[bytes]:
        until = time.monotonic() + MAX_TIME
        yield self._first
        while time.monotonic() < until and (data := self._read()):
            yield data

    def _close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None:
            proc.kill()
            proc.wait()
            assert proc.stdout is not None
            proc.stdout.close()
        _viewers.release()
