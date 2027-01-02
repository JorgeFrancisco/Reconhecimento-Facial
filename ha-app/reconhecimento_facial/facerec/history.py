"""Banco do App: o histórico (quem esteve em cada ambiente, cada passagem e cada mudança de luz), os registros e os contadores
por hora das estatísticas. Só texto e números, sem imagem. As tabelas estão em records.py.

Fica num SQLite ao lado da galeria. O que passa do prazo (`days`) é apagado sozinho, menos a tabela de pessoas, que segue o
cadastro. Um problema no banco nunca para o reconhecimento: o erro vai para o log e o App segue sem guardar.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from . import old_history, old_log, records
from .gallery.people_store import ACTIVITY
from .gallery.store import aside_name
from .i18n import capital, joined, number, stored, t
from .log import error_text, log
from .presence import shown_name

PRESENCE, PASSAGE, LIGHT = 'presence', 'passage', 'light'
DAYS = 30  # dias guardados (padrão)
MIN_DAYS, MAX_DAYS = 1, 365
REOPEN_EVERY = 60.0  # s entre tentativas de abrir o histórico indisponível (disco cheio na partida)
RESCUE_EVERY = 3600.0  # s entre recomeços por arquivo estragado, se o disco continuar estragando
CLEAN_INTERVAL = 3600.0  # s entre limpezas do que venceu
CLEAN_SLICE = 600.0  # s de registros apagados de cada vez, para a limpeza não segurar o reconhecimento
MAX_ROWS = 2000  # linhas de uma consulta
MAX_RECORDS = 50_000  # o mesmo, para as tabelas de registros (ver records.py)


@dataclass
class Person:
    """Alguém num registro: o nome da época e o ID do cadastro, se houver."""

    name: str
    id: str | None = None
    similarity: float | None = None
    recognized: bool = True


@dataclass
class Event:
    at: float
    room: str  # slug do ambiente
    kind: str
    title: str
    lines: list[str] = field(default_factory=list)  # os detalhes de uma passagem, por extenso
    people: list[Person] = field(default_factory=list)  # numa passagem, da mais parecida à menos
    cause: str | None = None  # por que a passagem ficou sem nome (ver passages.py)
    light: str | None = None


def passage_lines(row: dict, people: list[Person]) -> list[str]:
    """Os detalhes de uma passagem, por extenso."""
    lines: list[str] = [capital(stored(row['reason']))] if row['reason'] else []
    if row['guided']:
        lines.append(t('Juntar amostras de {name}', name=row['guided']))
    if similar := [shown_name(p.name) + ' ' + number(p.similarity) for p in people if p.similarity is not None]:
        lines.append(t('Semelhança: {similar}', similar=joined(', ', similar)))
    parts: list[str] = [t('Duração: {seconds:.0f} s', seconds=row['ended'] - row['at'])]
    if row['side'] is not None:
        parts.append(t('Maior rosto: {side} px', side=row['side']))
    return [*lines, joined(' · ', [*parts, *(capital(stored(text)) for text in (row['facing'], row['light']) if text)])]


class History:
    def __init__(self, path: Path, days: float = DAYS, people: dict[str, str] | None = None) -> None:
        """`people`: ID -> nome de quem está no cadastro, para ligar os registros antigos, que só tinham o nome."""
        self.path, self.days, self.people = path, days, people or {}
        self._synced: dict[str, str] | None = None
        self._activity: dict[str, tuple] = {}
        self._writing = threading.RLock()  # uma gravação por vez: a conexão é dividida entre o laço e a página
        self._last: dict[tuple[str, str], str] = {}  # último título de cada (tipo, ambiente): só entra o que mudou
        self._clean_at = self._rescued_at = 0.0
        self._tried_at, self._closed = time.monotonic(), False
        self._db: sqlite3.Connection | None = None
        if path.exists() and not path.stat().st_size:
            log(t('Histórico vazio: recomeça do zero. A galeria não é afetada'))
        try:
            self._db = self._open()
        except sqlite3.OperationalError as e:  # sem espaço, sem permissão: o arquivo pode estar bom, então fica como está
            log(t('Histórico indisponível: {e}', e=e))
        except sqlite3.DatabaseError as e:
            log(t('Histórico ilegível ({e}): será reiniciado. A galeria não é afetada', e=e))
            self._restart()
        except Exception as e:  # noqa: BLE001 - a conversão falhou e foi desfeita: o arquivo está como antes
            log(error_text(t('converter o histórico, que fica indisponível e sem alteração'), e) or '')

    def _open(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=5, check_same_thread=False, isolation_level=None)
        try:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('PRAGMA synchronous=NORMAL')
            version, = db.execute('PRAGMA user_version').fetchone()
            if version > records.VERSION:
                raise sqlite3.OperationalError(t('o banco é de uma versão mais nova do App (estrutura {version})', version=version))
            if version < records.VERSION:
                self._prepare(db)
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('SELECT count(*) FROM events').fetchone()
        except Exception:
            db.close()
            raise
        return db

    def reopen(self) -> bool:
        """Indisponível desde a partida: tenta de novo de vez em quando. Verdadeiro: acabou de voltar."""
        if self._db is not None or self._closed or time.monotonic() - self._tried_at < REOPEN_EVERY:
            return False
        self._tried_at = time.monotonic()
        with self._writing, contextlib.suppress(Exception):  # o motivo já foi para o log na primeira vez
            self._db = self._open()
            log(t('Histórico disponível novamente'))
        return self._db is not None

    def _prepare(self, db: sqlite3.Connection) -> None:
        """Banco novo, ou de uma versão antiga: cria as tabelas ou converte, tudo ou nada."""
        version, = db.execute('PRAGMA user_version').fetchone()
        old = not version and db.execute("SELECT 1 FROM sqlite_master WHERE name = 'events'").fetchone() is not None
        db.execute('BEGIN IMMEDIATE')
        try:
            if old:
                old_history.convert(db, {name: ident for ident, name in self.people.items()})
            elif version == 2:
                for column in records.PEOPLE_ACTIVITY:
                    db.execute(f'ALTER TABLE people ADD COLUMN {column}')
            records.create(db)  # as tabelas que ainda não existem
            if wrong := db.execute('PRAGMA foreign_key_check').fetchall():
                raise ValueError(t('{wrong} registros sem o dono', wrong=len(wrong)))
            db.execute("INSERT INTO meta VALUES ('records_since', ?) ON CONFLICT DO NOTHING", (time.time(),))
            db.execute(f'PRAGMA user_version = {records.VERSION}')
            db.execute('COMMIT')
        except Exception:
            db.execute('ROLLBACK')
            raise
        if old:
            log(t('Histórico convertido para a estrutura nova'))

    def _restart(self) -> None:
        """Guarda o arquivo estragado com outro nome e recomeça com o que ainda der para ler dele."""
        self._db, self._synced, self._activity = None, None, {}
        try:
            os.replace(self.path, aside := aside_name(self.path))
            self.path.with_name(self.path.name + '-shm').unlink(missing_ok=True)
            if (wal := self.path.with_name(self.path.name + '-wal')).exists():  # as últimas gravações: acompanham o arquivo delas
                os.replace(wal, aside.with_name(aside.name + '-wal'))
            self._db = self._open()
            found = records.take_readable(aside, self._db)
            log(t('Histórico reiniciado com {found} registros aproveitados de {name}', found=found, name=aside.name))
        except (OSError, sqlite3.Error) as e:
            log(t('Histórico indisponível: {e}', e=e))

    def _rescued(self, db: sqlite3.Connection, e: sqlite3.Error) -> bool:
        """O erro é de arquivo estragado, e o histórico já recomeçou: vale tentar de novo."""
        if getattr(e, 'sqlite_errorcode', 0) & 0xFF not in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
            return False
        with self._writing:
            if self._db is db:  # senão, outra linha de execução já cuidou disso
                if self._rescued_at and time.monotonic() - self._rescued_at < RESCUE_EVERY:  # o disco continua estragando: não insiste
                    return False
                self._rescued_at = time.monotonic()
                log(t('Histórico estragado ({e}): será reiniciado com o que puder ser lido. A galeria não é afetada', e=e))
                db.close()
                self._restart()
            return self._db is not None

    def _run(self, what: str, sql: str, values: tuple) -> list[tuple]:
        if (db := self._db) is None:
            return []
        try:
            if sql.startswith('SELECT'):
                return db.execute(sql, values).fetchall()
            with self._writing:
                return db.execute(sql, values).fetchall()
        except sqlite3.Error as e:
            if self._rescued(db, e):
                return self._run(what, sql, values)
            if (text := error_text(t('ler o histórico') if what == 'ler' else t('gravar o histórico'), e)) is not None:
                log(text)
            return []

    def _write(self, what: str, work: Callable[[sqlite3.Connection], object]) -> bool:
        """Grava tudo ou nada; False se não deu."""
        with self._writing:
            if (db := self._db) is None:
                return False
            try:
                db.execute('BEGIN IMMEDIATE')
                try:
                    work(db)
                    db.execute('COMMIT')
                except Exception:
                    if db.in_transaction:  # com o arquivo estragado ou o disco cheio, o próprio SQLite já pode ter desfeito
                        db.execute('ROLLBACK')
                    raise
            except sqlite3.Error as e:
                if self._rescued(db, e):
                    return self._write(what, work)
                if (text := error_text(t('gravar {what}', what=what), e)) is not None:
                    log(text)
                return False
        return True

    def record(self, table: str, rows: list[dict]) -> bool:
        """Guarda os registros (ver records.py); False se não deu, e quem chamou escreve no log."""
        return self._write(t('os registros'), lambda db: records.write(db, table, rows))

    def records(self, table: str, room: str = '', start: float = 0.0, end: float = float('inf'), limit: int = MAX_ROWS) -> dict:
        """Uma tabela de registros, dos mais novos aos mais antigos: os nomes das colunas e as linhas."""
        own = records.COLUMNS[table]
        if table in records.OF_A_PASSAGE:
            names, source = ['at', 'room', *own], f'{table} t JOIN passages p ON p.id = t.passage_id'
            picked, order = ['p.at', 'p.room', *(f't.{name}' for name in own)], 'p.at DESC, p.id DESC, ' + ('t.number' if 'number' in own else 't.similarity DESC')
        else:
            names, source, picked, order = own, f'{table} p', own, 'p.at DESC'
        rows = self._run('ler', f"SELECT {', '.join(picked)} FROM {source} WHERE (? = '' OR p.room = ?) AND p.at >= ? AND p.at < ? ORDER BY {order} LIMIT ?",
                         (room, room, start, end, min(max(limit, 1), MAX_RECORDS)))
        return {'columns': names, 'rows': rows}

    def sync_people(self, people: dict[str, str]) -> None:
        """Deixa a tabela de pessoas igual ao cadastro (ID -> nome). Quem foi apagado sai, e os registros ficam só com o nome."""
        if people is self._synced or people == self._synced:  # o índice do cadastro devolve o mesmo enquanto nada muda
            return

        def sync(db: sqlite3.Connection) -> None:
            for ident in {row[0] for row in db.execute('SELECT id FROM people')} - set(people):
                db.execute('DELETE FROM people WHERE id = ?', (ident,))
            db.executemany('INSERT INTO people (id, name) VALUES (?, ?) ON CONFLICT DO UPDATE SET name = excluded.name',
                           people.items() - (self._synced or {}).items())
        if self._write(t('as pessoas'), sync):
            self._synced = people

    def activity(self) -> dict[str, dict] | None:
        """O que muda a cada reconhecimento (ver gallery.people_store.ACTIVITY), por ID; None sem banco."""
        if self._db is None:
            return None
        rows = self._run('ler', f'SELECT id, {", ".join(ACTIVITY)} FROM people WHERE recognitions IS NOT NULL', ())
        return {ident: {**dict(zip(ACTIVITY, values)), 'face_light': json.loads(values[-1] or '{}')} for ident, *values in rows}

    def save_activity(self, activity: dict[str, dict]) -> bool:
        """Só de quem mudou desde a última vez. Falso: não há onde gravar."""
        rows = {ident: (*(d[name] for name in ACTIVITY[:-1]), json.dumps(d['face_light'])) for ident, d in activity.items()}
        changed = [(*values, ident) for ident, values in rows.items() if self._activity.get(ident) != values]
        if changed and self._write(t('a atividade das pessoas'), lambda db: db.executemany(
                f'UPDATE people SET {", ".join(f"{name} = ?" for name in ACTIVITY)} WHERE id = ?', changed)):
            self._activity = rows
        return self._db is not None

    def light_days(self) -> dict:
        """A luz de dia aprendida em cada câmera (minutos dos últimos dias)."""
        old = self.path.with_name('light_reference.json')  # até a 1.8.0
        if old.exists():
            try:
                days = json.loads(old.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                days = {}
            if self.save_light_days(days if isinstance(days, dict) else {}):
                old.unlink()
        found = self._run('ler', "SELECT value FROM meta WHERE name = 'light_days'", ())
        return json.loads(found[0][0]) if found else {}

    def save_light_days(self, days: dict) -> bool:
        return self._write(t('a luminosidade dos dias'), lambda db: db.execute(
            "INSERT INTO meta VALUES ('light_days', ?) ON CONFLICT DO UPDATE SET value = excluded.value", (json.dumps(days),)))

    def records_since(self) -> float | None:
        """Desde quando os registros vêm para cá em vez do log; None se o log de antes já foi trazido, ou se não há banco."""
        found = self._run('ler', "SELECT value FROM meta WHERE name = 'records_since'", ())
        return found[0][0] if found else None

    def bring_old_log(self, lines: list[str], slugs: dict[str, str]) -> int:
        """Traz o log das versões antigas, uma vez só, tudo ou nada. Devolve quantas linhas viraram registro."""
        if (since := self.records_since()) is None:
            return 0
        ids = {name: ident for ident, name in self.people.items()}
        found = old_log.read(lines, slugs, since, list(ids))
        ids = dict(filter(None, (old_history.renamed_in(row['text']) for row in found.get(records.MESSAGES, ())))) | ids

        def bring(db: sqlite3.Connection) -> None:
            joiner = old_history.Joiner(db)
            for table, rows in found.items():
                if table == records.PASSAGES:
                    for row in rows:
                        joiner.add(row)
                else:
                    records.write(db, table, rows)
            records.identify(db, ids)
            db.execute("UPDATE meta SET value = NULL WHERE name = 'records_since'")
        if not self._write(t('o log antigo'), bring):
            raise OSError(t('o banco não gravou'))
        return sum(len(rows) for rows in found.values())

    def add(self, event: Event) -> None:
        """Um estado (quem está, luz). As passagens entram por `record`."""
        def insert(db: sqlite3.Connection) -> None:
            added = db.execute('INSERT INTO events (at, room, kind, title) VALUES (?, ?, ?, ?)', (event.at, event.room, event.kind, event.title)).lastrowid
            records.write(db, records.EVENT_PEOPLE, ({'event_id': added, 'name': p.name, 'person_id': p.id} for p in event.people))
        self._write(t('o histórico'), insert)

    def changed(self, kind: str, room: str, title: str, at: float, people: Iterable[Person] = ()) -> None:
        """Um estado (quem está, luz): só entra quando muda, também em relação ao de antes de o App reiniciar."""
        if (kind, room) not in self._last:
            before = self._run('ler', 'SELECT title FROM events WHERE kind = ? AND room = ? ORDER BY at DESC, id DESC LIMIT 1', (kind, room))
            self._last[kind, room] = before[0][0] if before else ''
        if title != self._last[kind, room]:
            self._last[kind, room] = title
            self.add(Event(at, room, kind, title, people=list(people)))

    def find(self, room: str = '', kind: str = '', limit: int = 100) -> list[Event]:
        """Os mais novos primeiro. Sem ambiente ou tipo: todos."""
        limit = min(max(limit, 1), MAX_ROWS)
        found = self._read(room, kind, 0.0, float('inf'), limit)
        return found[:-limit - 1:-1]

    def between(self, start: float, end: float) -> list[Event]:
        """Tudo de um intervalo, do mais antigo ao mais novo."""
        return self._read('', '', start, end, -1)

    def _read(self, room: str, kind: str, start: float, end: float, limit: int) -> list[Event]:
        """Estados e passagens, do mais antigo ao mais novo; `limit`: no máximo os mais novos de cada (-1: todos)."""
        found: list[Event] = []
        values: tuple
        values_of: tuple
        where, values = 'at >= ? AND at < ?', (start, end)
        if room:
            where, values = f'room = ? AND {where}', (room, *values)
        if kind != PASSAGE:
            picked = f'SELECT id FROM events WHERE {"kind = ? AND " if kind else ""}{where} ORDER BY at DESC, id DESC LIMIT ?'
            values_of = (*filter(None, [kind]), *values, limit)
            people = self._people('event_people', 'event_id', picked, values_of)
            found += [Event(at, where_, what, title, people=people.get(ident, [])) for ident, at, where_, what, title in
                      self._run('ler', f'SELECT id, at, room, kind, title FROM events WHERE id IN ({picked}) ORDER BY at, id', values_of)]
        if kind in ('', PASSAGE):
            picked, values_of = f'SELECT id FROM passages WHERE {where} ORDER BY at DESC, id DESC LIMIT ?', (*values, limit)
            people = self._people('passage_people', 'passage_id', picked, values_of)
            columns = ('id', 'at', 'room', 'ended', 'result', 'reason', 'cause', 'guided', 'light', 'facing', 'side')
            for values_ in self._run('ler', f'SELECT {", ".join(columns)} FROM passages WHERE id IN ({picked}) ORDER BY at, id', values_of):
                row = dict(zip(columns, values_))
                seen = people.get(row['id'], [])
                found.append(Event(row['at'], row['room'], PASSAGE, row['result'], passage_lines(row, seen), seen, row['cause'], row['light']))
        return sorted(found, key=lambda e: e.at)

    def _people(self, table: str, owner: str, picked: str, values: tuple) -> dict[int, list[Person]]:
        """De quem é cada registro escolhido por `picked`: número do registro -> pessoas."""
        extra = 'similarity, recognized' if table == 'passage_people' else 'NULL, 1'
        people: dict[int, list[Person]] = {}
        for ident, name, person, similarity, recognized in self._run(
                'ler', f'SELECT {owner}, name, person_id, {extra} FROM {table} WHERE {owner} IN ({picked}) ORDER BY {owner}, 4 DESC', values):
            people.setdefault(ident, []).append(Person(name, person, similarity, bool(recognized)))
        return people

    def states_before(self, at: float) -> list[Event]:
        """Como cada ambiente estava nessa hora: o último registro de cada tipo."""
        picked = 'SELECT id FROM events WHERE kind = ? AND room = ? AND at < ? ORDER BY at DESC, id DESC LIMIT 1'
        found = []
        for kind in (PRESENCE, LIGHT):
            room = ''
            # de um ambiente ao seguinte pelo índice, sem ler os registros
            while room := next(iter(self._run('ler', 'SELECT min(room) FROM events WHERE kind = ? AND room > ?', (kind, room))), (None,))[0]:
                people = self._people('event_people', 'event_id', picked, (kind, room, at))
                found += [Event(when, room, kind, title, people=people.get(ident, [])) for ident, when, title in
                          self._run('ler', f'SELECT id, at, title FROM events WHERE id IN ({picked})', (kind, room, at))]
        return found

    def count(self, numbers: dict[tuple[str, str], float], now: float) -> None:
        """Soma na hora atual: (ambiente, ou '' para o App; contador) -> valor."""
        rows = [(room, name, value) for (room, name), value in numbers.items() if value]
        if rows:
            moment = time.localtime(now)
            hour = int(now) - moment.tm_min * 60 - moment.tm_sec
            self._run('gravar', f'INSERT INTO counts (at, room, name, value) VALUES {", ".join(["(?, ?, ?, ?)"] * len(rows))} '
                                'ON CONFLICT (at, room, name) DO UPDATE SET value = value + excluded.value',
                      tuple(v for room, name, value in rows for v in (hour, room, name, value)))

    def counts(self, start: float, end: float) -> list[tuple[int, str, str, float]]:
        return self._run('ler', 'SELECT at, room, name, value FROM counts WHERE at >= ? AND at < ?', (start, end))

    def versions(self, start: float, end: float, rooms: list[str]) -> list[dict]:
        """O uso de cada versão do App no período, da mais nova à mais antiga. `version` None: antes de o App registrar a versão."""
        spans: list[list] = [[0.0, None]]
        for at, version in self._run('ler', 'SELECT at, version FROM starts ORDER BY at', ()):
            if version != spans[-1][1]:
                spans.append([at, version])
        marks = ', '.join('?' * len(rooms))
        found: dict[str | None, dict[str, list[float]]] = {}
        for (since, version), (until, _next) in zip(spans, [*spans[1:], [end, None]], strict=True):
            a, b = max(since, start), min(until, end)
            if a >= b:
                continue
            sums = {
                'detection': f'sum(detections * detection_ms), sum(detections) FROM minutes WHERE at >= ? AND at < ? AND room IN ({marks})',
                'face': f'sum(faces * face_ms), sum(faces) FROM minutes WHERE at >= ? AND at < ? AND room IN ({marks})',
                'cpu': "sum(percent), count(*) FROM cpu WHERE at >= ? AND at < ? AND kind = 'App'",
                # vazio: nenhum rosto em nenhum ambiente no mesmo minuto; só assim duas versões se comparam de verdade
                'empty': "sum(percent), count(*) FROM cpu c WHERE at >= ? AND at < ? AND kind = 'App' AND NOT EXISTS "
                         '(SELECT 1 FROM minutes m WHERE m.at > c.at - 70 AND m.at < c.at + 10 AND m.faces > 0)',
                'open': 'sum(open_ms), count(*) FROM starts WHERE at >= ? AND at < ?',
                'save': 'sum(ms), count(*) FROM saves WHERE at >= ? AND at < ?'}
            total = found.setdefault(version, {name: [0.0, 0.0] for name in sums})
            for name, sql in sums.items():
                (amount, times), = self._run('ler', f'SELECT {sql}', (a, b, *(rooms if marks in sql and 'room IN' in sql else ()))) or [(0, 0)]
                total[name][0] += amount or 0
                total[name][1] += times or 0
        return [{'version': version, 'minutes': total['cpu'][1], **{name: amount / times if times else None for name, (amount, times) in total.items()}}
                for version, total in reversed(found.items()) if any(times for _amount, times in total.values())]

    def counting_since(self) -> float | None:
        """A primeira hora com contadores guardados."""
        rows = self._run('ler', 'SELECT min(at) FROM counts', ())
        return rows[0][0] if rows else None

    def clean(self, now: float | None = None) -> None:
        """Apaga o que passou do prazo: uma fatia por vez e, sem mais nada vencido, só depois de uma hora. Com `now`, apaga tudo."""
        if now is not None:
            while self._clean_slice(now):
                pass
        elif time.monotonic() >= self._clean_at and not self._clean_slice(time.time()):
            self._clean_at = time.monotonic() + CLEAN_INTERVAL

    def _clean_slice(self, now: float) -> bool:
        """Apaga os registros vencidos mais antigos de cada tabela. Falso: não há mais nenhum, ou não foi possível apagar."""
        expired, more = now - self.days * 86400, False
        for table in records.EXPIRES:
            oldest = next(iter(self._run('ler', f'SELECT min(at) FROM {table}', ())), (None,))[0]
            if oldest is not None and oldest < expired:
                more |= self._write(t('a limpeza do histórico'), lambda db, sql=f'DELETE FROM {table} WHERE at < ?',
                                    until=min(expired, oldest + CLEAN_SLICE):  # type: ignore[misc]
                                    db.execute(sql, (until,)))
        return more

    def keep(self, days: float) -> None:
        self.days = min(max(days, MIN_DAYS), MAX_DAYS)
        self._clean_at = 0.0

    def close(self) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None
        self._closed = True
