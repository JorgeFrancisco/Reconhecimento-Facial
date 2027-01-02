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

from ..i18n import number, t
from .crowd import Crowd

if TYPE_CHECKING:
    from .gallery import Gallery

OTHER_PERSON = t('parece outra pessoa')
MISFIT = t('não combina com o cadastro')
ENTRY = t('entrou sem combinar com o cadastro')

ROUNDING = 1e-5  # folga nas contas que só separam quem precisa da conta exata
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
    if (code := getattr(sample, 'code', None)) is not None:
        return code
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
    return number(value)


def _own_medians(own: np.ndarray) -> np.ndarray:
    """Mediana da semelhança de cada amostra da pessoa com as outras dela."""
    size = len(own)
    return np.median(own[~np.eye(size, dtype=bool)].reshape(size, -1), axis=1)


def judge(row: np.ndarray, k: int, own: np.ndarray, own_median: float, me: int, others: np.ndarray,
          crowd: Crowd) -> tuple[tuple[str, int | None, list[str], dict[str, float]] | None, bool]:
    """Julga a amostra `k` da pessoa `me`: (tipo, outra pessoa, evidências, medidas), ou None se nada indica erro; e se alguma outra
    pessoa chega perto de ser a dona dela, o que pode mudar quando o cadastro de alguém mudar.

    `row`: semelhança dela com todas; `own`: as da pessoa entre si; `others`: quem pode ter a mediana bastante alta (ver `_possible`).
    """
    mine = np.flatnonzero(np.arange(len(own)) != k)
    measures = {'mediana_propria': round(own_median, 3)}
    medians = [float(np.median(row[crowd.span(n)])) for n in others]
    near = any(median - own_median >= CLOSER and _top(row[crowd.span(n)]) >= ALIKE for n, median in zip(others, medians, strict=True))
    if near:
        best = int(np.argmax(medians))
        other, median = int(others[best]), medians[best]
        theirs = row[crowd.span(other)]
        if median - own_median >= CLOSER and _top(theirs) >= ALIKE:
            evidence = [t('mais perto do conjunto da outra pessoa (mediana {n}) que do próprio ({n2})', n=_n(median), n2=_n(own_median))]
            alike = int((theirs >= ALIKE).sum())
            if alike >= SUPPORT:
                evidence.append(t('parecida com {alike} de {n} amostras da outra pessoa', alike=alike, n=len(theirs)))
            rest = row.copy()
            rest[crowd.starts[me] + k] = -np.inf  # ela mesma
            order = _highest(rest, min(NEIGHBOURS, len(row) - 1))
            votes = int((crowd.owner(order) == other).sum())
            if votes > len(order) / 2:
                evidence.append(t('{votes} das {n} mais parecidas da galeria são da outra pessoa', votes=votes, n=len(order)))
            if own_median < FOREIGN:
                evidence.append(t('destoa das outras {n} do próprio cadastro (mediana {n2})', n=len(mine), n2=_n(own_median)))
            measures |= {'mediana_outra': round(median, 3), 'melhores_outra': round(_top(theirs), 3),
                         'parecidas_outra': alike, 'votos_outra': votes}
            if len(evidence) >= MIN_EVIDENCE:
                return (OTHER_PERSON, other, evidence, measures), near
    return _misfit(own, k, mine, measures), near


def _misfit(own: np.ndarray, k: int, mine: np.ndarray, measures: dict) -> tuple[str, None, list[str], dict[str, float]] | None:
    # as poucas muito parecidas com ela podem ter entrado juntas (a mesma pessoa errada): não a defendem
    allies, rest = mine[own[k, mine] >= ALIKE], mine[own[k, mine] < ALIKE]
    if len(rest) < MISFIT_MIN_OTHERS or len(allies) > len(mine) * MISFIT_MAX_ALLIES:
        return None
    rest_median, rest_best = float(np.median(own[k, rest])), _top(own[k, rest])
    if rest_median >= MISFIT_MEDIAN or rest_best >= MISFIT_BEST:
        return None
    coherence = float(np.median(own[np.ix_(rest, rest)][np.triu_indices(len(rest), 1)]))
    if coherence < COHERENT:
        return None
    measures |= {'mediana_restante': round(rest_median, 3), 'melhores_restante': round(rest_best, 3),
                 'companheiras': len(allies), 'mediana_das_outras_entre_si': round(coherence, 3)}
    evidence = [t('quase não se parece com {n} das outras {n2} do cadastro (mediana {n3}; as 3 melhores, {n4})', n=len(rest), n2=len(mine), n3=_n(rest_median),
                  n4=_n(rest_best)),
                t('essas {n} se parecem entre si (mediana {n2})', n=len(rest), n2=_n(coherence))]
    if len(allies):
        evidence.append(t('só combina com {n}, que podem ter entrado junto com ela', n=len(allies)))
    return MISFIT, None, evidence, measures


