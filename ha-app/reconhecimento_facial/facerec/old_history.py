"""Conversão do banco das versões antigas (estrutura 1, até o App 1.6.0) e junção do log antigo ao que o banco já tinha.

Até a 1.6.0, uma passagem era uma linha de texto no histórico. Aqui ela é lida de volta para as colunas. A mesma passagem
pode estar também no log (ver old_log.py), com mais detalhes: as duas viram uma só.
"""

from __future__ import annotations

import re
import sqlite3
from bisect import bisect_left, insort
from collections import defaultdict

from . import records
from .passages import cause_of
from .presence import NAMELESS, NO_PERSON, who_is_in
from .vision.light import INFRARED, LOW

OLD_LIGHTS = {'Baixa luminosidade': LOW, 'Infravermelho': INFRARED}  # textos da versão 1.3.82
SAME = 60.0  # s entre a hora de uma passagem no histórico e no log: o histórico só a escrevia depois de o rosto ser esquecido
OLD_TABLES = ('events', 'minutes', 'cpu', 'delays', 'passages', 'similarities', 'readings', 'ignored', 'second_model', 'lights', 'refusals', 'messages')
KEYS = {'minutes': 'at, room', 'cpu': 'at, kind, name', 'delays': 'at, name'}
VISITOR = re.compile(r'(?:Visitante |Desconhecido \()(FACE-\w+)')
RENAMED = re.compile(r'(FACE-\w+) renomeado: (.+) -> (.+)')


def people_in(title: str, names: list[str]) -> list[dict]:
    """Quem tem nome ou ID num texto como "Ana e Visitante FACE-0001"."""
    found = [] if title in NO_PERSON else who_is_in(title, set(names))
    return [{'name': who, 'person_id': visitor[1] if (visitor := VISITOR.match(who)) else None}
            for who in dict.fromkeys(found) if VISITOR.match(who) or not who.startswith(NAMELESS)]


def people_of(result: str, similar: dict[str, float], names: list[str]) -> list[dict]:
    """As pessoas de uma passagem: as reconhecidas e as que se pareceram com o rosto."""
    known = {person['name']: {**person, 'recognized': 1} for person in people_in(result, names)}
    alike = {name: visitor[1] for name in similar if (visitor := VISITOR.match(name))}
    return [{'name': name, 'person_id': alike.get(name), 'recognized': 0, **known.get(name, {}), 'similarity': similar.get(name)} for name in {**similar, **known}]


def renamed_in(text: str) -> tuple[str, str] | None:
    """(nome antigo, ID) de "FACE-0001 renomeado: Ana -> Bia"."""
    found = RENAMED.search(text)
    return (found[2], found[1]) if found else None


def passage_from(at: float, room: str, title: str, lines: list[str], names: list[str]) -> dict:
    """A passagem que o histórico guardava em texto."""
    row: dict = {'at': at, 'room': room, 'ended': at, 'result': title}
    similar: dict[str, float] = {}
    for line in lines:
        if line.startswith('Juntar amostras de '):
            row['guided'] = line[len('Juntar amostras de '):]
        elif line.startswith('Semelhança: '):
            similar = {name: float(value.replace(',', '.')) for name, value in re.findall(r'(.+?) (-?\d,\d+)(?:, |$)', line[len('Semelhança: '):])}
        elif found := re.match(r'Duração: (\d+) s · Maior rosto: (\d+) px(.*)', line):
            row |= {'ended': at + int(found[1]), 'side': int(found[2])}
            for part in filter(None, found[3].split(' · ')):
                if part.lower() in ('de frente', 'virado', 'de perfil'):
                    row['facing'] = part.lower()
                else:
                    row['light'] = OLD_LIGHTS.get(part, part)
        elif 'reason' not in row:
            row |= {'reason': line[:1].lower() + line[1:], 'cause': cause_of(line)}
    return {**row, 'people': people_of(title, similar, names)}


def looks_of(people: list[dict]) -> tuple:
    return tuple(sorted((p['name'], round(p['similarity'], 2)) for p in people if p.get('similarity') is not None))


