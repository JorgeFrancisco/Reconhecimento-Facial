"""As amostras de todas as pessoas num instante, juntas por nome, para a conferência. Nenhum número é copiado.

Dois IDs com o mesmo nome são a mesma pessoa. A conferência pode rodar fora do laço principal: nada aqui muda depois de pronto.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from functools import cached_property
from typing import TYPE_CHECKING, NamedTuple

import numpy as np

from .matrix import Parts

if TYPE_CHECKING:
    from .gallery import Gallery, Identity

NORMAL, DARK = 'luminosidade normal', 'luminosidade baixa'


class Member(NamedTuple):
    """Um ID, como estava."""

    identity_id: str
    person: str  # nome exibido
    named: bool  # visitante sem nome não conta para suspender
    stamp: int  # ver tracked.py
    normal: tuple[np.ndarray, ...]
    night: tuple[np.ndarray, ...]


@dataclass(frozen=True, slots=True)
class Row:
    """Uma amostra da galeria, no momento da conferência."""

    identity_id: str
    person: str
    drawer: str
    position: int
    sample: np.ndarray
    named: bool


class Crowd:
    def __init__(self, gallery: Gallery, before: Crowd | None = None) -> None:
        """`before`: a anterior, para só refazer quem mudou."""
        known = before.members if before is not None else {}
        self.stamp = gallery.index.stamp
        self.members: dict[str, Member] = {}
        groups: dict[str, list[Member]] = {}
        for i in gallery.index.compared:
            member = known.get(i.id)
            if member is None or member.stamp != i.stamp:
                member = Member(i.id, gallery.display_name(i), gallery.has_name(i), i.stamp, tuple(i.prototypes), tuple(i.night_prototypes))
            self.members[i.id] = member
            groups.setdefault(member.person, []).append(member)
        self.groups = {name: tuple(members) for name, members in groups.items()}
        self.names = list(self.groups)
        self.at = {name: n for n, name in enumerate(self.names)}
        self.sizes = np.array([sum(len(m.normal) + len(m.night) for m in members) for members in self.groups.values()], int)
        self.starts = np.cumsum(self.sizes) - self.sizes
        self.total = int(self.sizes.sum())

    @cached_property
    def samples(self) -> Parts:
        return Parts([e for members in self.groups.values() for m in members for e in (*m.normal, *m.night)])

    def changed_since(self, before: Crowd | None) -> list[str]:
        """Os nomes cujas amostras não são as mesmas de antes."""
        old = before.groups if before is not None else {}
        return [name for name, members in self.groups.items()
                if len(was := old.get(name, ())) != len(members) or any(a is not b for a, b in zip(members, was, strict=True))]

    def release(self) -> None:
        """Solta o que só as contas usam."""
        self.__dict__.pop('samples', None)

    @staticmethod
    def rows_in(identity: Identity, name: str) -> list[Row]:
        """As amostras de uma pessoa agora."""
        return [Row(identity.id, name, drawer, position, sample, True) for drawer, samples in ((NORMAL, identity.prototypes), (DARK, identity.night_prototypes))
                for position, sample in enumerate(samples, 1)]

    def rows(self, name: str) -> list[Row]:
        """As amostras da pessoa, na ordem de `samples`."""
        return [Row(m.identity_id, name, drawer, position, sample, m.named)
                for m in self.groups.get(name, ()) for drawer, samples in ((NORMAL, m.normal), (DARK, m.night))
                for position, sample in enumerate(samples, 1)]

    def rows_of(self, identity_id: str) -> Iterator[Row]:
        member = self.members.get(identity_id)
        return (r for r in self.rows(member.person) if r.identity_id == identity_id) if member is not None else iter(())

    def span(self, n: int) -> slice:
        """Onde ficam, em `samples`, as amostras da pessoa `n`."""
        return slice(int(self.starts[n]), int(self.starts[n] + self.sizes[n]))

    def vectors(self, name: str) -> np.ndarray:
        return np.stack([r.sample for r in self.rows(name)])

    def owner(self, positions: np.ndarray) -> np.ndarray:
        """De quem é cada posição de `samples`."""
        return np.searchsorted(self.starts, positions, side='right') - 1

    def at_least(self, sims: np.ndarray, limits) -> np.ndarray:
        """Quantas amostras de cada pessoa chegam ao limite. `sims`: uma linha, ou várias, cada uma com o seu limite."""
        return np.add.reduceat(sims >= limits, self.starts, axis=-1, dtype=np.int32)
