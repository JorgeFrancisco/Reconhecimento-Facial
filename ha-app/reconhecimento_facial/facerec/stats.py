"""Estatísticas: o resumo de cada dia, a partir do histórico (passagens, presença e luz) e dos contadores por hora.

Só lê o banco do histórico. Um dia que já acabou não muda mais, então o resumo dele fica guardado na memória.
"""

from __future__ import annotations

import sys
import time
from collections import Counter
from collections.abc import Collection, Iterator
from dataclasses import dataclass, field
from typing import Any

from .i18n import t
from .history import LIGHT, PASSAGE, PRESENCE, Event, History, Person
from .passages import BAD_FACE, CAUSES, GOOD_UNKNOWN, LOOKALIKE, NOT_LIVE, TOO_CLOSE, UNCERTAIN
from .presence import LOST, NAMELESS, NO_PERSON

SETTLED = 3600.0  # s depois do fim do dia para o resumo dele não mudar mais (a passagem só é gravada quando termina)

# contadores por hora: do ambiente
DETECTIONS, DETECTION_MS, FOUND, READ, READ_MS = 'procuras', 'procuras_ms', 'rostos', 'analisados', 'analisados_ms'
OBJECTS, EXCLUDED, DETAIL, VIDEO_CPU, REJECTED = 'objetos', 'na_regiao', 'principal_s', 'video_cpu_s', 'rejeitado:'
# do App (sem ambiente)
SECONDS, APP_CPU, PART, MEMORY, CARD = 'medido_s', 'app_cpu_s', 'parte:', 'memoria_mb_s', 'placa_s:'
SECOND, SECOND_MS = 'segundo_modelo', 'segundo_modelo_ms'

# por que a passagem ficou sem nome: causa -> texto
REASONS = {CAUSES[BAD_FACE]: t('Rosto pequeno, borrado ou de lado'), CAUSES[NOT_LIVE]: t('Foto, tela ou rosto sem detalhe'),
           CAUSES[TOO_CLOSE]: t('Perto demais da câmera'),
           CAUSES[LOOKALIKE]: t('Semelhança baixa'), CAUSES[UNCERTAIN]: t('Dúvida entre duas pessoas'),
           CAUSES[GOOD_UNKNOWN]: t('Visto por pouco tempo, sem ninguém parecido')}
OTHER_REASON = t('Outros motivos')


def name_of(person: Person, people: dict[str, str]) -> str:
    """O nome de hoje (`people`: ID -> nome); quem saiu do cadastro fica com o da época, e um visitante não tem ('')."""
    return people.get(person.id or '') or ('' if person.name.startswith(NAMELESS) else person.name)


def day_start(now: float, back: int = 0) -> float:
    """Meia-noite de `back` dias atrás, no horário local."""
    year, month, day = time.localtime(now)[:3]
    return time.mktime((year, month, day - back, 0, 0, 0, 0, 0, -1))


def by_hour(start: float, end: float) -> Iterator[tuple[int, float]]:
    """O intervalo dividido pelas horas do relógio: (hora, segundos)."""
    while start < end:
        moment = time.localtime(start)
        stop = min(end, start + 3600 - moment.tm_min * 60 - moment.tm_sec - start % 1)
        if stop <= start:
            return
        yield moment.tm_hour, stop - start
        start = stop


@dataclass
class Day:
    """Tudo em Counter; os de tempo e os contadores têm valores com vírgula."""

    start: float
    passages: Counter = field(default_factory=Counter)  # (hora, ambiente, com nome?, luz)
    people: Counter = field(default_factory=Counter)  # (ambiente, nome) -> passagens
    reasons: Counter = field(default_factory=Counter)  # (ambiente, motivo) das sem nome
    guesses: Counter = field(default_factory=Counter)  # (ambiente, pessoa mais parecida) das sem nome
    last: dict[str, float] = field(default_factory=dict)  # ambiente -> última passagem
    occupied: Any = field(default_factory=Counter)  # (hora, ambiente) -> s com alguém
    stays: Any = field(default_factory=Counter)  # (ambiente, nome) -> s
    lights: Any = field(default_factory=Counter)  # (ambiente, luz) -> s
    lost: Any = field(default_factory=Counter)  # ambiente -> s sem imagem
    counts: Any = field(default_factory=Counter)  # (hora, ambiente, contador)
    seen: set[str] = field(default_factory=set)  # IDs de quem aparece no dia, e os nomes de quem não está no cadastro


