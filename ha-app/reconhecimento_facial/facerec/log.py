"""Log simples com a data e o horário (no HA, aparece na aba Log do App)."""

import sys
import time
import traceback

REPEAT_ERROR = 60.0  # s até escrever de novo o mesmo erro
_reported: dict[str, float] = {}  # erro -> quando foi escrito


def log(msg: str) -> None:
    line = f'{time.strftime("%d/%m/%Y %H:%M:%S")} {msg}'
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
    return f'ERRO em {key}. O App continua\n{"".join(traceback.format_exception(error)).rstrip()}'
