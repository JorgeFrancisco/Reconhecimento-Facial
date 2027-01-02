"""Endereço da câmera para a página: a senha nunca sai do App, e volta sozinha quando o endereço é salvo sem ela mudar."""

from __future__ import annotations

import re
import subprocess
from urllib.parse import urlsplit

from .i18n import t
from .vision.camera import READ_TIMEOUT_MS

MASK = '******'
USER = re.compile(r'^(\w+://)([^/?#]*)@')  # tudo até a última arroba antes do caminho
SECRET = re.compile(r'([?&](?:pass|passwd|password|pwd|senha|token|key|auth)=)[^&#]*', re.IGNORECASE)
TEST_TIME = 15  # s para a câmera mandar uma imagem


def masked(source: str) -> str:
    """O endereço com a senha coberta."""
    found = USER.match(source)
    if found:
        user, colon, _password = found[2].partition(':')
        source = f'{found[1]}{user}{colon and ":" + MASK}@{source[found.end():]}'
    return SECRET.sub(rf'\g<1>{MASK}', source)


def _place(source: str) -> tuple:
    url = urlsplit(source)
    return url.scheme, url.username, url.hostname, url.port


def filled(typed: str, known: list[str]) -> str:
    """O endereço digitado, com a senha guardada no lugar da coberta. Só para a mesma câmera e o mesmo usuário: com
    outro endereço, a senha iria para outro aparelho. ValueError, com o motivo, se não servir."""
    typed = typed.strip()
    if not typed:
        return ''
    for source in known:
        if typed == masked(source):
            return source
    if not re.fullmatch(r'rtsps?://[^\s/]+(/\S*)?', typed, re.IGNORECASE):
        raise ValueError(t('O endereço deve começar com rtsp:// e não pode ter espaços'))
    try:
        place = _place(typed)
    except ValueError:
        raise ValueError(t('Endereço da câmera inválido')) from None
    if not place[2]:
        raise ValueError(t('Endereço da câmera inválido'))
    if f':{MASK}@' in typed:
        for source in known:
            found = USER.match(source)
            if found and ':' in found[2] and _place(source) == place:
                typed = typed.replace(f':{MASK}@', f':{found[2].partition(":")[2]}@', 1)
                break
    if MASK in typed:
        raise ValueError(t('Digite a senha da câmera: o endereço ou o usuário mudou'))
    return typed


def take_picture(source: str) -> bytes:
    """Uma imagem da câmera, para conferir o endereço. ValueError com o motivo se ela não vier."""
    command = ['ffmpeg', '-hide_banner', '-nostdin', '-loglevel', 'error', '-rtsp_transport', 'tcp', '-timeout', str(READ_TIMEOUT_MS * 1000),
               '-i', source, '-an', '-frames:v', '1', '-vf', "scale='min(960,iw)':-2", '-q:v', '4', '-f', 'mjpeg', 'pipe:1']
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=TEST_TIME, check=False)
    except subprocess.TimeoutExpired:
        raise ValueError(t('A câmera não mandou nenhuma imagem a tempo')) from None
    if done.stdout:
        return done.stdout
    said = done.stderr.decode(errors='replace')  # traz o endereço com a senha: nunca é mostrado
    if '401' in said or '403' in said:
        raise ValueError(t('A câmera recusou o usuário ou a senha'))
    if '404' in said:
        raise ValueError(t('A câmera respondeu, mas não tem vídeo nesse endereço'))
    raise ValueError(t('A câmera não respondeu nesse endereço'))
