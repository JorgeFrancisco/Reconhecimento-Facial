"""As amostras de todas as pessoas em matrizes, para comparar um rosto com todas de uma vez.

As que vieram do banco são comparadas nos próprios blocos em que foram lidas (ver sample_file.decode), sem outra cópia dos números. Só
as que chegaram depois são copiadas para uma matriz.

Quem mudou fica num anexo pequeno, e a matriz grande só é refeita quando o anexo cresce: com dezenas de milhares de pessoas,
refazer tudo a cada amostra aprendida copiaria centenas de MB. Quem mudou é percebido pelo número da pessoa (ver tracked.py).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from .gallery import Identity

EXTRA_MIN, EXTRA_SHARE = 64, 20  # o anexo cabe até 64 amostras, ou 1/20 da matriz


class Parts:
    """Amostras em sequência, comparadas sem copiar as que vieram do banco."""

    def __init__(self, samples: Sequence[np.ndarray]) -> None:
        self.size = len(samples)
        blocks: dict[int, tuple[np.ndarray, list[int], list[int]]] = {}
        loose = []
        for n, sample in enumerate(samples):
            if (place := getattr(sample, 'place', None)) is None:
                loose.append(n)
                continue
            block, row = place
            _, rows, at = blocks.setdefault(id(block), (block, [], []))
            rows.append(row)
            at.append(n)
        # (matriz, linhas em uso, de que amostra é cada uma)
        self.parts = [(block, np.array(rows, np.int32), np.array(at, np.int32)) for block, rows, at in blocks.values()]
        if loose:
            self.parts.append((np.stack([samples[n] for n in loose]), np.arange(len(loose), dtype=np.int32), np.array(loose, np.int32)))

    def sims(self, embs: np.ndarray) -> np.ndarray:
        """A semelhança com cada amostra, na ordem. `embs`: um rosto, ou um por linha."""
        embs = np.asarray(embs, np.float32)  # com um rosto em float64, a conta converteria as amostras de todos, e levaria 30 vezes mais
        sims = np.empty((*embs.shape[:-1], self.size), np.float32)
        for matrix, rows, at in self.parts:
            sims[..., at] = (embs @ matrix.T)[..., rows]
        return sims


class _Block:
    """Amostras seguidas de várias pessoas."""

    def __init__(self, people: list[Identity]) -> None:
        self.samples = Parts([e for i in people for e in (*i.prototypes, *i.night_prototypes)])
        self.size = self.samples.size
        self.starts = np.cumsum([0, *(len(i.prototypes) + len(i.night_prototypes) for i in people[:-1])])

    def each(self, emb: np.ndarray, join: Callable[[np.ndarray, np.ndarray], np.ndarray]) -> np.ndarray:
        if not self.size:
            return np.empty(0, np.float32)
        return join(self.samples.sims(emb), self.starts)


class SampleMatrix:
    def __init__(self) -> None:
        self._people: list[Identity] | None = None
        self._base, self._extra = _Block([]), _Block([])
        self._rows: dict[int, tuple[int, Identity, int]] = {}  # id(pessoa) -> (posição na matriz, ela, o número que tinha)
        self._kept = self._from = self._new = np.empty(0, int)

    def best(self, people: list[Identity], emb: np.ndarray) -> np.ndarray:
        """A maior semelhança com cada pessoa, na ordem de `people` (todas com alguma amostra).

        A mesma lista quer dizer que nada mudou: quem chama passa outra a cada mudança (ver Gallery.index).
        """
        return self._each(people, emb, np.maximum.reduceat)

    def alike(self, people: list[Identity], emb: np.ndarray, limit: float) -> np.ndarray:
        """Quantas amostras de cada pessoa têm pelo menos esta semelhança."""
        return self._each(people, emb, lambda sims, starts: np.add.reduceat((sims >= limit).astype(np.float32), starts))

    def _each(self, people: list[Identity], emb: np.ndarray, join: Callable[[np.ndarray, np.ndarray], np.ndarray]) -> np.ndarray:
        if people is not self._people:
            self._arrange(people)
        found = np.empty(len(people), np.float32)
        found[self._kept] = self._base.each(emb, join)[self._from]
        found[self._new] = self._extra.each(emb, join)
        return found

    def _arrange(self, people: list[Identity]) -> None:
        rows = [self._rows.get(id(i)) for i in people]
        fresh = [n for n, (i, row) in enumerate(zip(people, rows, strict=True)) if row is None or i.stamp != row[2]]
        if sum(len(people[n].prototypes) + len(people[n].night_prototypes) for n in fresh) > max(EXTRA_MIN, self._base.size // EXTRA_SHARE):
            self._base = _Block([])  # solta a antiga antes de montar a nova: as duas juntas dobrariam a memória
            self._base = _Block(people)
            self._rows = {id(i): (n, i, i.stamp) for n, i in enumerate(people)}
            rows, fresh = [self._rows[id(i)] for i in people], []
        new = set(fresh)
        self._extra = _Block([people[n] for n in fresh])
        self._new = np.array(fresh, int)
        self._kept = np.array([n for n in range(len(people)) if n not in new], int)
        self._from = np.array([row[0] for n, row in enumerate(rows) if row is not None and n not in new], int)
        self._people = people
