"""As tabelas do banco do App: pessoas, histórico, registros e contadores. Só texto e números.

Quase todo registro tem a hora (`at`, em segundos desde 1970) e o ambiente (`room`: o nome, ou '' para o App inteiro).
`passage_people` e `readings` pertencem a uma passagem, e `event_people`, a um registro do histórico: saem junto com ele.
`people` não vence com o histórico. O ID e o nome são um espelho do cadastro, que fica no app.db (ver gallery/people_store.py), e
ligam cada registro à pessoa: o nome pode mudar, e o ID não. O que muda a cada reconhecimento fica só nela.

Ao mudar uma tabela: some 1 a VERSION e escreva a conversão em old_history.py.
"""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Iterable
from pathlib import Path

VERSION = 5  # da estrutura, guardada em PRAGMA user_version (1: até o App 1.6.0; 2: 1.7; 3: 1.8 e 1.9; 4: até a 1.12.5)

MINUTES, CPU, DELAYS = 'minutes', 'cpu', 'delays'
PASSAGES, PASSAGE_PEOPLE, READINGS = 'passages', 'passage_people', 'readings'
IGNORED, SECOND, LIGHTS, REFUSALS, MESSAGES = 'ignored', 'second_model', 'lights', 'refusals', 'messages'
STARTS, SAVES = 'starts', 'saves'
EVENTS, EVENT_PEOPLE, COUNTS, PEOPLE, META = 'events', 'event_people', 'counts', 'people', 'meta'

WHEN = 'at REAL NOT NULL, room TEXT NOT NULL'
PERSON = f'person_id TEXT REFERENCES {PEOPLE}(id) ON DELETE SET NULL'


def _amounts(names: str) -> str:
    """Colunas de quantidade: inteiras e nunca negativas."""
    return ', '.join(f'{name} INTEGER CHECK ({name} >= 0)' for name in names.split())


def _numbers(names: str, kind: str = 'REAL') -> str:
    return ', '.join(f'{name} {kind}' for name in names.split())


PEOPLE_ACTIVITY = ('recognitions INTEGER CHECK (recognitions >= 0)', 'last_seen REAL', 'last_room TEXT', 'face_light TEXT')  # da estrutura 3

