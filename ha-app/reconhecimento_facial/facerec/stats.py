"""Estatísticas: o resumo de cada dia, a partir do histórico (passagens, presença e luz) e dos contadores por hora.

Só lê o banco do histórico. Um dia que já acabou não muda mais, então o resumo dele fica guardado na memória.
"""

from __future__ import annotations

import re
import time
from collections import Counter
from collections.abc import Collection, Iterator
from dataclasses import dataclass, field
from typing import Any

from .history import LIGHT, PASSAGE, PRESENCE, Event, History
from .passages import BAD_FACE, NOT_LIVE, TOO_CLOSE

NAMELESS = ('Desconhecido', 'Visitante', 'Pessoa nova', 'Alguém não identificado')  # começo do texto de quem não tem nome
EMPTY = ('', 'Ninguém')
LOST = 'Câmera desconectada'
NOT_SEEING = (LOST, 'Reconhecimento desligado', 'Erro na análise')  # o App não sabia se havia alguém
SETTLED = 3600.0  # s depois do fim do dia para o resumo dele não mudar mais (a passagem só é gravada quando termina)

# contadores por hora: do ambiente
DETECTIONS, DETECTION_MS, FOUND, READ, READ_MS = 'procuras', 'procuras_ms', 'rostos', 'analisados', 'analisados_ms'
OBJECTS, EXCLUDED, DETAIL, VIDEO_CPU, REJECTED = 'objetos', 'na_regiao', 'principal_s', 'video_cpu_s', 'rejeitado:'
# do App (sem ambiente)
SECONDS, APP_CPU, PART, MEMORY, CARD = 'medido_s', 'app_cpu_s', 'parte:', 'memoria_mb_s', 'placa_s:'
SECOND, SECOND_MS = 'segundo_modelo', 'segundo_modelo_ms'

# por que a passagem ficou sem nome: começo do motivo -> texto
REASONS = ((BAD_FACE, 'Rosto pequeno, borrado ou de lado'), (NOT_LIVE[:22], 'Foto, tela ou rosto sem detalhe'), (TOO_CLOSE, 'Perto demais da câmera'),
           ('parecido com', 'Semelhança baixa'), ('incerto', 'Dúvida entre duas pessoas'), ('rosto bom', 'Visto por pouco tempo, sem ninguém parecido'))
OTHER_REASON = 'Outros motivos'


def who_is_in(title: str, names: Collection[str]) -> list[str]:
    """Cada um de um texto como "Ana, Bia e Desconhecido"; um nome do cadastro pode ter " e " no meio."""
    known = ''.join(re.escape(name) + '|' for name in sorted(names, key=len, reverse=True))
    return re.findall(rf'({known}.+?)(?:, | e |$)', title)


def named(title: str, names: Collection[str]) -> list[str]:
    return [] if title in EMPTY or title in NOT_SEEING else [who for who in who_is_in(title, names) if not who.startswith(NAMELESS)]


def reason_of(lines: list[str]) -> str:
    """O motivo de uma passagem sem nome, pelo texto que o histórico guarda."""
    first = lines[0].lower() if lines else ''
    return next((text for start, text in REASONS if first.startswith(start)), OTHER_REASON)


def closest(lines: list[str], names: Collection[str]) -> str:
    """A pessoa do cadastro com quem o rosto mais se pareceu ('' se nenhuma)."""
    for line in lines:
        if line.startswith('Semelhança: '):
            text = line[len('Semelhança: '):]
            return next((name for name in sorted(names, key=len, reverse=True) if text.startswith(name + ' ')), '')
    return ''


def light_of(lines: list[str], lights: Collection[str]) -> str:
    last = lines[-1].rsplit(' · ', 1)[-1] if lines else ''
    return last if last in lights else ''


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
    passages: Counter = field(default_factory=Counter)  # (hora, ambiente, nome ou '', luz)
    reasons: Counter = field(default_factory=Counter)  # (ambiente, motivo) das sem nome
    guesses: Counter = field(default_factory=Counter)  # (ambiente, pessoa mais parecida) das sem nome
    last: dict[str, float] = field(default_factory=dict)  # ambiente -> última passagem
    occupied: Any = field(default_factory=Counter)  # (hora, ambiente) -> s com alguém
    stays: Any = field(default_factory=Counter)  # (ambiente, nome) -> s
    lights: Any = field(default_factory=Counter)  # (ambiente, luz) -> s
    lost: Any = field(default_factory=Counter)  # ambiente -> s sem imagem
    counts: Any = field(default_factory=Counter)  # (hora, ambiente, contador)


class Statistics:
    def __init__(self, history: History) -> None:
        self.history = history
        self._done: dict[tuple, Day] = {}

    def days(self, amount: int, names: Collection[str], lights: Collection[str], now: float | None = None) -> list[Day]:
        """Os últimos `amount` dias, do mais antigo até hoje."""
        now = time.time() if now is None else now
        people = tuple(sorted(names))
        found, kept = [], {}
        for back in reversed(range(amount)):
            start, end = day_start(now, back), day_start(now, back - 1)
            key = (start, people)
            day = self._done.get(key) or self._read(start, min(end, now), people, lights)
            if now - end > SETTLED:
                kept[key] = day
            found.append(day)
        self._done = {**{k: d for k, d in self._done.items() if k[1] == people and k[0] >= day_start(now, 60)}, **kept}
        return found

    def _read(self, start: float, end: float, names: Collection[str], lights: Collection[str]) -> Day:
        day = Day(start)
        states: dict[tuple[str, str], tuple[float, str]] = {(kind, room): (start, title) for kind, room, title in self.history.states_before(start)}
        for event in self.history.between(start, end):
            if event.kind == PASSAGE:
                self._passage(day, event, names, lights)
                continue
            since, title = states.get((event.kind, event.room), (event.at, ''))
            self._state(day, event.kind, event.room, title, since, event.at, names)
            states[event.kind, event.room] = event.at, event.title
        for (kind, room), (since, title) in states.items():
            self._state(day, kind, room, title, since, end, names)
        for at, room, name, value in self.history.counts(start, end):
            day.counts[time.localtime(at).tm_hour, room, name] += value
        return day

    @staticmethod
    def _passage(day: Day, event: Event, names: Collection[str], lights: Collection[str]) -> None:
        who = (named(event.title, names) or [''])[0]
        day.passages[time.localtime(event.at).tm_hour, event.room, who, light_of(event.lines, lights)] += 1
        day.last[event.room] = max(event.at, day.last.get(event.room, 0.0))
        if not who:
            day.reasons[event.room, reason_of(event.lines)] += 1
            if guess := closest(event.lines, names):
                day.guesses[event.room, guess] += 1

    @staticmethod
    def _state(day: Day, kind: str, room: str, title: str, since: float, until: float, names: Collection[str]) -> None:
        """Um estado (quem está, luz) que durou de `since` a `until`."""
        length = max(0.0, until - since)
        if kind == LIGHT and title:
            day.lights[room, title] += length
        elif kind == PRESENCE and title == LOST:
            day.lost[room] += length
        elif kind == PRESENCE and title not in EMPTY and title not in NOT_SEEING:
            for hour, seconds in by_hour(since, until):
                day.occupied[hour, room] += seconds
            for name in set(named(title, names)):
                day.stays[room, name] += length
