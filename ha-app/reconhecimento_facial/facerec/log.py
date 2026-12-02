"""Log simples com o horário (no HA, aparece na aba Log do App)."""

import sys
import time


def log(msg: str) -> None:
    line = f'{time.strftime("%H:%M:%S")} {msg}'
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        # console que não mostra algum caractere do nome (ex.: emoji no Windows): troca por "?"
        # em vez de derrubar o programa
        encoding = sys.stdout.encoding or 'ascii'
        print(line.encode(encoding, 'replace').decode(encoding), flush=True)
