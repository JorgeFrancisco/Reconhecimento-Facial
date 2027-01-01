"""As tabelas dos registros do App: o que antes saía só no log, em colunas, para consultar depois. Só texto e números.

Cada registro tem a hora (`at`) e o ambiente (`room`: o nome, ou '' para o App inteiro). Uma coluna nova aqui é criada
sozinha no banco que já existe (ver `create`).
"""

from __future__ import annotations

import sqlite3

TEXT, NUMBER = 'TEXT', 'REAL'

MINUTES, CPU, DELAYS = 'minutes', 'cpu', 'delays'
PASSAGES, SIMILARITIES, READINGS = 'passages', 'similarities', 'readings'
IGNORED, SECOND, LIGHTS, REFUSALS, MESSAGES = 'ignored', 'second_model', 'lights', 'refusals', 'messages'


def _columns(numbers: str = '', texts: str = '') -> dict[str, str]:
    return {name: TEXT for name in texts.split()} | {name: NUMBER for name in numbers.split()}


TABLES: dict[str, dict[str, str]] = {
    # o resumo de cada minuto de um ambiente; os *_ms são o tempo médio de cada vez
    MINUTES: _columns('frames detections detection_ms faces face_ms followed waited ignored uncertain learned learn_refused motion color brightness '
                      'bright_part face_brightness day_reference low_light camera_motion saved unsynced crop_missed no_main excluded second_named',
                      'learn_reasons region not_confirmed not_followed'),
    CPU: _columns('percent', 'kind name'),  # % de um núcleo no minuto; kind: App, Vídeo ou Parte do App
    DELAYS: _columns('average longest', 'name'),  # s de atraso de cada vídeo no minuto
    # at: o começo da passagem, que liga as três tabelas
    PASSAGES: _columns('ended frames good_frames side photo_score brightness sides frontal light_frames contrast quality yaw yaw_min yaw_max '
                       'pitch pitch_min pitch_max front turned profile x y x_end y_end moved',
                       'result reason guided light by_face outcomes learning started'),
    SIMILARITIES: _columns('value', 'name'),
    READINGS: _columns('second side sharpness norm speed similarity'),
    IGNORED: _columns('frames similarity seconds side side_max x y x_end y_end moved', 'event reason'),
    SECOND: _columns('similarity', 'name'),
    LIGHTS: _columns('color bright_part day_reference', 'light'),
    REFUSALS: _columns('similarity live side x y yaw pitch brightness', 'reason'),  # x e y: de 0 a 1 na imagem
    MESSAGES: _columns('', 'text'),  # tudo o que não tem tabela própria
}


def create(db: sqlite3.Connection) -> None:
    """Cria as tabelas e as colunas que faltam."""
    for table, columns in TABLES.items():
        db.execute(f'CREATE TABLE IF NOT EXISTS {table} (at REAL NOT NULL, room TEXT NOT NULL)')
        have = {row[1] for row in db.execute(f'PRAGMA table_info({table})')}
        for name, kind in columns.items():
            if name not in have:
                db.execute(f'ALTER TABLE {table} ADD COLUMN {name} {kind}')
        db.execute(f'CREATE INDEX IF NOT EXISTS {table}_at ON {table} (at)')


def insert(table: str, rows: list[dict]) -> tuple[str, tuple]:
    """O comando que grava as linhas de uma vez; todas com `at`, `room` e as mesmas colunas."""
    names = list(rows[0])
    if unknown := set(names) - {'at', 'room', *TABLES[table]}:
        raise ValueError(f'coluna sem lugar em {table}: {", ".join(sorted(unknown))}')
    one = f'({", ".join("?" * len(names))})'
    return f'INSERT INTO {table} ({", ".join(names)}) VALUES {", ".join([one] * len(rows))}', tuple(row[name] for row in rows for name in names)
