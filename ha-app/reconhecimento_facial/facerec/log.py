"""Log simples com a data e o horário (no HA, aparece na aba Log do App), e os registros, que vão para o banco.

No log ficam a partida, os avisos e os erros. O resto é registro (`record` e `note`): vai para as tabelas do banco (ver
records.py) e só sai no log se não houver banco ou se ele falhar.
"""

import sys
import time
import traceback
from collections.abc import Callable

from . import records
from .i18n import PT, t, translated

Keep = Callable[[str, list[dict]], bool]  # grava as linhas numa tabela; devolve se conseguiu

REPEAT_ERROR = 60.0  # s até escrever de novo o mesmo erro
_reported: dict[str, float] = {}  # erro -> quando foi escrito


class _Store:
    keep: Keep | None = None
    language = PT


def speak(language: str) -> None:
    """O idioma do log. Os registros vão para o banco sempre em português."""
    _Store.language = language


def keep_records(keep: Keep | None) -> None:
    """Para onde vão os registros (None: para o log)."""
    _Store.keep = keep


def record(table: str, room: str, text: str, rows: list[dict], at: float | None = None) -> None:
    """Guarda as linhas na tabela. `text`: o mesmo por extenso, para o log, se não der para guardar ('': só na tabela)."""
    if rows and _Store.keep is not None:
        moment = time.time() if at is None else at
        if _Store.keep(table, [{'at': moment, 'room': room, **row} for row in rows]):
            return
    for line in text.splitlines():
        log(line)


def note(text: str, room: str = '') -> None:
    """Um acontecimento sem tabela própria."""
    record(records.MESSAGES, room, text, [{'text': text}])


def log(msg: str) -> None:
    day = '%d/%m/%Y' if _Store.language == PT else '%Y-%m-%d'
    line = f'{time.strftime(f"{day} %H:%M:%S")} {translated(msg, _Store.language)}'
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        # console que não mostra algum caractere do nome (ex.: emoji no Windows): troca por "?"
        # em vez de derrubar o programa
        encoding = sys.stdout.encoding or 'ascii'
        print(line.encode(encoding, 'replace').decode(encoding), flush=True)


def error_text(where: str, error: Exception) -> str | None:
    """Erro com a pilha, para o log; None se o mesmo já saiu há menos de REPEAT_ERROR s (o laço roda 4x por segundo)."""
    key, now = f'{where}: {type(error).__name__}: {error}', time.monotonic()
    if key in _reported and now - _reported[key] < REPEAT_ERROR:
        return None
    for old in [k for k, t in _reported.items() if now - t >= REPEAT_ERROR]:
        del _reported[old]
    _reported[key] = now
    return t('ERRO em {where}: {kind}: {error}. O App continua\n{trace}', where=where, kind=type(error).__name__, error=error,
             trace=''.join(traceback.format_exception(error)).rstrip())