def _highest(row: np.ndarray, n: int) -> np.ndarray:
    """Posições dos `n` maiores valores."""
    return np.argpartition(-row, n - 1)[:n] if n < len(row) else np.arange(len(row))


def _possible(counts: np.ndarray, sizes: np.ndarray) -> np.ndarray:
    """Quem pode ter a mediana no limite ou acima: metade dos valores tem de chegar a ele. Dispensa a mediana de quase todos."""
    return np.asarray(counts >= np.maximum(1, sizes // 2))


@dataclass
class Checked:
    """O que se sabe de uma pessoa. Continua valendo enquanto as amostras dela, e as de quem chega perto, forem as mesmas."""

    found: list[Suspicion]
    near: bool  # alguma amostra chega perto de ser de outra pessoa: revista a cada mudança de qualquer um
    alike: list[str]  # quem talvez seja parecido demais com ela (ver alike_pairs)


def check(crowd: Crowd, name: str) -> tuple[Checked, list[str]]:
    """Confere as amostras de uma pessoa. Devolve também as outras que têm alguma amostra parecida com as dela."""
    me = crowd.at[name]
    rows, sims = crowd.rows(name), crowd.samples.sims(crowd.vectors(name))
    size, own = len(rows), sims[:, crowd.span(me)]
    touched = np.asarray(crowd.at_least(sims, ALIKE).any(axis=0))
    together = crowd.at_least(sims, SAME_PERSON - ROUNDING).sum(axis=0)
    alike: np.ndarray = together * 8 >= size * crowd.sizes  # a mediana de alike_pairs deixa as suspeitas de fora: folga para até metade de cada um
    touched[me] = alike[me] = False
    result = Checked([], False, [crowd.names[n] for n in np.flatnonzero(alike)])
    if size > MIN_OWN:
        medians = _own_medians(own)
        possible = _possible(crowd.at_least(sims, (medians + CLOSER - ROUNDING)[:, None]), crowd.sizes)
        possible[:, me] = False
        for k, row in enumerate(rows):
            verdict, near = judge(sims[k], k, own, float(medians[k]), me, np.flatnonzero(possible[k]), crowd)
            result.near |= near
            if verdict is not None:
                kind, other, evidence, measures = verdict
                resembles = crowd.names[other] if other is not None else None
                result.found.append(Suspicion(row.identity_id, row.person, fingerprint(row.sample), row.drawer, row.position, kind,
                                              crowd.groups[resembles][0].identity_id if resembles else None, resembles, tuple(evidence), measures))
    return result, [crowd.names[n] for n in np.flatnonzero(touched)]


def inspect(crowd: Crowd, changed: list[str], again: set[str]) -> Iterator[dict[str, Checked]]:
    """Confere quem mudou e, depois, só as pessoas em quem isso pode fazer diferença. Uma por vez (quem chama pode espalhar o trabalho).

    O julgamento de uma amostra só muda se mudar o cadastro dela, se ela já chegava perto de ser de outra pessoa ou se alguma amostra nova
    se parecer com ela: sem isso, falta a evidência obrigatória. `again`: as que já chegavam perto; recebe as outras a rever.
    """
    done = set(changed)
    for name in changed:
        result, touched = check(crowd, name)
        again.update(touched)
        yield {name: result}
    for name in again - done:
        if name in crowd.at:
            yield {name: check(crowd, name)[0]}


def find_suspects(gallery: Gallery) -> list[Suspicion]:
    """Todas as amostras suspeitas da galeria."""
    crowd = Crowd(gallery)
    return [s for part in inspect(crowd, crowd.names, set()) for c in part.values() for s in c.found]


def entry_evidence(new: list[np.ndarray], own: list[np.ndarray],
                   closest_other: Callable[[np.ndarray], tuple[str | None, float]]) -> tuple[str | None, list[str], dict[str, float]] | None:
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
        evidence.append(t('a média das {n} novas só chega a {n2} com o cadastro', n=len(new), n2=_n(best)))
    if median < ENTRY_MEDIAN:
        evidence.append(t('a mediana delas com as {n} que já havia é {n2}', n=len(own), n2=_n(median)))
    if alike <= len(new) / 3:
        evidence.append(t('só {alike} de {n} se parecem com alguma do cadastro', alike=alike, n=len(new)))
    if len(evidence) < MIN_EVIDENCE - 1:
        return None
    who, closest = closest_other(mean)
    if who is not None and closest >= ALIKE and closest - best >= CLOSER:
        evidence.append(t('a média delas parece mais {who} ({n}) que esta pessoa ({n2})', who=who, n=_n(closest), n2=_n(best)))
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
        return Strong(t('cadastro com poucas amostras confiáveis ({n}, mínimo {strong_base})', n=len(own), strong_base=STRONG_BASE))
    sims = {name: samples @ sample for name, samples in others.items() if len(samples) >= STRONG_BASE}
    if not sims:
        return Strong(t('nenhuma outra pessoa com {strong_base} amostras confiáveis', strong_base=STRONG_BASE))
    who = max(sims, key=lambda name: float(np.median(sims[name])))
    mine, theirs = own @ sample, sims[who]
    own_median, other_median, own_top, other_top = float(np.median(mine)), float(np.median(theirs)), _top(mine), _top(theirs)
    alike = int((theirs >= ALIKE).sum())
    everyone = np.concatenate([mine, *sims.values()])
    owner = np.concatenate([np.zeros(len(mine), bool), *(np.full(len(v), name == who) for name, v in sims.items())])
    votes = int(owner[np.argsort(-everyone)[:NEIGHBOURS]].sum())
    if (other_median - own_median < STRONG_CLOSER or other_top - own_top < STRONG_TOP or own_median >= STRONG_OWN
            or alike < SUPPORT or votes < STRONG_VOTES):
        return Strong(t('evidências insuficientes para suspender'))
    crossed = float(np.median(own @ others[who].T))
    if crossed >= SAME_PERSON and who not in different:
        return Strong(t('os cadastros são muito parecidos ({n}): podem ser a mesma pessoa com dois nomes. Se não são, confirme em Pessoas diferentes',
                        n=_n(crossed)))
    confirmed = (t('você confirmou que {who} é outra pessoa', who=who),) if crossed >= SAME_PERSON else ()
    return Strong('', who, (
        t('mediana de {n} com {who} e {n2} com o próprio cadastro', n=_n(other_median), who=who, n2=_n(own_median)),
        t('as 3 mais parecidas: {n} com {who} e {n2} com o próprio cadastro', n=_n(other_top), who=who, n2=_n(own_top)),
        t('parecida com {alike} de {n} amostras de {who}', alike=alike, n=len(theirs), who=who),
        t('{votes} das {neighbours} mais parecidas da galeria são de {who}', votes=votes, neighbours=NEIGHBOURS, who=who), *confirmed,
    ), {'mediana_propria': round(own_median, 3), 'mediana_outra': round(other_median, 3),
        'melhores_proprias': round(own_top, 3), 'melhores_outra': round(other_top, 3), 'parecidas_outra': alike,
        'votos_outra': votes, 'entre_os_cadastros': round(crossed, 3)})


def _clean(crowd: Crowd, name: str, found: list[Suspicion]) -> np.ndarray:
    """Quais amostras da pessoa contam: as sem suspeita, de quem tem nome. Verdadeiro ou falso, na ordem de Crowd.rows."""
    doubtful = {(s.identity_id, s.drawer, s.position) for s in found}
    return np.array([r.named and (r.identity_id, r.drawer, r.position) not in doubtful for r in crowd.rows(name)], bool)


@dataclass(frozen=True)
class Pair:
    """Dois cadastros tão parecidos que podem ser a mesma pessoa com dois nomes."""

    ids: tuple[str, str]
    similarity: float


def alike_pairs(crowd: Crowd, known: dict[str, Checked], names: set[str]) -> Iterator[dict[tuple[str, str], Pair]]:
    """Os pares de `names` com qualquer pessoa em que a trava da mesma pessoa vale, uma pessoa por vez."""
    def trusted(name: str) -> np.ndarray:
        return crowd.vectors(name)[_clean(crowd, name, known[name].found)]

    mixed = [name for name, c in known.items() if len(c.found) * 2 > crowd.sizes[crowd.at[name]]]  # `Checked.alike` não vale para eles
    for name in names:
        samples, pairs = trusted(name), {}
        others = crowd.names if name in mixed else {*known[name].alike, *mixed}
        for other in others if len(samples) >= STRONG_BASE else ():
            theirs = trusted(other)
            if other == name or len(theirs) < STRONG_BASE:
                continue
            value = float(np.median(samples @ theirs.T))
            if value >= SAME_PERSON:
                first, second = sorted((name, other), key=crowd.at.__getitem__)
                pairs[first, second] = Pair((crowd.groups[first][0].identity_id, crowd.groups[second][0].identity_id), value)
        yield pairs


def _rivals(crowd: Crowd, sample: np.ndarray, name: str, own: np.ndarray, doubtful: dict[str, list[Suspicion]]) -> dict[str, np.ndarray]:
    """As outras pessoas que podem mudar o resultado de `strong_evidence`: as de mediana alta e as donas das amostras mais parecidas."""
    counts, sims = crowd.sizes.copy(), crowd.samples.sims(sample)
    for other, found in doubtful.items():
        if other in crowd.at:
            out = ~_clean(crowd, other, found)
            sims[crowd.span(n := crowd.at[other])][out] = -np.inf
            counts[n] -= out.sum()
    named = np.array([members[0].named for members in crowd.groups.values()], bool)
    eligible = named & (counts >= STRONG_BASE)
    if name in crowd.at:
        eligible[crowd.at[name]] = False
    limit = float(np.median(own @ sample)) + STRONG_CLOSER - ROUNDING if len(own) else 0.0
    wanted = np.flatnonzero(eligible & _possible(crowd.at_least(sims, limit), counts))
    sims[~np.repeat(eligible, crowd.sizes)] = -np.inf
    closest = crowd.owner(_highest(sims, min(NEIGHBOURS, len(sims))))
    return {(other := crowd.names[n]): crowd.vectors(other)[_clean(crowd, other, doubtful.get(other, []))]
            for n in np.unique([*wanted, *closest]).astype(int) if eligible[n]}


def plan_suspensions(crowd: Crowd, found: list[Suspicion], suspended: dict[str, int],
                     different: Callable[[str], frozenset[str]] = lambda name: frozenset()) -> dict[tuple, Strong]:
    """Quais das suspeitas "parece outra pessoa" podem ser suspensas (`Suspicion.key` -> julgamento).

    `suspended`: quantas amostras cada pessoa já tem suspensas. O cadastro nunca perde mais que MAX_SHARE:
    passando disso, nenhuma é suspensa, porque o lado errado pode ser o outro. `different`: nome -> pessoas que o
    usuário confirmou serem outras.
    """
    doubtful: dict[str, list[Suspicion]] = {}
    for s in found:
        doubtful.setdefault(s.person, []).append(s)
    plan: dict[tuple, Strong] = {}
    for person, mine in doubtful.items():
        rows, out = crowd.rows(person), suspended.get(person, 0)
        samples = {(r.identity_id, r.drawer, r.position): r for r in rows}
        total = len(rows) + out
        own = crowd.vectors(person)[_clean(crowd, person, mine)]
        for s in mine:
            if s.kind != OTHER_PERSON:
                continue
            row = samples[s.identity_id, s.drawer, s.position]
            if not row.named:
                plan[s.key] = Strong(t('visitante sem nome'))
            elif len(mine) + out > total * MAX_SHARE:
                plan[s.key] = Strong(t('excesso de suspeitas ({x} de {total}): o lado errado pode ser o outro', x=len(mine) + out, total=total))
            else:
                plan[s.key] = strong_evidence(row.sample, own, _rivals(crowd, row.sample, person, own, doubtful), different(person))
    return plan


def screen_entry(new: list[np.ndarray], own: list[np.ndarray], crowd: Crowd, name: str, different: frozenset[str] = frozenset()) -> list[Strong]:
    """Julga cada amostra que vai entrar no cadastro de `name`, contra o que ele tinha ANTES: assim, muitas erradas de
    uma vez não se defendem, nem tiram o lugar das boas. Se a maioria é da mesma outra pessoa, são todas:
    chegam juntas, da mesma captura.
    """
    if not new:
        return []
    base = np.stack(own) if own else np.empty((0, len(new[0])), np.float32)
    result = [strong_evidence(e, base, _rivals(crowd, e, name, base, {}), different) for e in new]
    strong = [r for r in result if not r.refusal]
    for who in {r.resembles for r in strong}:
        same = [r for r in strong if r.resembles == who]
        if len(same) > len(new) / 2:
            reason = t('chegou junto com outras {n}, de {n2}, que são de {who} com evidências fortes', n=len(same), n2=len(new), who=who)
            return [r if not r.refusal and r.resembles == who else Strong('', who, (reason,), {}) for r in result]
    return result