SCHEMA = {
    # face_light: o brilho do rosto em cada câmera, em JSON (ver gallery.Identity)
    PEOPLE: 'id TEXT PRIMARY KEY, name TEXT NOT NULL, ' + ', '.join(PEOPLE_ACTIVITY),
    EVENTS: f"id INTEGER PRIMARY KEY, {WHEN}, kind TEXT NOT NULL CHECK (kind IN ('presence', 'light')), title TEXT NOT NULL",
    EVENT_PEOPLE: f'event_id INTEGER NOT NULL REFERENCES {EVENTS}(id) ON DELETE CASCADE, name TEXT NOT NULL, {PERSON}, PRIMARY KEY (event_id, name)',
    COUNTS: 'at INTEGER NOT NULL, room TEXT NOT NULL, name TEXT NOT NULL, value REAL NOT NULL, PRIMARY KEY (at, room, name)',
    # o resumo de cada minuto de um ambiente; os *_ms são o tempo médio de cada vez
    MINUTES: f"""{WHEN}, {_amounts('frames detections faces followed waited ignored uncertain learned learn_refused low_light camera_motion saved unsynced '
                                   'crop_missed no_main excluded second_named')}, {_numbers('detection_ms face_ms motion color brightness bright_part face_brightness day_reference')},
        learn_reasons TEXT, region TEXT, not_confirmed TEXT, not_followed TEXT, PRIMARY KEY (at, room)""",
    # % de um núcleo no minuto
    CPU: f"{WHEN}, kind TEXT NOT NULL CHECK (kind IN ('App', 'Vídeo', 'Parte do App')), name TEXT NOT NULL, percent REAL NOT NULL CHECK (percent >= 0), "
         'PRIMARY KEY (at, kind, name)',
    DELAYS: f'{WHEN}, name TEXT NOT NULL, average REAL NOT NULL, longest REAL NOT NULL, PRIMARY KEY (at, name)',  # s de atraso de cada vídeo
    # at e ended: quando o rosto apareceu e quando foi visto pela última vez; cause: o motivo sem o texto (ver CAUSES em passages.py)
    PASSAGES: f"""id INTEGER PRIMARY KEY, {WHEN}, ended REAL NOT NULL CHECK (ended >= at), result TEXT NOT NULL, reason TEXT, cause TEXT, guided TEXT,
        light TEXT, by_face TEXT, facing TEXT, outcomes TEXT, learning TEXT, started TEXT, {_amounts('frames good_frames side frontal light_frames front turned profile')},
        {_numbers('photo_score brightness sides contrast quality moved')}, {_numbers('yaw yaw_min yaw_max pitch pitch_min pitch_max x y x_end y_end', 'INTEGER')}""",
    PASSAGE_PEOPLE: f"""passage_id INTEGER NOT NULL REFERENCES {PASSAGES}(id) ON DELETE CASCADE, name TEXT NOT NULL, {PERSON},
        similarity REAL, recognized INTEGER NOT NULL DEFAULT 0 CHECK (recognized IN (0, 1)), PRIMARY KEY (passage_id, name)""",
    READINGS: f"""passage_id INTEGER NOT NULL REFERENCES {PASSAGES}(id) ON DELETE CASCADE, number INTEGER NOT NULL, second REAL NOT NULL,
        {_numbers('side sharpness norm speed similarity')}, PRIMARY KEY (passage_id, number)""",
    IGNORED: f"{WHEN}, event TEXT NOT NULL, reason TEXT, {_amounts('frames')}, {_numbers('similarity seconds side side_max x y x_end y_end moved')}",
    SECOND: f'{WHEN}, name TEXT NOT NULL, {PERSON}, similarity REAL NOT NULL',
    LIGHTS: f"{WHEN}, light TEXT NOT NULL, {_numbers('color bright_part day_reference')}",
    REFUSALS: f"{WHEN}, reason TEXT NOT NULL, {_numbers('similarity live side x y yaw pitch brightness')}",  # x e y: de 0 a 1 na imagem
    MESSAGES: f'{WHEN}, text TEXT NOT NULL',  # tudo o que não tem tabela própria
    # cada partida do App: a versão e quanto levou para abrir o cadastro. Não vence: são poucas linhas, e dizem de que versão é cada registro
    STARTS: f'{WHEN}, version TEXT NOT NULL, open_ms REAL NOT NULL, {_amounts("people samples")}',
    SAVES: f'{WHEN}, ms REAL NOT NULL',  # cada gravação do cadastro
    META: 'name TEXT PRIMARY KEY, value REAL',
}
KEYED = {EVENT_PEOPLE, COUNTS, MINUTES, CPU, DELAYS, PASSAGE_PEOPLE, READINGS}  # guardadas na ordem da chave, sem um índice à parte
DATED = (EVENTS, PASSAGES, IGNORED, SECOND, LIGHTS, REFUSALS, MESSAGES, STARTS, SAVES)  # com índice pela hora
EXPIRES = (*(table for table in DATED if table != STARTS), COUNTS, MINUTES, CPU, DELAYS)  # o que vence com "Dias guardados"; o que pertence a elas sai junto
OF_A_PASSAGE = (PASSAGE_PEOPLE, READINGS)
TABLES = (MINUTES, CPU, DELAYS, PASSAGES, PASSAGE_PEOPLE, READINGS, IGNORED, SECOND, LIGHTS, REFUSALS, MESSAGES, STARTS, SAVES)  # os registros que a página consulta


def create(db: sqlite3.Connection) -> None:
    for table, columns in SCHEMA.items():
        db.execute(f'CREATE TABLE IF NOT EXISTS {table} ({columns}){" WITHOUT ROWID" if table in KEYED else ""}')
    for table in DATED:
        db.execute(f'CREATE INDEX IF NOT EXISTS {table}_at ON {table} (at)')
    db.execute(f'CREATE INDEX IF NOT EXISTS {EVENTS}_state ON {EVENTS} (kind, room, at)')  # o último estado de um ambiente
    for table in (EVENT_PEOPLE, PASSAGE_PEOPLE, SECOND):  # para apagar uma pessoa sem ler a tabela inteira
        db.execute(f'CREATE INDEX IF NOT EXISTS {table}_person ON {table} (person_id) WHERE person_id IS NOT NULL')


