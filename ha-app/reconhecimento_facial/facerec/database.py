"""O banco do App (app.db): o que muda e não vence. Cadastro das pessoas, câmeras, regiões, alertas e ajustes.

As amostras têm banco próprio, com esta mesma proteção (ver gallery/sample_file.py), e as fotos ficam em arquivo. O histórico tem banco próprio (history.py): é gravado o tempo todo e, se estragar, recomeça com o que ainda der para ler. Este não pode:

- Cada gravação é tudo ou nada e só termina depois de estar no disco.
- Uma cópia conferida fica ao lado (app.db.bak). Se o banco estragar, ele é guardado com outro nome e a cópia entra no lugar.
- O que é apagado é sobrescrito, e a cópia é refeita quando uma pessoa é apagada.
- A conexão abre e fecha a cada uso: ele é pouco usado, e nada fica preso ao arquivo.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sqlite3
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .i18n import t
from .log import error_text, log

VERSION = 2  # 2: as amostras passaram para o samples.db; quem não o conhece não pode abrir este
COPY_EVERY = 60.0  # s entre cópias, e só se algo mudou


def _json(name: str) -> str:
    return f'{name} TEXT CHECK ({name} IS NULL OR json_valid({name}))'


def _flag(name: str, default: int = 0) -> str:
    return f'{name} INTEGER NOT NULL DEFAULT {default} CHECK ({name} IN (0, 1))'


CAMERA = 'REFERENCES cameras(slug) ON DELETE CASCADE ON UPDATE CASCADE'
TABLES = {
    'people': """id TEXT PRIMARY KEY, name TEXT CHECK (name <> ''), hue INTEGER CHECK (hue BETWEEN 0 AND 179), created_at REAL NOT NULL,
        photo_score REAL NOT NULL DEFAULT 0 CHECK (photo_score >= 0), photo_version INTEGER""",
    # quais amostras são de quem e o que foi decidido sobre elas; os números e a origem de cada uma ficam no samples.db
    'samples': f"""id INTEGER PRIMARY KEY, person_id TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE, code TEXT NOT NULL CHECK (length(code) = 10),
        {_flag('original')}, {_flag('released')}, UNIQUE (person_id, code)""",  # released: restaurada pelo usuário, nunca mais suspensa
    'suspensions': f"""sample_id INTEGER PRIMARY KEY REFERENCES samples(id) ON DELETE CASCADE, since REAL NOT NULL,
        origin TEXT NOT NULL CHECK (origin IN ('galeria', 'entrada')), resembles_id TEXT REFERENCES people(id) ON DELETE SET NULL,
        resembles TEXT NOT NULL, {_json('evidence')}, {_json('measures')}""",
    'different_people': """one TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE, other TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
        PRIMARY KEY (one, other), CHECK (one < other)""",
    # key: a do alerta em aberto; encerrado, ele fica sem
    'alerts': """id INTEGER PRIMARY KEY, person_id TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE, key TEXT UNIQUE,
        since REAL NOT NULL, until REAL, content TEXT NOT NULL CHECK (json_valid(content))""",
    'cameras': 'slug TEXT PRIMARY KEY, position INTEGER NOT NULL, room TEXT NOT NULL, source TEXT NOT NULL, motion_entity TEXT NOT NULL, detect_source TEXT NOT NULL',
    'camera_switches': f'camera TEXT NOT NULL {CAMERA}, name TEXT NOT NULL, PRIMARY KEY (camera, name)',  # só os que fogem do padrão
    'exclusion_regions': f'camera TEXT PRIMARY KEY {CAMERA}, content TEXT NOT NULL CHECK (json_valid(content))',
    'settings': 'name TEXT PRIMARY KEY, value TEXT NOT NULL CHECK (json_valid(value))',
    'sessions': 'mark TEXT PRIMARY KEY, until REAL NOT NULL',  # da página, no modo avulso: só o hash
}
KEYED = {'people', 'different_people', 'camera_switches', 'settings', 'sessions'}
INDEXES = (
    'CREATE INDEX people_name ON people (name)',
    'CREATE UNIQUE INDEX samples_original ON samples (person_id) WHERE original = 1',  # uma só do cadastro original
    'CREATE INDEX suspensions_resembles ON suspensions (resembles_id)',
    'CREATE INDEX different_other ON different_people (other)',
    'CREATE INDEX alerts_person ON alerts (person_id)',
)


def _private(path: Path) -> None:
    """Cria o arquivo só para o App: o banco tem as senhas das câmeras."""
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600))


class DatabaseFailure(OSError):
    """Não gravou (disco cheio, sem permissão): nada mudou. É OSError para quem já trata falha de disco."""


class NewerDatabase(RuntimeError):
    """Feito por uma versão mais nova do App: não é mexido."""


class Database:
    label = t('Banco do App')
    version = VERSION
    tables: dict[str, str] = TABLES
    keyed: set[str] = KEYED
    indexes: tuple[str, ...] = INDEXES
    page_size = 4096

    def __init__(self, path: Path, start: bool = True) -> None:
        self.path = path
        self.copy, self._tmp = path.with_name(path.name + '.bak'), path.with_name(path.name + '.bak.tmp')
        self.lock = threading.RLock()  # o laço, a página e o MQTT dividem a conexão
        self._current: sqlite3.Connection | None = None  # a da gravação em andamento
        self._changed = True  # se parou entre uma gravação e a cópia, ela ainda tem o que foi apagado: é refeita ao abrir
        self._copied_at = 0.0
        if start:
            self.start()

    # ----------------------------------------------------------- abertura ---
    @property
    def known(self) -> bool:
        return self.path.exists() or self.copy.exists()

    def start(self) -> None:
        """Confere o arquivo; estragado, dá o lugar à cópia; sem nenhum dos dois, começa vazio."""
        try:
            self._start()
        except DatabaseFailure:
            raise
        except OSError as e:  # sem espaço para trazer a cópia: ela continua inteira, e a próxima partida tenta de novo
            raise DatabaseFailure(t('{label} indisponível: {e}', label=self.label, e=e)) from e

    def _start(self) -> None:
        known, asides = self.known, []
        self._tmp.unlink(missing_ok=True)  # de uma cópia interrompida
        for source in (self.path, self.copy):
            if not source.exists():
                continue
            if source == self.copy:  # a cópia continua ao lado até a próxima
                with contextlib.suppress(sqlite3.Error), contextlib.closing(sqlite3.connect(self.copy)) as db:
                    db.execute('SELECT count(*) FROM sqlite_master').fetchone()  # se parou no meio de uma gravação dela, é desfeita aqui
                _private(self._tmp)
                shutil.copyfile(self.copy, self._tmp)
                os.replace(self._tmp, self.path)
            try:
                self._check()
            except sqlite3.OperationalError as e:  # sem permissão, disco com erro: o arquivo pode estar bom e fica como está
                raise DatabaseFailure(t('{label} indisponível: {e}', label=self.label, e=e)) from e
            except sqlite3.DatabaseError as e:
                asides.append(aside := self._set_aside())
                log(t('{label} ilegível ({e}): guardado como {name}, sem apagar nada', label=self.label, e=e, name=aside.name))
                continue
            if source == self.copy:
                log(t('{label} recuperado da cópia de segurança', label=self.label))
                self.set(recovered=True)
                self._salvage(asides)
            return
        if known:
            log(t('{label} reiniciado: a cópia de segurança também não pôde ser usada', label=self.label))
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            _private(self.path)
            self._check(new=True)
            if known:
                self.set(recovered=True)
                self._salvage(asides)
        except (sqlite3.Error, FileExistsError) as e:
            raise DatabaseFailure(t('{label}: não foi possível criar: {e}', label=self.label, e=e)) from e

    def _salvage(self, asides: list[Path]) -> None:
        """Chamado depois de recomeçar pela cópia, ou vazio: `asides` são os arquivos estragados, guardados."""

    def _set_aside(self) -> Path:
        base = self.path.with_name(f'{self.path.name}.broken-{time.strftime("%Y%m%d-%H%M%S")}')
        aside, n = base, 1
        while aside.exists():
            n += 1
            aside = base.with_name(f'{base.name}-{n}')
        os.replace(self.path, aside)
        os.utime(aside)  # o prazo para apagar conta de agora
        journal = self.path.with_name(self.path.name + '-journal')  # o de um arquivo não serve para outro
        if journal.exists():
            os.replace(journal, aside.with_name(aside.name + '-journal'))
        return aside

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=5, check_same_thread=False, isolation_level=None)
        for setting in ('journal_mode = DELETE', 'synchronous = EXTRA', 'secure_delete = ON', 'foreign_keys = ON'):
            db.execute(f'PRAGMA {setting}')
        return db

    def _check(self, new: bool = False) -> None:
        """Confere o arquivo inteiro e cria as tabelas, se for novo. Vazio, mas com uma cópia ao lado, ele não é novo: perdeu o conteúdo."""
        with contextlib.closing(sqlite3.connect(self.path, timeout=5, isolation_level=None)) as db:
            if (found := db.execute('PRAGMA quick_check').fetchone()[0]) != 'ok':
                raise sqlite3.DatabaseError(str(found)[:80])
            version, = db.execute('PRAGMA user_version').fetchone()
            if version > self.version:
                raise NewerDatabase(t('{label} de uma versão mais nova (estrutura {version}; a deste App é {own}). Atualize o App', label=self.label,
                                      version=version, own=self.version))
            if not version and not new and self.copy.exists():
                raise sqlite3.DatabaseError(t('arquivo vazio'))
            if version < self.version:
                self._create(db, new=version == 0)

    def _create(self, db: sqlite3.Connection, new: bool) -> None:
        """`new` falso: é de uma versão anterior, e até aqui nenhuma mudou as tabelas."""
        if new:
            db.execute(f'PRAGMA page_size = {self.page_size}')
        db.execute('BEGIN IMMEDIATE')
        try:
            for name, columns in self.tables.items() if new else ():
                db.execute(f'CREATE TABLE {name} ({columns}) STRICT{", WITHOUT ROWID" if name in self.keyed else ""}')
            for index in self.indexes if new else ():
                db.execute(index)
            db.execute(f'PRAGMA user_version = {self.version}')
            db.execute('COMMIT')
        except BaseException:
            if db.in_transaction:
                db.execute('ROLLBACK')
            raise

    # ---------------------------------------------------------------- uso ---
    def rows(self, query: str, values: tuple = ()) -> list[tuple]:
        with self.lock:
            if self._current is not None:
                return self._current.execute(query, values).fetchall()
            with contextlib.closing(self._connect()) as db:
                return db.execute(query, values).fetchall()

    @contextlib.contextmanager
    def change(self) -> Iterator[sqlite3.Connection]:
        """Uma gravação: tudo ou nada. Dentro de outra, faz parte dela."""
        with self.lock:
            if self._current is not None:
                yield self._current
                return
            try:
                with contextlib.closing(self._connect()) as db:  # fechar sem COMMIT desfaz
                    self._current = db
                    db.execute('BEGIN IMMEDIATE')
                    yield db
                    db.execute('COMMIT')
            except sqlite3.OperationalError as e:
                raise DatabaseFailure(str(e)) from e
            finally:
                self._current = None
            self._changed = True

    def get(self, name: str, default: Any = None) -> Any:
        found = self.rows('SELECT value FROM settings WHERE name = ?', (name,))
        return json.loads(found[0][0]) if found else default

    def set(self, **values: Any) -> None:
        """Grava ajustes, todos juntos. None apaga."""
        with self.change() as db:
            for name, value in values.items():
                if value is None:
                    db.execute('DELETE FROM settings WHERE name = ?', (name,))
                else:
                    db.execute('INSERT INTO settings VALUES (?, ?) ON CONFLICT DO UPDATE SET value = excluded.value WHERE value <> excluded.value',
                               (name, json.dumps(value, ensure_ascii=False)))

    # -------------------------------------------------------------- cópia ---
    def tick(self, now: bool = False) -> None:
        """Refaz a cópia se algo mudou. `now`: sem esperar o intervalo (pessoa apagada, App parando)."""
        with self.lock:
            if not self._changed and self.copy.exists() or not now and time.monotonic() - self._copied_at < COPY_EVERY and self._copied_at:
                return
            self._copied_at = time.monotonic()
            try:
                self._tmp.unlink(missing_ok=True)
                _private(self._tmp)
                with contextlib.closing(self._connect()) as db, contextlib.closing(sqlite3.connect(self._tmp)) as new:
                    db.backup(new)
                    if new.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                        raise sqlite3.DatabaseError(t('a cópia não confere'))
                with open(self._tmp, 'rb+') as file:
                    os.fsync(file.fileno())
                os.replace(self._tmp, self.copy)
                self._changed = False
            except (OSError, sqlite3.Error) as e:
                if (text := error_text(t('gravar a cópia de segurança ({name})', name=self.path.name), e)) is not None:
                    log(text)
