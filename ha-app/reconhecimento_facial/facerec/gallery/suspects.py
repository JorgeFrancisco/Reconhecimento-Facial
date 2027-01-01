"""Procura, na galeria, amostras que podem ser de outra pessoa. Só julga: quem suspende é a Gallery.

Uma amostra errada num cadastro basta para o App dar o nome errado (vale a amostra mais parecida), e daí
em diante ele aprende com ela. Uma semelhança isolada não prova nada: fotos ruins e crianças se parecem.
Por isso a suspeita junta evidências diferentes, e cada uma leva os números que a justificam:

- "parece outra pessoa": a amostra tem de estar mais perto do conjunto da outra pessoa que do próprio
  (EVIDÊNCIA OBRIGATÓRIA), e mais duas das outras três têm de concordar;
- "não combina com o cadastro": não se parece com quase nenhuma das outras, e as outras se parecem entre si
  (alguém que não está cadastrado). É um sinal mais fraco: ângulo ou luz muito diferente também dá isso.

As comparações usam a mediana, e não a melhor amostra: assim, várias erradas da mesma pessoa não se defendem
umas às outras enquanto forem minoria no cadastro.

Suspender exige bem mais que avisar (`strong_evidence`): todas as condições ao mesmo tempo, medidas só contra
amostras sem suspeita, e com travas para cadastro pequeno, suspeitas demais e a mesma pessoa com dois nomes. Só esta
última o usuário pode tirar, par a par, ao confirmar que são pessoas diferentes (irmãos, por exemplo).
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from .gallery import Gallery

OTHER_PERSON = 'parece outra pessoa'
MISFIT = 'não combina com o cadastro'
ENTRY = 'entrou sem combinar com o cadastro'
NORMAL, DARK = 'luminosidade normal', 'luminosidade baixa'

CLOSER = 0.10  # mediana com a outra pessoa - mediana com o próprio cadastro
ALIKE = 0.40  # semelhança a partir da qual duas amostras contam como parecidas
SUPPORT = 3  # amostras da outra pessoa parecidas com esta (uma só pode ser coincidência)
NEIGHBOURS = 5  # amostras mais parecidas da galeria toda que "votam" em de quem ela é
FOREIGN = 0.25  # mediana com o próprio cadastro abaixo disso: destoa dele
MIN_OWN = 3  # outras amostras no cadastro para poder julgar uma
MIN_EVIDENCE = 3  # evidências (de 4) para dizer que parece outra pessoa
MISFIT_MEDIAN = 0.12  # sinal fraco: mediana com o próprio cadastro
MISFIT_BEST = 0.25  # ... e média das 3 mais parecidas dele
COHERENT = 0.35  # ... num cadastro em que as outras se parecem entre si
MISFIT_MAX_ALLIES = 0.4  # ... mesmo tendo companheiras, se forem poucas (fração do cadastro)
MISFIT_MIN_OTHERS = 5  # ... e com amostras bastantes para isso querer dizer algo
ENTRY_MIN_OWN = 3  # amostras que o cadastro já precisa ter para conferir as que entram
ENTRY_MEAN = 0.35  # semelhança da média das novas com a mais parecida do cadastro
ENTRY_MEDIAN = 0.20  # mediana de todas as novas com todas as que já havia

# suspensão automática: TODAS as condições (calibradas em 27/12/2026 e congeladas antes do teste final)
STRONG_BASE = 5  # amostras sem suspeita que os DOIS cadastros precisam ter
STRONG_CLOSER = 0.15  # mediana com a outra pessoa - mediana com o próprio cadastro
STRONG_TOP = 0.10  # o mesmo com as 3 mais parecidas: uma foto difícil ainda se parece com alguma da pessoa
STRONG_OWN = 0.30  # mediana com o próprio cadastro abaixo disso
STRONG_VOTES = 4  # das 5 mais parecidas, quantas são da outra pessoa
# mediana entre os dois cadastros a partir da qual podem ser a mesma pessoa com dois nomes. Com 0,25, fotos de
# criança num e de adulto no outro passavam; com 0,20, nenhuma em 319 mil
SAME_PERSON = 0.20
MAX_SHARE = 1 / 3  # parte do cadastro que pode ficar suspensa, somando as que já estão


@dataclass(frozen=True)
class Suspicion:
    """Uma amostra suspeita e por quê. `sample` é a impressão digital dela (não muda ao gravar e abrir)."""

    identity_id: str
    person: str
    sample: str
    drawer: str  # NORMAL ou DARK
    position: int  # posição na gaveta, a partir de 1
    kind: str
    resembles_id: str | None
    resembles: str | None
    evidence: tuple[str, ...]
    measures: dict[str, float]

    @property
    def key(self) -> tuple:
        return self.identity_id, self.sample, self.kind, self.resembles_id

    def text(self) -> str:
        who = f' ({self.resembles})' if self.resembles else ''
        return (f'{self.person} ({self.identity_id}), amostra {self.sample}, a {self.position}ª de {self.drawer}: '
                f'{self.kind}{who}. ' + '; '.join(self.evidence))


def fingerprint(sample) -> str:
    """Identifica uma amostra pelo conteúdo, com o arredondamento do arquivo da galeria (5 casas)."""
    rounded = np.asarray(sample, np.float32).round(5).astype(np.float64)
    return hashlib.sha256(np.rint(rounded * 1e5).astype('<i4').tobytes()).hexdigest()[:10]


def fingerprints(block: np.ndarray) -> list[str]:
    """O mesmo de `fingerprint`, para muitas amostras de uma vez (uma por linha)."""
    with np.errstate(all='ignore'):  # números estragados dão um código qualquer, que não confere
        rounded = np.asarray(block, np.float32).round(5).astype(np.float64)
        rows = np.rint(rounded * 1e5).astype('<i4')
    return [hashlib.sha256(row.tobytes()).hexdigest()[:10] for row in rows]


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


def find_suspects(gallery: Gallery) -> list[Suspicion]:
    """Todas as amostras suspeitas da galeria."""
    return [s for found in inspect(snapshot(gallery)) for s in found]


def entry_evidence(new: list[np.ndarray], own: list[np.ndarray],
                   others: dict[str, list[np.ndarray]]) -> tuple[str | None, list[str], dict[str, float]] | None:
    """As amostras que vão entrar num cadastro (`own`) parecem de outra pessoa? (quem, evidências, medidas).

    Depois de guardadas, muitas amostras erradas de uma vez se defendem umas às outras. Por isso o
    conjunto é comparado com o que havia ANTES. Precisa de 3 evidências; None se elas não existem.
    """
    if not new or len(own) < ENTRY_MIN_OWN:
        return None
    batch, base = np.stack(new), np.stack(own)
    sims = batch @ base.T
    mean = batch.mean(axis=0)
    mean = mean / max(float(np.linalg.norm(mean)), 1e-6)
    best, median = float((base @ mean).max()), float(np.median(sims))
    alike = int((sims.max(axis=1) >= ALIKE).sum())
    measures = {'media_com_o_cadastro': round(best, 3), 'mediana': round(median, 3), 'parecidas': alike}
    evidence = []
    if best < ENTRY_MEAN:
        evidence.append(f'a média das {len(new)} novas só chega a {_n(best)} com o cadastro')
    if median < ENTRY_MEDIAN:
        evidence.append(f'a mediana delas com as {len(own)} que já havia é {_n(median)}')
    if alike <= len(new) / 3:
        evidence.append(f'só {alike} de {len(new)} se parecem com alguma do cadastro')
    who, closest = max(((name, float((np.stack(v) @ mean).max())) for name, v in others.items() if v),
                       key=lambda x: x[1], default=(None, 0.0))
    if who is not None and closest >= ALIKE and closest - best >= CLOSER:
        evidence.append(f'a média delas parece mais {who} ({_n(closest)}) que esta pessoa ({_n(best)})')
        measures['media_com_a_outra'] = round(closest, 3)
    else:
        who = None
    return (who, evidence, measures) if len(evidence) >= MIN_EVIDENCE else None


@dataclass(frozen=True)
class Strong:
    """Resultado do julgamento rigoroso: `refusal` vazio quer dizer que pode suspender."""

    refusal: str
    resembles: str = ''
    evidence: tuple[str, ...] = ()
    measures: dict[str, float] = field(default_factory=dict)


def strong_evidence(sample: np.ndarray, own: np.ndarray, others: dict[str, np.ndarray],
                    different: frozenset[str] = frozenset()) -> Strong:
    """A amostra é, com evidências fortes, de outra pessoa cadastrada?

    `own`: as amostras do cadastro dela sem suspeita (e sem ela); `others`: as das outras pessoas com nome;
    `different`: as que o usuário confirmou serem pessoas diferentes desta.
    """
    if len(own) < STRONG_BASE:
        return Strong(f'cadastro com poucas amostras confiáveis ({len(own)}, mínimo {STRONG_BASE})')
    sims = {name: samples @ sample for name, samples in others.items() if len(samples) >= STRONG_BASE}
    if not sims:
        return Strong(f'nenhuma outra pessoa com {STRONG_BASE} amostras confiáveis')
    who = max(sims, key=lambda name: float(np.median(sims[name])))
    mine, theirs = own @ sample, sims[who]
    own_median, other_median, own_top, other_top = float(np.median(mine)), float(np.median(theirs)), _top(mine), _top(theirs)
    alike = int((theirs >= ALIKE).sum())
    everyone = np.concatenate([mine, *sims.values()])
    owner = np.concatenate([np.zeros(len(mine), bool), *(np.full(len(v), name == who) for name, v in sims.items())])
    votes = int(owner[np.argsort(-everyone)[:NEIGHBOURS]].sum())
    if (other_median - own_median < STRONG_CLOSER or other_top - own_top < STRONG_TOP or own_median >= STRONG_OWN
            or alike < SUPPORT or votes < STRONG_VOTES):
        return Strong('evidências insuficientes para suspender')
    crossed = float(np.median(own @ others[who].T))
    if crossed >= SAME_PERSON and who not in different:
        return Strong(f'os cadastros são muito parecidos ({_n(crossed)}): podem ser a mesma pessoa com dois nomes. '
                      'Se não são, confirme em Pessoas diferentes')
    confirmed = (f'você confirmou que {who} é outra pessoa',) if crossed >= SAME_PERSON else ()
    return Strong('', who, (
        f'mediana de {_n(other_median)} com {who} e {_n(own_median)} com o próprio cadastro',
        f'as 3 mais parecidas: {_n(other_top)} com {who} e {_n(own_top)} com o próprio cadastro',
        f'parecida com {alike} de {len(theirs)} amostras de {who}',
        f'{votes} das {NEIGHBOURS} mais parecidas da galeria são de {who}', *confirmed,
    ), {'mediana_propria': round(own_median, 3), 'mediana_outra': round(other_median, 3),
        'melhores_proprias': round(own_top, 3), 'melhores_outra': round(other_top, 3), 'parecidas_outra': alike,
        'votos_outra': votes, 'entre_os_cadastros': round(crossed, 3)})


def _trusted(rows: list[Row], found: list[Suspicion]) -> dict[str, np.ndarray]:
    """As amostras sem suspeita de cada pessoa com nome."""
    doubtful = {(s.identity_id, s.drawer, s.position) for s in found}
    trusted: dict[str, list[np.ndarray]] = {}
    for row in rows:
        if row.named and (row.identity_id, row.drawer, row.position) not in doubtful:
            trusted.setdefault(row.person, []).append(row.sample)
    return {name: np.stack(samples) for name, samples in trusted.items()}


@dataclass(frozen=True)
class Pair:
    """Dois cadastros tão parecidos que podem ser a mesma pessoa com dois nomes."""

    ids: tuple[str, str]
    similarity: float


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


def screen_entry(new: list[np.ndarray], own: list[np.ndarray], others: dict[str, list[np.ndarray]],
                 different: frozenset[str] = frozenset()) -> list[Strong]:
    """Julga cada amostra que vai entrar num cadastro, contra o que ele tinha ANTES: assim, muitas erradas de
    uma vez não se defendem, nem tiram o lugar das boas. Se a maioria é da mesma outra pessoa, são todas:
    chegam juntas, da mesma captura.
    """
    if not new:
        return []
    base = np.stack(own) if own else np.empty((0, len(new[0])))
    stacked = {name: np.stack(v) for name, v in others.items() if v}
    result = [strong_evidence(e, base, stacked, different) for e in new]
    strong = [r for r in result if not r.refusal]
    for who in {r.resembles for r in strong}:
        same = [r for r in strong if r.resembles == who]
        if len(same) > len(new) / 2:
            reason = f'chegou junto com outras {len(same)}, de {len(new)}, que são de {who} com evidências fortes'
            return [r if not r.refusal and r.resembles == who else Strong('', who, (reason,), {}) for r in result]
    return result
