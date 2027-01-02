"""Quem está no ambiente: cada nome continua presente por um tempo depois de visto."""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass, field

from .i18n import joined, stored, t

NEW_PERSON = t('Desconhecido (pessoa nova)')
UNIDENTIFIED = t('Alguém não identificado')  # rosto visto, sem ninguém com nome no ambiente
NAMELESS = (t('Desconhecido'), t('Visitante'), t('Pessoa nova'), UNIDENTIFIED)  # começo do texto de quem não tem nome
EMPTY = ('', t('Ninguém'))
LOST = t('Câmera desconectada')
NOT_SEEING = (LOST, t('Reconhecimento desligado'), t('Erro na análise'))  # o App não sabia se havia alguém
NO_PERSON = (*EMPTY, *NOT_SEEING)


def who_is_in(title: str, names: Collection[str]) -> list[str]:
    """Cada um de um texto como "Ana, Bia e Desconhecido"; um nome do cadastro pode ter " e " no meio."""
    parts, found, at = re.split('(, | e )', title), [], 0  # os textos ficam nas posições pares, com os separadores entre eles
    while at < len(parts):
        # o maior trecho que é um nome do cadastro; se nenhum for, só este pedaço
        end = next((end for end in range(len(parts), at, -2) if ''.join(parts[at:end]) in names), at + 1)
        found.append(''.join(parts[at:end]))
        at = end + 1
    return [who for who in found if who]


def shown_name(name: str) -> str:
    """Um nome guardado: só o de quem não tem cadastro é traduzido."""
    return stored(name) if name.startswith(NAMELESS) else name


def shown(title: str, names: Collection[str]) -> str:
    """Um texto guardado de quem estava no ambiente, pronto para outro idioma: só o que não é nome de alguém é traduzido."""
    who = [name if name in names else shown_name(name) for name in who_is_in(title, names)]
    text = stored(title) if not who or title in (*EMPTY, *NOT_SEEING) else join_names(who)
    return text if text == title else title


def is_unknown(name: str) -> bool:
    return name.startswith('Desconhecido')


def join_names(names: list[str]) -> str:
    if not names:
        return t('Ninguém')
    return names[0] if len(names) == 1 else joined(t(' e '), [joined(', ', names[:-1]), names[-1]])


def clock(seconds: float) -> str:
    """O tempo que falta, em mm:ss, arredondado para cima."""
    remaining = max(0, int(seconds + 0.999))
    return f'{remaining // 60:02d}:{remaining % 60:02d}'


def situation(countdown: str) -> str:
    """A contagem por extenso: à vista agora ou em quanto tempo sai ('' se não há contagem)."""
    return t('Na imagem agora') if countdown == 'agora' else t('Fora de vista, sai em {countdown}', countdown=countdown) if ':' in countdown else ''


@dataclass
class PresenceState:
    known: list[str]  # nomes de quem está no ambiente
    unknown: list[str]  # "Desconhecido (...)" presentes
    text: str  # "Ana", "Ana e Desconhecido", "Alguém não identificado", "Ninguém"...
    countdown: str  # "agora", "mm:ss" até ficar vazio, ou "—"
    unidentified: bool = False  # só há rosto que não deu para identificar
    left: dict[str, str] = field(default_factory=dict)  # a contagem de cada nome: um pode estar à vista e o outro não


class Presence:
    def __init__(self, timeout: float) -> None:
        self.timeout = timeout
        self.seen: dict[str, float] = {}  # nome exibido -> última vez visto
        self.unidentified_at: float | None = None  # último rosto sem nome (não conta como nome nem acelera a análise)

    def __bool__(self) -> bool:
        return bool(self.seen)

    def mark_unidentified(self, now: float) -> None:
        """Há um rosto de verdade no ambiente, mas não foi possível saber de quem."""
        self.unidentified_at = now

    def clear(self) -> None:
        self.seen.clear()
        self.unidentified_at = None

    def mark(self, name: str, now: float) -> None:
        self.seen[name] = now

    def forget(self, name: str) -> None:
        self.seen.pop(name, None)

    def rename(self, old: str, new: str) -> None:
        if old in self.seen:
            self.seen[new] = self.seen.pop(old)

    def replace(self, old: str, new: str | None) -> None:
        """O nome `old` deixou de existir; quem estava com ele era `new` (None: não se sabe quem)."""
        seen = self.seen.pop(old, None)
        if seen is not None and new:
            self.seen[new] = max(seen, self.seen.get(new, seen))

    def extend(self, seconds: float, now: float) -> None:
        """Tempo sem conseguir ver o ambiente (análise com erro, câmera sem imagem) não conta como ausência."""
        self.seen = {name: min(seen + seconds, now) for name, seen in self.seen.items()}
        if self.unidentified_at is not None:
            self.unidentified_at = min(self.unidentified_at + seconds, now)

    def expired(self, now: float) -> bool:
        """Ninguém foi visto dentro do tempo da presença (sem tirar ninguém)."""
        times = [*self.seen.values(), *([] if self.unidentified_at is None else [self.unidentified_at])]
        return all(now - seen >= self.timeout for seen in times)

    def _countdown(self, seen: float, now: float) -> str:
        unseen = now - seen
        if unseen < 1.5:
            return 'agora'  # rosto aparecendo agora
        return clock(self.timeout - unseen)

    def update(self, now: float) -> PresenceState:
        """Tira quem passou do tempo e devolve o estado atual."""
        for name in [n for n, t in self.seen.items() if now - t >= self.timeout]:
            del self.seen[name]
        if self.unidentified_at is not None and now - self.unidentified_at >= self.timeout:
            self.unidentified_at = None
        present = sorted(self.seen)
        known = [n for n in present if not is_unknown(n)]
        unknown = [n for n in present if is_unknown(n)]
        if present:  # o rosto sem nome costuma ser dessa mesma pessoa num quadro ruim: não vale depois que ela sai
            self.unidentified_at = None
        unidentified = self.unidentified_at is not None
        text = UNIDENTIFIED if unidentified else join_names([shown_name(n) for n in known] + ([t('Desconhecido')] if unknown else []))
        last = max(self.seen.values(), default=self.unidentified_at)
        countdown = '—' if last is None else self._countdown(last, now)
        return PresenceState(known, unknown, text, countdown, unidentified, {n: self._countdown(t, now) for n, t in self.seen.items()})
