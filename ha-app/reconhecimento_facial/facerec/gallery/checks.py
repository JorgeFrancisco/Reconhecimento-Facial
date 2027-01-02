"""O resultado da conferência de suspeitas em disco (suspects.db), para não conferir o cadastro inteiro a cada partida.

Nada aqui é único: sem o arquivo, ou com ele estragado ou de outras regras, tudo é conferido de novo.

Uma pessoa só está no arquivo enquanto o resultado dela vale para as amostras que as outras têm nele. Por isso, quem precisa ser revisto
sai na mesma gravação em que entra quem o afetou: parar no meio de uma conferência não deixa resultado velho.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import sqlite3
import threading
from collections.abc import Iterable, Iterator
from dataclasses import asdict
from pathlib import Path
from typing import NamedTuple

from ..i18n import t
from ..log import error_text, log
from . import suspects
from .crowd import Crowd
from .suspects import Checked, Pair, Suspicion, fingerprint

NAME = 'suspects.db'
_lock = threading.Lock()  # uma conferência cancelada pode ainda estar gravando quando a nova começa
Pairs = dict[tuple[str, str], Pair]


def rules() -> str:
    """Muda quando muda o código das regras ou o deste arquivo: o que foi guardado antes não serve."""
    return hashlib.sha256(Path(suspects.__file__).read_bytes() + Path(__file__).read_bytes()).hexdigest()


def digest(crowd: Crowd, person: str) -> str:
    """Muda quando muda qualquer amostra da pessoa, ou a ordem delas."""
    state = [(m.identity_id, m.named, [fingerprint(s) for s in m.normal], [fingerprint(s) for s in m.night]) for m in crowd.groups[person]]
    return hashlib.sha256(json.dumps(state).encode()).hexdigest()


class Kept(NamedTuple):
    known: dict[str, Checked]
    pairs: Pairs
    unpaired: set[str]  # conferidas, mas sem a comparação dos cadastros parecidos
    gone: bool  # havia alguém que não está mais no cadastro, ou que mudou


class Closed(sqlite3.Error):
    """A conferência foi cancelada: o que ela tinha para gravar já não serve."""


class Checks:
    """O arquivo, aberto por uma conferência."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._closed = False

    def close(self) -> None:
        """Depois disto, esta conferência não grava mais nada."""
        with _lock:
            self._closed = True

    @contextlib.contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        with _lock, contextlib.closing(sqlite3.connect(self.path, timeout=5, isolation_level=None)) as db:
            if self._closed:
                raise Closed
            db.execute('PRAGMA secure_delete = ON')
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS rules (code TEXT NOT NULL) STRICT')
            if db.execute('SELECT code FROM rules').fetchall() != [(code := rules(),)]:
                for table in ('people', 'pairs', 'rules'):
                    db.execute(f'DROP TABLE IF EXISTS {table}')
                db.execute('CREATE TABLE rules (code TEXT NOT NULL) STRICT')
                db.execute('INSERT INTO rules VALUES (?)', (code,))
                db.execute("""CREATE TABLE people (name TEXT PRIMARY KEY, ids TEXT NOT NULL, digest TEXT NOT NULL, near INTEGER NOT NULL, found TEXT NOT NULL,
                    alike TEXT NOT NULL, paired INTEGER NOT NULL DEFAULT 0) STRICT, WITHOUT ROWID""")
                db.execute("""CREATE TABLE pairs (one TEXT NOT NULL, other TEXT NOT NULL, one_id TEXT NOT NULL, other_id TEXT NOT NULL,
                    similarity REAL NOT NULL, PRIMARY KEY (one, other)) STRICT, WITHOUT ROWID""")
                db.execute('CREATE INDEX pairs_other ON pairs (other)')
            yield db
            db.execute('COMMIT')  # sem chegar aqui, fechar desfaz

    def discard(self) -> None:
        with contextlib.suppress(OSError):
            self.path.unlink(missing_ok=True)
            self.path.with_name(self.path.name + '-journal').unlink(missing_ok=True)

    def _failed(self, e: Exception) -> None:
        """Sem o arquivo, a próxima partida confere tudo: é mais lento, mas certo."""
        if isinstance(e, Closed):
            return
        self.discard()
        if isinstance(e, sqlite3.DatabaseError) and not isinstance(e, sqlite3.OperationalError):
            log(t('A conferência das amostras guardada está ilegível e será refeita'))
            return
        if (text := error_text(t('guardar a conferência das amostras'), e)) is not None:
            log(text)

    def load(self, crowd: Crowd) -> Kept:
        """O que ainda vale para estas amostras."""
        known: dict[str, Checked] = {}
        unpaired, gone = set(), False
        if not self.path.exists():
            return Kept({}, {}, set(), False)
        try:
            with self._open() as db:
                people, pairs = db.execute('SELECT * FROM people').fetchall(), db.execute('SELECT * FROM pairs').fetchall()
            for name, _, code, near, found, alike, paired in people:
                if name not in crowd.at or digest(crowd, name) != code:
                    gone = True
                    continue
                known[name] = Checked([Suspicion(**{**s, 'evidence': tuple(s['evidence'])}) for s in json.loads(found)], bool(near), json.loads(alike))
                if not paired:
                    unpaired.add(name)
            for c in known.values():
                c.alike = [name for name in c.alike if name in crowd.at]
            return Kept(known, {(a, b): Pair((i, j), value) for a, b, i, j, value in pairs if a in known and b in known}, unpaired, gone)
        except (sqlite3.Error, OSError, ValueError, TypeError) as e:
            self._failed(e)
            return Kept({}, {}, set(), False)

    def save(self, crowd: Crowd, checked: dict[str, Checked], outdated: Iterable[str]) -> None:
        """Entram as conferidas e saem as que precisam ser revistas: tudo ou nada."""
        try:
            with self._open() as db:
                names = [(name,) for name in {*checked, *outdated}]
                for query in ('DELETE FROM people WHERE name = ?', 'DELETE FROM pairs WHERE one = ?', 'DELETE FROM pairs WHERE other = ?'):
                    db.executemany(query, names)
                db.executemany('INSERT INTO people (name, ids, digest, near, found, alike) VALUES (?, ?, ?, ?, ?, ?)', (
                    (name, ' '.join(m.identity_id for m in crowd.groups[name]), digest(crowd, name), int(c.near), json.dumps([asdict(s) for s in c.found], ensure_ascii=False),
                     json.dumps(c.alike, ensure_ascii=False)) for name, c in checked.items()))
        except (sqlite3.Error, OSError) as e:
            self._failed(e)

    def keep_only(self, crowd: Crowd) -> None:
        """Quem saiu do cadastro sai daqui."""
        try:
            with self._open() as db:
                gone = [name for name, in db.execute('SELECT name FROM people').fetchall() if name not in crowd.at]
        except (sqlite3.Error, OSError) as e:
            return self._failed(e)
        if gone:
            self.save(crowd, {}, gone)

    def forget(self, identity_id: str) -> None:
        """O ID foi apagado: sai agora tudo o que fala dele. Quem o citava é conferido de novo na próxima partida."""
        if not self.path.exists():
            return
        try:
            with self._open() as db:
                names = [name for name, in db.execute('SELECT name FROM people WHERE instr(ids, ?)', (identity_id,))]
                db.execute('DELETE FROM pairs WHERE ? IN (one_id, other_id)', (identity_id,))
                db.execute('DELETE FROM people WHERE instr(ids, ?) OR instr(found, ?)', (identity_id, identity_id))
                for name in names:
                    db.execute('DELETE FROM pairs WHERE ? IN (one, other)', (name,))
                    db.execute('DELETE FROM people WHERE instr(alike, ?)', (json.dumps(name, ensure_ascii=False),))
        except (sqlite3.Error, OSError) as e:
            self._failed(e)

    def save_pairs(self, names: set[str], pairs: Pairs) -> None:
        """Os cadastros parecidos com os destas pessoas: a conferência delas terminou."""
        try:
            with self._open() as db:
                db.executemany('INSERT OR REPLACE INTO pairs VALUES (?, ?, ?, ?, ?)', [
                    (*key, *p.ids, p.similarity) for key, p in pairs.items() if not names.isdisjoint(key)])
                db.executemany('UPDATE people SET paired = 1 WHERE name = ?', [(name,) for name in names])
        except (sqlite3.Error, OSError) as e:
            self._failed(e)