class Statistics:
    def __init__(self, history: History) -> None:
        self.history = history
        self._done: dict[float, Day] = {}  # os dias que já acabaram, com os nomes de `_known`
        self._known: dict[str, str] = {}

    def days(self, amount: int, people: dict[str, str], lights: Collection[str], now: float | None = None) -> list[Day]:
        """Os últimos `amount` dias, do mais antigo até hoje. `people`: ID -> nome no cadastro."""
        now = time.time() if now is None else now
        changed: set[str] = set()
        if people != self._known:  # só os dias em que aparece quem entrou, saiu ou mudou de nome são lidos de novo
            for ident, name in people.items() ^ self._known.items():
                changed |= {ident, name}
        found, kept = [], {start: day for start, day in self._done.items() if start >= day_start(now, 60) and day.seen.isdisjoint(changed)}
        names = set(people.values())
        for back in reversed(range(amount)):
            start, end = day_start(now, back), day_start(now, back - 1)
            day = kept.get(start) or self._read(start, min(end, now), people, names, lights)
            if now - end > SETTLED:
                kept[start] = day
            found.append(day)
        self._done, self._known = kept, dict(people)
        return found

    def _read(self, start: float, end: float, people: dict[str, str], names: set[str], lights: Collection[str]) -> Day:
        day = Day(start)
        states = {(event.kind, event.room): (start, event) for event in self.history.states_before(start)}
        events = self.history.between(start, end)
        for person in (person for event in (*(event for _since, event in states.values()), *events) for person in event.people):
            if person.id:
                day.seen.add(sys.intern(person.id))
            if person.id not in people:
                day.seen.add(sys.intern(person.name))
        for event in events:
            if event.kind == PASSAGE:
                self._passage(day, event, people, names, lights)
                continue
            if before := states.get((event.kind, event.room)):
                self._state(day, before[1], before[0], event.at, people)
            states[event.kind, event.room] = event.at, event
        for since, event in states.values():
            self._state(day, event, since, end, people)
        for at, room, name, value in self.history.counts(start, end):
            day.counts[time.localtime(at).tm_hour, room, name] += value
        return day

    @staticmethod
    def _passage(day: Day, event: Event, people: dict[str, str], names: set[str], lights: Collection[str]) -> None:
        who = next(filter(None, (name_of(p, people) for p in event.people if p.recognized)), '')
        day.passages[time.localtime(event.at).tm_hour, event.room, bool(who), event.light if event.light in lights else ''] += 1
        day.last[event.room] = max(event.at, day.last.get(event.room, 0.0))
        if who:
            day.people[event.room, who] += 1
        else:
            day.reasons[event.room, REASONS.get(event.cause or '', OTHER_REASON)] += 1
            closest = next((p for p in event.people if p.similarity is not None), None)
            if closest is not None and (guess := name_of(closest, people)) in names:
                day.guesses[event.room, guess] += 1

    @staticmethod
    def _state(day: Day, event: Event, since: float, until: float, people: dict[str, str]) -> None:
        """Um estado (quem está, luz) que durou de `since` a `until`."""
        length, room = max(0.0, until - since), event.room
        if event.kind == LIGHT and event.title:
            day.lights[room, event.title] += length
        elif event.kind == PRESENCE and event.title == LOST:
            day.lost[room] += length
        elif event.kind == PRESENCE and event.title not in NO_PERSON:
            for hour, seconds in by_hour(since, until):
                day.occupied[hour, room] += seconds
            for name in {name_of(p, people) for p in event.people} - {''}:
                day.stays[room, name] += length
