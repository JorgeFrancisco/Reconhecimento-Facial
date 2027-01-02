"""Gravação de arquivos que resiste a uma queda de energia.

Um arquivo escrito fica alguns segundos só na memória do sistema. Se a energia cair, ele pode voltar vazio, mesmo que o programa já tenha
terminado. Aqui estão as duas formas de esperar o disco; os bancos já fazem isso sozinhos.
"""

from __future__ import annotations

import os
from pathlib import Path

OPENS_FOLDERS = os.name == 'posix'  # no Windows, uma pasta não pode ser aberta para esperar o disco


def replace_file(path: Path, content: bytes) -> None:
    """Grava ao lado, espera o disco e troca de uma vez: fica o conteúdo de antes ou o novo inteiro."""
    tmp = path.with_name(path.name + '.tmp')
    with open(tmp, 'wb') as file:
        file.write(content)
        file.flush()
        os.fsync(file.fileno())
    os.replace(tmp, path)


def settle_names(*folders: Path) -> None:
    """Espera o disco receber os nomes que estão nas pastas: arquivos criados, trocados ou apagados."""
    if OPENS_FOLDERS:
        for folder in folders:
            _sync(folder, os.O_RDONLY)


def settle(*folders: Path) -> None:
    """Só volta quando tudo o que está nas pastas chegou ao disco. Chamado antes de desfazer o que essas gravações substituem."""
    for folder in folders:
        for root, _, names in os.walk(folder, topdown=False):
            for name in names:
                _sync(Path(root) / name, os.O_RDWR)
            settle_names(Path(root))


def _sync(path: Path, how: int) -> None:
    handle = os.open(path, how)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)
