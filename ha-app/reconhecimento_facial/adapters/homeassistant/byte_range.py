"""O trecho de um arquivo que o navegador pede (cabeçalho Range): é como o player avança, volta e retoma um vídeo."""

from __future__ import annotations

import re

ONE = re.compile(r'bytes=(\d*)-(\d*)')


def asked(header: str | None, size: int) -> tuple[int, int] | None:
    """Primeiro e último byte, contando os dois. None: o arquivo inteiro. ValueError: o trecho não existe."""
    found = ONE.fullmatch((header or '').strip())
    if found is None or not any(found.groups()):
        return None  # sem pedido, ou um que não se entende: a norma manda responder com tudo
    first, last = found.groups()
    if not first:  # os últimos N bytes
        start, end = max(size - int(last), 0), size - 1
    else:
        start, end = int(first), min(int(last), size - 1) if last else size - 1
        if last and int(last) < start:
            return None
    if start > end:
        raise ValueError('trecho fora do arquivo')
    return start, end