class Joiner:
    """Junta as passagens do log às que vieram só do histórico, sem repetir nenhuma."""

    def __init__(self, db: sqlite3.Connection) -> None:
        self.db = db
        people: dict[int, list[dict]] = defaultdict(list)
        for ident, name, similarity in db.execute('SELECT passage_id, name, similarity FROM passage_people'):
            people[ident].append({'name': name, 'similarity': similarity})
        self.waiting: dict[tuple, list[tuple]] = defaultdict(list)  # (ambiente, resultado) -> (hora, número, semelhanças), em ordem
        for ident, at, room, result in db.execute('SELECT id, at, room, result FROM passages WHERE started IS NULL AND frames IS NULL'):
            insort(self.waiting[room, result], (at, ident, looks_of(people[ident])))

    def add(self, row: dict) -> None:
        found = self.waiting[row['room'], row['result']]
        looks, first = looks_of(row.get('people', [])), bisect_left(found, (row['at'] - SAME,))
        same = [(abs(at - row['at']), n) for n, (at, _ident, others) in enumerate(found[first:bisect_left(found, (row['at'] + SAME,))], first)
                if not looks or not others or looks == others]
        if not same:
            records.add_passage(self.db, row)
            return
        before, ident, _looks = found.pop(min(same)[1])
        own = {name: value for name, value in row.items() if name not in ('people', 'readings', 'at', 'ended', 'room')}
        ended, = self.db.execute('SELECT ended FROM passages WHERE id = ?', (ident,)).fetchone()
        self.db.execute(f'UPDATE passages SET at = ?, ended = ?{"".join(f", {name} = coalesce({name}, ?)" for name in own)} WHERE id = ?',
                        (row['at'], row['at'] + (ended - before), *own.values(), ident))
        records.add_details(self.db, ident, row)


def convert(db: sqlite3.Connection, ids: dict[str, str]) -> None:
    """Passa tudo para a estrutura nova, dentro da transação de quem chamou. `ids`: nome -> ID do cadastro."""
    have = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    old = [table for table in OLD_TABLES if table in have]
    for table in old:
        db.execute(f'DROP INDEX IF EXISTS {table}_at')
        db.execute(f'ALTER TABLE {table} RENAME TO old_{table}')
    records.create(db)
    if 'messages' in old:
        ids = dict(filter(None, (renamed_in(text) for text, in db.execute("SELECT text FROM old_messages WHERE text LIKE '%renomeado: %'")))) | ids
    names = list(ids)
    _events(db, names)
    for table in old:
        if table in ('events', 'passages', 'similarities', 'readings'):
            continue
        both = ', '.join(name for name, in db.execute(f"SELECT name FROM pragma_table_info('old_{table}')") if name in records.COLUMNS[table])
        picked = both
        if key := KEYS.get(table):  # duas medidas com a mesma hora: a segunda fica um milésimo depois
            picked = both.replace('at', f'at + 0.001 * (row_number() OVER (PARTITION BY {key} ORDER BY rowid) - 1)', 1)
        db.execute(f'INSERT INTO {table} ({both}) SELECT {picked} FROM old_{table}')
    if 'passages' in old:
        _passages(db, names)
    for table in old:
        db.execute(f'DROP TABLE old_{table}')
    records.identify(db, ids)


def _events(db: sqlite3.Connection, names: list[str]) -> None:
    from json import loads
    db.execute("INSERT INTO events (id, at, room, kind, title) SELECT id, at, room, kind, title FROM old_events WHERE kind IN ('presence', 'light')")
    for before, after in OLD_LIGHTS.items():
        db.execute("UPDATE events SET title = ? WHERE kind = 'light' AND title = ?", (after, before))
    for ident, title in db.execute("SELECT id, title FROM events WHERE kind = 'presence'").fetchall():
        records.write(db, records.EVENT_PEOPLE, ({'event_id': ident, **person} for person in people_in(title, names)))
    for at, room, title, lines in db.execute("SELECT at, room, title, lines FROM old_events WHERE kind = 'passage' ORDER BY id").fetchall():
        records.add_passage(db, passage_from(at, room, title, loads(lines), names))


def _passages(db: sqlite3.Connection, names: list[str]) -> None:
    """As passagens da 1.6.0, cujas semelhanças e leituras se ligavam pela hora e pelo ambiente."""
    similar: dict[tuple, dict[str, float]] = defaultdict(dict)
    for at, room, name, value in db.execute('SELECT at, room, name, value FROM old_similarities'):
        similar[at, room][name] = value
    readings: dict[tuple, list[dict]] = defaultdict(list)
    columns = [name for name in records.COLUMNS[records.READINGS] if name not in ('passage_id', 'number')]
    for at, room, *values in db.execute(f'SELECT at, room, {", ".join(columns)} FROM old_readings ORDER BY rowid'):
        readings[at, room].append(dict(zip(columns, values)))
    found = db.execute('SELECT * FROM old_passages ORDER BY rowid')
    columns, joiner = [column[0] for column in found.description], Joiner(db)
    for values in found.fetchall():
        row = dict(zip(columns, values))
        key = row['at'], row['room']
        row['result'] = row['result'] or 'Desconhecido'
        people = people_of(row['result'], similar.pop(key, {}), names)
        joiner.add({**row, 'ended': max(row['at'], row['ended'] or 0), 'cause': cause_of(row['reason']), 'people': people, 'readings': readings.pop(key, [])})
