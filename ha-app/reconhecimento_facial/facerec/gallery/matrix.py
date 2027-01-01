"""As amostras de todas as pessoas numa matriz só, para comparar um rosto com todas de uma vez.

Quem mudou fica num anexo pequeno, e a matriz grande só é refeita quando o anexo cresce: com dezenas de milhares de pessoas,
refazer tudo a cada amostra aprendida copiaria centenas de MB. As mudanças são percebidas pelas listas de amostras de cada
pessoa (outra lista, ou outro tamanho); trocar um item dentro da mesma lista não seria visto, e nada no App faz isso.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from .gallery import Identity

EXTRA_MIN, EXTRA_SHARE = 64, 20  # o anexo cabe até 64 amostras, ou 1/20 da matriz


class _Block:
    """Amostras seguidas de várias pessoas."""

    def __init__(self, people: list[Identity]) -> None:
        samples = [e for i in people for e in (*i.prototypes, *i.night_prototypes)]
        self.size = len(samples)
        self.matrix = np.stack(samples) if samples else None
        self.starts = np.cumsum([0, *(len(i.prototypes) + len(i.night_prototypes) for i in people[:-1])])

    def each(self, emb: np.ndarray, join: Callable[[np.ndarray, np.ndarray], np.ndarray]) -> np.ndarray:
        return join(self.matrix @ emb, self.starts) if self.matrix is not None else np.empty(0, np.float32)


def _seen(identity: Identity) -> tuple:
    """As listas ficam junto: o id() delas não é reaproveitado."""
    return identity.prototypes, identity.night_prototypes, len(identity.prototypes), len(identity.night_prototypes)


def _same(identity: Identity, seen: tuple) -> bool:
    normal, night, n, m = seen
    return identity.prototypes is normal and identity.night_prototypes is night and len(normal) == n and len(night) == m


class SampleMatrix:
    def __init__(self) -> None:
        self._people: list[Identity] = []
        self._state: list[tuple] = []
        self._base, self._extra = _Block([]), _Block([])
        self._rows: dict[int, tuple[int, Identity, tuple]] = {}  # id(pessoa) -> (posição na matriz, ela, como estava)
        self._kept = self._from = self._new = np.empty(0, int)

    def best(self, people: list[Identity], emb: np.ndarray) -> np.ndarray:
        """A maior semelhança com cada pessoa, na ordem de `people` (todas com alguma amostra)."""
        return self._each(people, emb, np.maximum.reduceat)

    def alike(self, people: list[Identity], emb: np.ndarray, limit: float) -> np.ndarray:
        """Quantas amostras de cada pessoa têm pelo menos esta semelhança."""
        return self._each(people, emb, lambda sims, starts: np.add.reduceat((sims >= limit).astype(np.float32), starts))

    def _each(self, people: list[Identity], emb: np.ndarray, join: Callable[[np.ndarray, np.ndarray], np.ndarray]) -> np.ndarray:
        if len(people) != len(self._people) or not all(a is b and _same(a, s) for a, b, s in zip(people, self._people, self._state, strict=True)):
            self._arrange(people)
        found = np.empty(len(people), np.float32)
        found[self._kept] = self._base.each(emb, join)[self._from]
        found[self._new] = self._extra.each(emb, join)
        return found

    def _arrange(self, people: list[Identity]) -> None:
        rows = [self._rows.get(id(i)) for i in people]
        fresh = [n for n, (i, row) in enumerate(zip(people, rows, strict=True)) if row is None or not _same(i, row[2])]
        if sum(len(people[n].prototypes) + len(people[n].night_prototypes) for n in fresh) > max(EXTRA_MIN, self._base.size // EXTRA_SHARE):
            self._base = _Block([])  # solta a antiga antes de montar a nova: as duas juntas dobrariam a memória
            self._base = _Block(people)
            self._rows = {id(i): (n, i, _seen(i)) for n, i in enumerate(people)}
            rows, fresh = [self._rows[id(i)] for i in people], []
        new = set(fresh)
        self._extra = _Block([people[n] for n in fresh])
        self._new = np.array(fresh, int)
        self._kept = np.array([n for n in range(len(people)) if n not in new], int)
        self._from = np.array([row[0] for n, row in enumerate(rows) if row is not None and n not in new], int)
        self._people, self._state = list(people), [_seen(i) for i in people]
