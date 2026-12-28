"""Quem está no cômodo: cada nome continua presente por um tempo depois de visto."""

from __future__ import annotations

from dataclasses import dataclass

NEW_PERSON = 'Desconhecido (pessoa nova)'


def is_unknown(name: str) -> bool:
    return name.startswith('Desconhecido')


def join_names(names: list[str]) -> str:
    if not names:
        return 'Ninguém'
    return names[0] if len(names) == 1 else ', '.join(names[:-1]) + ' e ' + names[-1]


@dataclass
class PresenceState:
    known: list[str]  # nomes de quem está no cômodo
    unknown: list[str]  # "Desconhecido (...)" presentes
    text: str  # "Ana", "Ana e Desconhecido", "Ninguém"...
    countdown: str  # "agora", "mm:ss" até ficar vazio, ou "—"


class Presence:
    def __init__(self, timeout: float) -> None:
        self.timeout = timeout
        self.seen: dict[str, float] = {}  # nome exibido -> última vez visto

    def __bool__(self) -> bool:
        return bool(self.seen)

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
        """Tempo sem conseguir ver o cômodo (análise com erro, câmera sem imagem) não conta como ausência."""
        self.seen = {name: min(seen + seconds, now) for name, seen in self.seen.items()}

    def expired(self, now: float) -> bool:
        """Ninguém foi visto dentro do tempo da presença (sem tirar ninguém)."""
        return all(now - seen >= self.timeout for seen in self.seen.values())

    def update(self, now: float) -> PresenceState:
        """Tira quem passou do tempo e devolve o estado atual."""
        for name in [n for n, t in self.seen.items() if now - t >= self.timeout]:
            del self.seen[name]
        present = sorted(self.seen)
        known = [n for n in present if not is_unknown(n)]
        unknown = [n for n in present if is_unknown(n)]
        text = join_names(known + (['Desconhecido'] if unknown else []))
        if present:
            unseen = now - max(self.seen.values())
            if unseen < 1.5:
                countdown = 'agora'  # rosto aparecendo agora
            else:
                remaining = max(0, int(self.timeout - unseen + 0.999))
                countdown = f'{remaining // 60:02d}:{remaining % 60:02d}'
        else:
            countdown = '—'
        return PresenceState(known, unknown, text, countdown)
