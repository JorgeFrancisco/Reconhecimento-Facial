"""A conferência refeita inteira a cada vez, comparando todos com todos: a conta direta, para conferir a de facerec.gallery.suspects."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass

import numpy as np

from facerec.gallery import Gallery
from facerec.gallery.suspects import (
    ALIKE, CLOSER, COHERENT, FOREIGN, MAX_SHARE, MIN_EVIDENCE, MIN_OWN, MISFIT, MISFIT_BEST, MISFIT_MAX_ALLIES, MISFIT_MEDIAN,
    MISFIT_MIN_OTHERS, NEIGHBOURS, OTHER_PERSON, SAME_PERSON, STRONG_BASE, SUPPORT, Pair, Strong, Suspicion, fingerprint, strong_evidence,
)

NORMAL, DARK = 'luminosidade normal', 'luminosidade baixa'


def _top(values: np.ndarray, n: int = 3) -> float:
    return float(np.sort(values)[-n:].mean())


def _n(value: float) -> str:
    return f'{value:.2f}'.replace('.', ',')


def _medians(block: np.ndarray, owner: np.ndarray, people: int, mine: np.ndarray, me: int) -> np.ndarray:
    """Mediana da semelhança de cada amostra da pessoa `me` com o conjunto de cada pessoa (sem ela mesma)."""
    table = np.empty((len(block), people))
    order = np.argsort(owner, kind='stable')  # as amostras de cada pessoa, juntas
    sizes = np.bincount(owner, minlength=people)
    starts = np.cumsum(sizes) - sizes
    for size in np.unique(sizes):  # todas as pessoas com essa quantidade de uma vez: uma por uma, seriam milhares de contas
        who = np.flatnonzero(sizes == size)
        columns = order[starts[who][:, None] + np.arange(size)]
        table[:, who] = np.median(block[:, columns], axis=2)
    if len(mine) > 1:
        own = block[:, mine].copy()
        others = own[~np.eye(len(mine), dtype=bool)].reshape(len(mine), -1)
        table[:, me] = np.median(others, axis=1)
    else:
        table[:, me] = np.nan
    return table


def judge(block: np.ndarray, columns: np.ndarray, owner: np.ndarray, medians: np.ndarray,
          k: int) -> tuple[str, int | None, list[str], dict[str, float]] | None:
    """Julga a amostra `k` de uma pessoa: (tipo, outra pessoa, evidências, medidas), ou None se nada indica erro.

    `block`: semelhança das amostras dela com todas; `columns`: quais são as dela; `owner`: de quem é cada
    uma; `medians`: ver `_medians`.
    """
    i = int(columns[k])
    row, me = block[k], int(owner[i])
    mine = columns[columns != i]
    if len(mine) < MIN_OWN:
        return None  # cadastro pequeno demais: não há com que comparar
    own_median = float(medians[k, me])
    measures = {'mediana_propria': round(own_median, 3)}
    if medians.shape[1] > 1:
        others = np.where(np.arange(medians.shape[1]) == me, -np.inf, medians[k])
        other = int(np.argmax(others))
        median = float(others[other])
        theirs = row[owner == other]
        if median - own_median >= CLOSER and _top(theirs) >= ALIKE:
            evidence = [f'mais perto do conjunto da outra pessoa (mediana {_n(median)}) que do próprio '
                        f'({_n(own_median)})']
            alike = int((theirs >= ALIKE).sum())
            if alike >= SUPPORT:
                evidence.append(f'parecida com {alike} de {len(theirs)} amostras da outra pessoa')
            order = np.argsort(-np.where(np.arange(len(row)) == i, -np.inf, row))[:min(NEIGHBOURS, len(row) - 1)]
            votes = int((owner[order] == other).sum())
            if votes > len(order) / 2:
                evidence.append(f'{votes} das {len(order)} mais parecidas da galeria são da outra pessoa')
            if own_median < FOREIGN:
                evidence.append(f'destoa das outras {len(mine)} do próprio cadastro (mediana {_n(own_median)})')
            measures |= {'mediana_outra': round(median, 3), 'melhores_outra': round(_top(theirs), 3),
                         'parecidas_outra': alike, 'votos_outra': votes}
            if len(evidence) >= MIN_EVIDENCE:
                return OTHER_PERSON, other, evidence, measures
    # as poucas muito parecidas com ela podem ter entrado juntas (a mesma pessoa errada): não a defendem
    allies = mine[row[mine] >= ALIKE]
    rest = mine[row[mine] < ALIKE]
    if len(rest) < MISFIT_MIN_OTHERS or len(allies) > len(mine) * MISFIT_MAX_ALLIES:
        return None
    rest_median, rest_best = float(np.median(row[rest])), _top(row[rest])
    if rest_median >= MISFIT_MEDIAN or rest_best >= MISFIT_BEST:
        return None
    coherence = float(np.median(block[np.ix_(np.searchsorted(columns, rest), rest)][np.triu_indices(len(rest), 1)]))
    if coherence < COHERENT:
        return None
    measures |= {'mediana_restante': round(rest_median, 3), 'melhores_restante': round(rest_best, 3),
                 'companheiras': len(allies), 'mediana_das_outras_entre_si': round(coherence, 3)}
    evidence = [f'quase não se parece com {len(rest)} das outras {len(mine)} do cadastro '
                f'(mediana {_n(rest_median)}; as 3 melhores, {_n(rest_best)})',
                f'essas {len(rest)} se parecem entre si (mediana {_n(coherence)})']
    if len(allies):
        evidence.append(f'só combina com {len(allies)}, que podem ter entrado junto com ela')
    return MISFIT, None, evidence, measures


@dataclass(frozen=True)
class Row:
    """Uma amostra da galeria, no momento da conferência."""

    identity_id: str
    person: str
    drawer: str
    position: int
    sample: np.ndarray
    named: bool = True  # visitante sem nome não conta para suspender


def snapshot(gallery: Gallery) -> list[Row]:
    """As amostras da galeria agora. Só guarda referências: nada é copiado nem alterado."""
    return [Row(identity.id, gallery.display_name(identity), drawer, position, sample, gallery.has_name(identity))
            for identity in gallery.identities
            for drawer, samples in ((NORMAL, identity.prototypes), (DARK, identity.night_prototypes))
            for position, sample in enumerate(samples, 1)]


def inspect(rows: list[Row]) -> Iterator[list[Suspicion]]:
    """Confere uma pessoa por vez (quem chama pode espalhar o trabalho): as suspeitas dela."""
    if not rows:
        return
    people = list(dict.fromkeys(row.person for row in rows))  # dois IDs com o mesmo nome são a mesma pessoa
    index = {name: n for n, name in enumerate(people)}
    owner = np.array([index[row.person] for row in rows])
    vectors = np.stack([row.sample for row in rows])  # np.stack copia: as amostras originais não são tocadas
    for me in range(len(people)):
        columns = np.flatnonzero(owner == me)
        found = []
        if len(columns) > MIN_OWN:
            block = vectors[columns] @ vectors.T
            medians = _medians(block, owner, len(people), columns, me)
            for k, i in enumerate(columns):
                verdict = judge(block, columns, owner, medians, k)
                if verdict is None:
                    continue
                kind, other, evidence, measures = verdict
                row = rows[int(i)]
                resembles = people[other] if other is not None else None
                resembles_id = next((r.identity_id for r in rows if r.person == resembles), None) if resembles else None
                found.append(Suspicion(row.identity_id, row.person, fingerprint(row.sample), row.drawer, row.position,
                                       kind, resembles_id, resembles, tuple(evidence), measures))
        yield found


def _trusted(rows: list[Row], found: list[Suspicion]) -> dict[str, np.ndarray]:
    """As amostras sem suspeita de cada pessoa com nome."""
    doubtful = {(s.identity_id, s.drawer, s.position) for s in found}
    trusted: dict[str, list[np.ndarray]] = {}
    for row in rows:
        if row.named and (row.identity_id, row.drawer, row.position) not in doubtful:
            trusted.setdefault(row.person, []).append(row.sample)
    return {name: np.stack(samples) for name, samples in trusted.items()}


def alike_pairs(rows: list[Row], found: list[Suspicion]) -> Iterator[list[Pair]]:
    """Os pares em que a trava da mesma pessoa vale, uma pessoa por vez."""
    ids = {row.person: row.identity_id for row in reversed(rows)}
    clean = [(name, samples) for name, samples in _trusted(rows, found).items() if len(samples) >= STRONG_BASE]
    for n, (name, samples) in enumerate(clean):
        crossed = [(other, float(np.median(samples @ theirs.T))) for other, theirs in clean[n + 1:]]
        yield [Pair((ids[name], ids[other]), value) for other, value in crossed if value >= SAME_PERSON]


def plan_suspensions(rows: list[Row], found: list[Suspicion], suspended: dict[str, int],
                     different: Callable[[str], frozenset[str]] = lambda name: frozenset()) -> dict[tuple, Strong]:
    """Quais das suspeitas "parece outra pessoa" podem ser suspensas (`Suspicion.key` -> julgamento).

    `suspended`: quantas amostras cada pessoa já tem suspensas. O cadastro nunca perde mais que MAX_SHARE:
    passando disso, nenhuma é suspensa, porque o lado errado pode ser o outro. `different`: nome -> pessoas que o
    usuário confirmou serem outras.
    """
    clean = _trusted(rows, found)
    samples = {(r.identity_id, r.drawer, r.position): r for r in rows}
    plan: dict[tuple, Strong] = {}
    for person in {s.person for s in found}:
        mine = [s for s in found if s.person == person]
        out = suspended.get(person, 0)
        total = sum(r.person == person for r in rows) + out
        others = {name: v for name, v in clean.items() if name != person}
        for s in mine:
            if s.kind != OTHER_PERSON:
                continue
            row = samples[s.identity_id, s.drawer, s.position]
            if not row.named:
                plan[s.key] = Strong('visitante sem nome')
            elif len(mine) + out > total * MAX_SHARE:
                plan[s.key] = Strong(f'excesso de suspeitas ({len(mine) + out} de {total}): o lado errado pode ser o outro')
            else:
                plan[s.key] = strong_evidence(row.sample, clean.get(person, np.empty((0, len(row.sample)))), others,
                                              different(person))
    return plan