def _columns() -> dict[str, list[str]]:
    db = sqlite3.connect(':memory:')
    try:
        create(db)
        return {table: [row[1] for row in db.execute(f'PRAGMA table_info({table})')] for table in SCHEMA}
    finally:
        db.close()


COLUMNS = _columns()


def take_readable(path: Path, db: sqlite3.Connection) -> int:
    """Traz de um banco estragado as linhas que ainda podem ser lidas. Devolve quantas.

    Cada tabela é lida do começo até o estrago e do fim até ele. O que ficou sem o dono (uma leitura sem a passagem) não entra.
    """
    found = 0
    with contextlib.suppress(sqlite3.DatabaseError), contextlib.closing(sqlite3.connect(path)) as old:
        if old.execute('PRAGMA user_version').fetchone()[0] != VERSION:
            return 0
        db.execute('BEGIN IMMEDIATE')
        for table, columns in COLUMNS.items():
            keys = [row[1] for row in sorted(db.execute(f'PRAGMA table_info({table})'), key=lambda row: row[5]) if row[5]] if table in KEYED else ['rowid']
            insert = f'INSERT OR IGNORE INTO {table} ({", ".join(columns)}) VALUES ({", ".join("?" * len(columns))})'
            for way in ('ASC', 'DESC'):
                try:
                    for row in old.execute(f'SELECT {", ".join(columns)} FROM {table} ORDER BY {", ".join(f"{key} {way}" for key in keys)}'):
                        with contextlib.suppress(sqlite3.IntegrityError):
                            found += db.execute(insert, row).rowcount
                    break  # leu até o fim
                except sqlite3.DatabaseError:
                    continue
        db.execute('COMMIT')
    return found


def write(db: sqlite3.Connection, table: str, rows: Iterable[dict]) -> None:
    """Grava as linhas. A mesma chave de novo não repete. Uma passagem leva junto `people` e `readings`."""
    for row in rows:
        if table == PASSAGES:
            add_passage(db, row)
            continue
        if unknown := set(row) - set(COLUMNS[table]):
            raise ValueError(f'coluna sem lugar em {table}: {", ".join(sorted(unknown))}')
        know_person(db, row)
        db.execute(f'INSERT INTO {table} ({", ".join(row)}) VALUES ({", ".join("?" * len(row))}) ON CONFLICT DO NOTHING', tuple(row.values()))


def know_person(db: sqlite3.Connection, row: dict) -> None:
    """A pessoa precisa existir em `people` antes do que aponta para ela; o nome certo vem do cadastro (ver History.sync_people)."""
    if row.get('person_id'):
        db.execute(f'INSERT INTO {PEOPLE} (id, name) VALUES (?, ?) ON CONFLICT DO NOTHING', (row['person_id'], row['name']))


def add_passage(db: sqlite3.Connection, row: dict) -> int:
    own = {name: value for name, value in row.items() if name not in ('people', 'readings')}
    if unknown := set(own) - set(COLUMNS[PASSAGES]):
        raise ValueError(f'coluna sem lugar em {PASSAGES}: {", ".join(sorted(unknown))}')
    added = db.execute(f'INSERT INTO {PASSAGES} ({", ".join(own)}) VALUES ({", ".join("?" * len(own))})', tuple(own.values())).lastrowid
    add_details(db, added or 0, row)
    return added or 0


def add_details(db: sqlite3.Connection, passage: int, row: dict) -> None:
    write(db, PASSAGE_PEOPLE, ({'passage_id': passage, **person} for person in row.get('people', ())))
    write(db, READINGS, ({'passage_id': passage, 'number': n, **reading} for n, reading in enumerate(row.get('readings', ()), 1)))


def identify(db: sqlite3.Connection, ids: dict[str, str]) -> None:
    """Liga à pessoa o que só tem o nome dela. `ids`: nome -> ID."""
    for name, ident in ids.items():
        know_person(db, {'person_id': ident, 'name': name})
        for table in (EVENT_PEOPLE, PASSAGE_PEOPLE, SECOND):
            db.execute(f'UPDATE {table} SET person_id = ? WHERE person_id IS NULL AND name = ?', (ident, name))
