"""Histórico: quem esteve em cada ambiente, cada passagem e cada mudança de luz. Só texto e números, sem imagem.

Fica num banco SQLite ao lado da galeria, e o que passa do prazo (`days`) é apagado sozinho. Um problema no banco nunca
para o reconhecimento: o erro vai para o log e o App segue sem guardar.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

from .log import error_text, log
from .passages import angle_label
from .vision.light import INFRARED, LOW

PRESENCE, PASSAGE, LIGHT = 'presence', 'passage', 'light'
OLD_LIGHTS = {'Baixa luminosidade': LOW, 'Infravermelho': INFRARED}  # textos da versão 1.3.82
DAYS = 30  # dias guardados (padrão)
MIN_DAYS, MAX_DAYS = 1, 365
CLEAN_INTERVAL = 3600.0  # s entre limpezas do que venceu
MAX_ROWS = 2000  # linhas de uma consulta


@dataclass
class Event:
    at: float
    room: str  # slug do ambiente
    kind: str
    title: str
    lines: list[str] = field(default_factory=list)


def passage_lines(passage: dict) -> list[str]:
    """Os detalhes de uma passagem, por extenso."""
    lines = [passage['motivo'][:1].upper() + passage['motivo'][1:]] if passage.get('motivo') else []
    if passage.get('cadastro_guiado'):
        lines.append(f'Juntar amostras de {passage["cadastro_guiado"]}')
    if passage.get('semelhanca'):
        lines.append('Semelhança: ' + ', '.join(f'{name} {value:.2f}'.replace('.', ',') for name, value in passage['semelhanca'].items()))
    seconds = f'{passage["duracao_s"]:.0f} s'
    parts = [f'Duração: {seconds}', f'Maior rosto: {passage["maior_rosto_px"]} px']
    if angle := passage.get('angulo_rosto'):
        parts.append(angle_label(angle['lateral']).capitalize())
    if (light := passage.get('luz_rosto')) and light.get('luz'):
        parts.append(light['luz'])
    return [*lines, ' · '.join(parts)]


class History:
    def __init__(self, path: Path, days: float = DAYS) -> None:
        self.path, self.days = path, days
        self._last: dict[tuple[str, str], str] = {}  # último título de cada (tipo, ambiente): só entra o que mudou
        self._clean_at = 0.0
        self._db: sqlite3.Connection | None = None
        try:
            self._db = self._open()
        except sqlite3.OperationalError as e:  # sem espaço, sem permissão: o arquivo pode estar bom, então fica como está
            log(f'Histórico indisponível: {e}')
        except sqlite3.DatabaseError as e:
            log(f'Histórico ilegível ({e}): será reiniciado. A galeria não é afetada')
            self._restart()

    def _open(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=5, check_same_thread=False, isolation_level=None)
        try:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('PRAGMA synchronous=NORMAL')
            db.execute('CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, at REAL NOT NULL, room TEXT NOT NULL, '
                       'kind TEXT NOT NULL, title TEXT NOT NULL, lines TEXT NOT NULL)')
            db.execute('CREATE INDEX IF NOT EXISTS events_at ON events (at)')
            for old, new in OLD_LIGHTS.items():
                db.execute('UPDATE events SET title = ? WHERE kind = ? AND title = ?', (new, LIGHT, old))
            db.execute('SELECT count(*) FROM events').fetchone()
        except sqlite3.DatabaseError:
            db.close()
            raise
        return db

    def _restart(self) -> None:
        try:
            os.replace(self.path, self.path.with_name(self.path.name + '.ilegivel'))
            for extra in ('-wal', '-shm'):
                self.path.with_name(self.path.name + extra).unlink(missing_ok=True)
            self._db = self._open()
        except (OSError, sqlite3.Error) as e:
            log(f'Histórico indisponível: {e}')

    def _run(self, what: str, sql: str, values: tuple) -> list[tuple]:
        if self._db is None:
            return []
        try:
            return self._db.execute(sql, values).fetchall()
        except sqlite3.Error as e:
            if (text := error_text(f'{what} o histórico', e)) is not None:
                log(text)
            return []

    def add(self, event: Event) -> None:
        self._run('gravar', 'INSERT INTO events (at, room, kind, title, lines) VALUES (?, ?, ?, ?, ?)',
                  (event.at, event.room, event.kind, event.title, json.dumps(event.lines, ensure_ascii=False)))

    def changed(self, kind: str, room: str, title: str, at: float) -> None:
        """Um estado (quem está, luz): só entra quando muda, também em relação ao de antes de o App reiniciar."""
        if (kind, room) not in self._last:
            before = self._run('ler', 'SELECT title FROM events WHERE kind = ? AND room = ? ORDER BY id DESC LIMIT 1', (kind, room))
            self._last[kind, room] = before[0][0] if before else ''
        if title != self._last[kind, room]:
            self._last[kind, room] = title
            self.add(Event(at, room, kind, title))

    def find(self, room: str = '', kind: str = '', limit: int = 100) -> list[Event]:
        """Os mais novos primeiro. Sem ambiente ou tipo: todos."""
        rows = self._run('ler', "SELECT at, room, kind, title, lines FROM events WHERE (? = '' OR room = ?) AND (? = '' OR kind = ?) "
                                'ORDER BY at DESC, id DESC LIMIT ?', (room, room, kind, kind, min(max(limit, 1), MAX_ROWS)))
        return [Event(at, where, what, title, json.loads(lines)) for at, where, what, title, lines in rows]

    def clean(self, now: float | None = None) -> None:
        """Apaga o que passou do prazo, no máximo uma vez por hora."""
        if now is None:
            if time.monotonic() < self._clean_at:
                return
            self._clean_at, now = time.monotonic() + CLEAN_INTERVAL, time.time()
        self._run('limpar', 'DELETE FROM events WHERE at < ?', (now - self.days * 86400,))

    def keep(self, days: float) -> None:
        self.days = min(max(days, MIN_DAYS), MAX_DAYS)
        self._clean_at = 0.0

    def close(self) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None
