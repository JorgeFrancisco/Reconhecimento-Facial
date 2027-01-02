"""O banco das amostras (samples.db): os números de cada uma, de onde ela veio e os números do segundo modelo.

Fica separado do app.db porque é muito maior e muda de outro jeito: uma amostra é gravada uma vez, e depois só pode sair. Por isso a
cópia de segurança (samples.db.bak) recebe só as que chegaram e perde só as que saíram, sem ser refeita inteira. Um estrago nos números
de uma amostra também não passa para a cópia, que já a tinha.

- Cada amostra tem um código calculado dos números dela. Se não conferir, ela volta da cópia; sem cópia, fica no banco, mas sem uso.
- Se o arquivo inteiro estragar, a cópia entra no lugar, e as amostras ainda legíveis do estragado são aproveitadas.
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
import sys
import time
from collections.abc import Iterable, Iterator
from functools import partial
from pathlib import Path
from typing import NamedTuple

import numpy as np

from ..i18n import t
from ..database import COPY_EVERY, Database
from ..log import error_text, log
from .sample import INFO_FIELDS, Sample, SampleInfo, info_of, with_info
from .suspects import fingerprints

NAME = 'samples.db'
# o que chegou e o que saiu de uma pessoa, do banco (main) para a cópia (copy); o número de uma linha nunca se repete (ver `tables`)
COPY_PERSON = (
    'DELETE FROM copy.samples WHERE person_id = :person AND id NOT IN (SELECT id FROM main.samples WHERE person_id = :person)',
    '''INSERT INTO copy.samples SELECT * FROM main.samples WHERE person_id = :person
        AND id NOT IN (SELECT id FROM copy.samples WHERE person_id = :person)''',
    '''DELETE FROM copy.second WHERE sample_id IN (SELECT id FROM copy.samples WHERE person_id = :person)
        AND NOT EXISTS (SELECT 1 FROM main.second AS kept WHERE kept.id = copy.second.id)''',
    '''INSERT INTO copy.second SELECT new.* FROM main.second AS new JOIN main.samples AS s ON s.id = new.sample_id
        WHERE s.person_id = :person AND NOT EXISTS (SELECT 1 FROM copy.second AS old WHERE old.id = new.id)''',
)
BATCH = 2000  # amostras conferidas de cada vez
NORM_TOLERANCE = 0.0011  # a de clean.UNIT_TOLERANCE, com folga para o arredondamento
WHOLE = {'frames', 'format'}
TYPES = {'room': 'TEXT', 'how': 'TEXT', **dict.fromkeys(WHOLE, 'INTEGER')}
INFO = ', '.join(INFO_FIELDS)
ROW = f'id, person_id, code, light, {INFO}, v'

Pair = tuple[str, np.ndarray]  # modelo e números


class Stored(NamedTuple):
    id: int
    person_id: str
    code: str
    light: str
    sample: Sample | None  # None: os números não conferem
    paired: bool = False  # tem os do segundo modelo


def to_blob(vector) -> bytes:
    """Os números com 5 casas, como sempre foram gravados (ver sample.numbers), em binário."""
    return np.asarray(vector, np.float32).round(5).astype(np.float64).round(5).astype('<f4').tobytes()


def from_blob(blob: bytes) -> np.ndarray:
    return np.frombuffer(bytearray(blob), '<f4')  # bytearray: pode ser alterado, como os demais


def info_values(info: SampleInfo | None) -> tuple:
    found = (getattr(info, name, None) for name in INFO_FIELDS)
    return tuple(round(v) if v is not None and name in WHOLE else v for name, v in zip(INFO_FIELDS, found, strict=True))


def decode(rows: list[tuple], size: int) -> list[Stored]:
    """Linhas de ROW -> amostras conferidas: a quantidade de números, a norma e o código."""
    width = size * 4
    block = from_blob(b''.join(r[-1] if len(r[-1]) == width else bytes(width) for r in rows)).reshape(-1, size)
    with np.errstate(all='ignore'):
        fits = np.abs(np.linalg.norm(block.astype(np.float64), axis=1) - 1) <= NORM_TOLERANCE  # NaN: falso
    found = []
    for n, (row, code) in enumerate(zip(rows, fingerprints(block), strict=True)):
        ident, person_id, known_as, light, *info, _ = row
        good = bool(fits[n]) and code == known_as
        info = [sys.intern(v) if type(v) is str else v for v in info]  # o ambiente e a origem se repetem
        origin = SampleInfo(*info) if any(v is not None for v in info) else None
        sample = with_info(block[n], origin) if good else None
        if sample is not None:
            sample.place, sample.code = (block, n), code
        found.append(Stored(ident, sys.intern(person_id), known_as, sys.intern(light), sample))
    return found


class SampleFile(Database):
    label = t('Banco das amostras')
    version = 1
    tables = {
        # AUTOINCREMENT: um número nunca volta a ser usado, e a cópia sabe o que chegou e o que saiu só por ele
        'samples': f"""id INTEGER PRIMARY KEY AUTOINCREMENT, person_id TEXT NOT NULL CHECK (person_id <> ''), code TEXT NOT NULL CHECK (length(code) = 10),
            light TEXT NOT NULL CHECK (light IN ('normal', 'baixa')), {', '.join(f'{name} {TYPES.get(name, "REAL")}' for name in INFO_FIELDS)},
            v BLOB NOT NULL CHECK (length(v) > 0 AND length(v) % 4 = 0), UNIQUE (person_id, code)""",
        'second': """id INTEGER PRIMARY KEY AUTOINCREMENT, sample_id INTEGER NOT NULL UNIQUE REFERENCES samples(id) ON DELETE CASCADE,
            model TEXT NOT NULL, v BLOB NOT NULL CHECK (length(v) > 0 AND length(v) % 4 = 0)""",
        'settings': Database.tables['settings'],  # o modelo que fez as amostras
    }
    keyed = {'settings'}
    indexes = ('CREATE INDEX samples_code ON samples (code)',)
    page_size = 16384  # em páginas de 4 KB cabe uma amostra só, e quase metade do arquivo fica vazia

    def __init__(self, path: Path) -> None:
        """Só confere, recupera ou cria o arquivo em `start`: quem apenas lê não mexe nele."""
        super().__init__(path, start=False)
        self._copy_checked = False
        self._touched: set[str] = set()  # pessoas com amostras gravadas ou apagadas desde a última cópia

    # ----------------------------------------------------------- leitura ---
    def read(self, size: int | None = None) -> Iterator[Stored]:
        """Todas as amostras, na ordem em que chegaram. `size`: quantos números tem cada uma."""
        with self.lock, contextlib.closing(self._connect()) as db:
            db.text_factory = partial(str, encoding='utf-8', errors='replace')  # um texto estragado não impede de abrir as outras
            if size is None:
                size = (db.execute('SELECT length(v) / 4 FROM samples LIMIT 1').fetchone() or (1,))[0]
            paired = {i for i, in db.execute('SELECT sample_id FROM second')}
            cursor = db.execute(f'SELECT {ROW} FROM samples ORDER BY id')
            while rows := cursor.fetchmany(BATCH):
                for found in decode(rows, size):
                    yield found._replace(paired=found.id in paired)

    def pairs(self) -> Iterator[tuple[str, str, np.ndarray]]:
        """(código, modelo, números) do segundo modelo."""
        for code, model, blob in self.rows('SELECT code, model, second.v FROM second JOIN samples ON samples.id = sample_id ORDER BY second.id'):
            yield code, model, from_blob(blob)

    # ---------------------------------------------------------- gravação ---
    def put(self, db: sqlite3.Connection, person_id: str, code: str, light: str, sample: np.ndarray, pair: Pair | None = None) -> bool:
        """Grava uma amostra, no lugar da que houver com o mesmo código. Devolve se ela tem os números do segundo modelo.

        Sem `pair`, aproveita os que outra pessoa já tenha para a mesma amostra (visitante que ganhou nome).
        """
        self._touched.add(person_id)
        known = (pair[0], to_blob(pair[1])) if pair is not None else db.execute(
            'SELECT model, second.v FROM second JOIN samples ON samples.id = sample_id WHERE code = ? LIMIT 1', (code,)).fetchone()
        db.execute('DELETE FROM samples WHERE person_id = ? AND code = ?', (person_id, code))
        values = (person_id, code, light, *info_values(info_of(sample)), to_blob(sample))
        ident = db.execute(f'INSERT INTO samples (person_id, code, light, {INFO}, v) VALUES ({", ".join("?" * len(values))})', values).lastrowid
        if known is not None:
            db.execute('INSERT INTO second (sample_id, model, v) VALUES (?, ?, ?)', (ident, *known))
        return known is not None

    def put_pair(self, db: sqlite3.Connection, person_id: str, code: str, pair: Pair) -> None:
        self._touched.add(person_id)
        found = db.execute('SELECT id FROM samples WHERE person_id = ? AND code = ?', (person_id, code)).fetchone()
        if found is not None:
            db.execute('DELETE FROM second WHERE sample_id = ?', found)
            db.execute('INSERT INTO second (sample_id, model, v) VALUES (?, ?, ?)', (*found, pair[0], to_blob(pair[1])))

    def remove(self, samples: Iterable[tuple[str, str]], people: Iterable[str] = ()) -> None:
        samples, people = list(samples), list(people)
        if samples or people:
            with self.change() as db:
                self._touched.update(people, (person_id for person_id, _ in samples))
                db.executemany('DELETE FROM samples WHERE person_id = ? AND code = ?', samples)
                db.executemany('DELETE FROM samples WHERE person_id = ?', [(i,) for i in people])

    # ------------------------------------------------------- recuperação ---
    def recover(self, broken: list[int], size: int) -> list[Stored]:
        """Traz da cópia as amostras cujos números não conferem. Devolve as que voltaram."""
        if not self.copy.exists():
            return []
        try:
            with contextlib.closing(sqlite3.connect(self.copy)) as copy:
                rows = [row for i in broken if (row := copy.execute(f'SELECT {ROW} FROM samples WHERE id = ?', (i,)).fetchone()) is not None]
            good = [(row, found) for row, found in zip(rows, decode(rows, size), strict=True) if found.sample is not None] if rows else []
            with self.change() as db:
                db.executemany(f'UPDATE samples SET (person_id, code, light, {INFO}, v) = ({", ".join("?" * (len(INFO_FIELDS) + 4))}) WHERE id = ?',
                               [(*row[1:], row[0]) for row, _ in good])
            return [found for _, found in good]
        except (sqlite3.Error, OSError) as e:
            log(error_text(t('recuperar amostras da cópia de segurança'), e) or '')
            return []

    def _salvage(self, asides: list[Path]) -> None:
        """Aproveita o que ainda dá para ler dos arquivos estragados: as amostras mais novas que a cópia."""
        for aside in asides:
            before = self.rows('SELECT count(*) FROM samples')[0][0]
            try:
                with contextlib.closing(sqlite3.connect(aside)) as old:
                    old.execute('SELECT count(*) FROM sqlite_master').fetchone()  # se nem isto abre, não há o que aproveitar
                    self._take_readable(old)
            except sqlite3.DatabaseError:
                pass
            if found := self.rows('SELECT count(*) FROM samples')[0][0] - before:
                log(t('Banco das amostras: {found} amostras aproveitadas de {name}', found=found, name=aside.name))

    def _take_readable(self, old: sqlite3.Connection) -> None:
        def one(query: str, *values):
            with contextlib.suppress(sqlite3.DatabaseError):
                return old.execute(query, values).fetchone()
            return None
        if self.get('model') is None and (model := one("SELECT value FROM settings WHERE name = 'model'")):
            with self.change() as db:
                db.execute("INSERT INTO settings VALUES ('model', ?)", model)
        last = [n[0] for n in (one('SELECT max(id) FROM samples'), one("SELECT seq FROM sqlite_sequence WHERE name = 'samples'"),
                               self.rows('SELECT coalesce(max(id), 0) + 10000 FROM samples')[0]) if n is not None and n[0]]
        for start in range(1, last[0] + 1, BATCH):  # uma por uma: a página estragada leva só as dela
            rows = [row for i in range(start, min(start + BATCH, last[0] + 1)) if (row := one(f'SELECT {ROW} FROM samples WHERE id = ?', i)) is not None]
            groups: dict[int, list[tuple]] = {}
            for row in rows:
                groups.setdefault(len(row[-1]) // 4, []).append(row)
            with self.change() as db:
                for size, group in groups.items():
                    for s in decode(group, size):
                        if s.sample is not None and not db.execute('SELECT 1 FROM samples WHERE person_id = ? AND code = ?', s[1:3]).fetchone():
                            pair = one('SELECT model, v FROM second WHERE sample_id = ?', s.id)
                            self.put(db, s.person_id, s.code, s.light, s.sample, (pair[0], from_blob(pair[1])) if pair is not None else None)

    # -------------------------------------------------------------- cópia ---
    def tick(self, now: bool = False) -> None:
        """Atualiza a cópia, se algo mudou. Na primeira vez depois de abrir, também confere se ela está boa."""
        with self.lock:
            if self._copy_checked and not self._changed or not now and self._copied_at and time.monotonic() - self._copied_at < COPY_EVERY:
                return
            self._copied_at = time.monotonic()
            try:
                if (quick := self._copy_checked) or self._copy_is_good():
                    self._copy_checked = False  # se falhar no meio, a próxima confere de novo
                    self._update_copy(quick)
                    self._copied()
                    return
            except (OSError, sqlite3.Error) as e:
                if (text := error_text(t('gravar a cópia de segurança ({name})', name=self.path.name), e)) is not None:
                    log(text)
                return
            self._changed = True
            super().tick(now=True)
            if not self._changed:
                self._copied()

    def _copied(self) -> None:
        self._copy_checked, self._changed = True, False
        self._touched.clear()

    def _copy_is_good(self) -> bool:
        if not self.copy.exists():
            return False
        try:
            with contextlib.closing(sqlite3.connect(self.copy)) as db:
                good = (db.execute('PRAGMA quick_check').fetchone()[0], db.execute('PRAGMA user_version').fetchone()[0]) == ('ok', self.version)
        except sqlite3.OperationalError:  # ocupada ou sem permissão: não é estrago
            raise
        except sqlite3.DatabaseError:
            good = False
        if not good:
            log(t('A cópia de segurança {name} está ilegível e será refeita', name=self.copy.name))
            self.copy.with_name(self.copy.name + '-journal').unlink(missing_ok=True)
        return good

    def _update_copy(self, quick: bool) -> None:
        """Leva para a cópia só o que chegou e o que saiu.

        `quick`: sabendo pela última cópia o que mudou, sem comparar as duas inteiras. As quantidades são conferidas no fim.
        """
        with contextlib.closing(self._connect()) as db:
            db.execute('ATTACH ? AS copy', (os.fspath(self.copy),))
            db.execute('PRAGMA copy.synchronous = EXTRA')
            db.execute('PRAGMA copy.secure_delete = ON')  # quem é apagado também é sobrescrito na cópia
            db.execute('BEGIN IMMEDIATE')
            for table, key in () if quick and self._copy_people(db) else (('samples', 'id, person_id, code'), ('second', 'id, sample_id')):
                db.execute(f'DELETE FROM copy.{table} WHERE id IN (SELECT id FROM (SELECT {key} FROM copy.{table} EXCEPT SELECT {key} FROM main.{table}))')
                db.execute(f'INSERT INTO copy.{table} SELECT * FROM main.{table} WHERE id IN '
                           f'(SELECT id FROM (SELECT {key} FROM main.{table} EXCEPT SELECT {key} FROM copy.{table}))')
            db.execute('DELETE FROM copy.settings')
            db.execute('INSERT INTO copy.settings SELECT * FROM main.settings')
            db.execute('COMMIT')

    def _copy_people(self, db: sqlite3.Connection) -> bool:
        """Só as pessoas que mudaram. Falso: no fim as quantidades não bateram, e é preciso comparar tudo."""
        for person in self._touched:
            for query in COPY_PERSON:
                db.execute(query, {'person': person})
        return all(db.execute(f'SELECT (SELECT count(*) FROM main.{t}) = (SELECT count(*) FROM copy.{t})').fetchone()[0] for t in ('samples', 'second'))
