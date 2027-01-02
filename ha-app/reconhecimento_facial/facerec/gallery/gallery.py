"""Galeria de pessoas: cada ID tem nome opcional, várias amostras (protótipos) de embedding e uma foto."""

from __future__ import annotations

import time
import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

import numpy as np

from ..i18n import t
from ..config import clean_name
from ..log import error_text, log, note
from ..render import hue_color, name_color, name_hue
from .checks import NAME, Checks
from .crowd import Crowd
from .matrix import SampleMatrix
from .people_store import ACTIVITY, PeopleStore
from .photos import PhotoStore
from .sample import (
    ENROLLED,
    GUIDED,
    LEARNED,
    RIGHT,
    LEFT,
    SAMPLE_FORMAT,
    SIDES,
    UNMEASURED,
    VISITOR,
    came_by,
    format_of,
    info_of,
    merge_info,
    pack,
    quality_of,
    side_of,
    unpack,
    with_info,
)
from .suspects import ALIKE, SUPPORT, Strong, fingerprint, screen_entry
from .suspended import FROM_ENTRY, FROM_GALLERY, SuspendedSample
from .tracked import TrackedList, latest, touch, tracked

MAX_PROTOTYPES = 45  # amostras por pessoa em cada conjunto de ângulo (frente e dois lados), em cada luz
NEAR_DUPLICATE = 0.85  # amostra mais parecida que isso com uma guardada não traz informação nova
RENEW_MIN_QUALITY = 0.10  # nota mínima da amostra nova para tomar o lugar de uma quase igual
VARIED_PER_CAPTURE = 15  # de um cadastro ou Juntar amostras, entram no máximo tantas variadas de cada ângulo
SAVE_INTERVAL = 60.0  # s entre gravações automáticas (aprendizado)
PHOTO_SCORE_VERSION = 6  # versão da fórmula da nota da foto
# notas de fórmulas antigas valem menos (até a 5, quem olhava para baixo podia ter nota alta)
OLD_PHOTO_SCORE_WEIGHT: dict[int | None, float] = {6: 1.0, 5: 0.3, 4: 0.2, 3: 0.1}
WEAK_PROTOTYPES = 3  # cadastro com menos amostras que isso é fraco (completa pela pessoa nova)
MIN_PHOTO_SCORE = 120.0  # foto aceitável: mínimo para guardar e para cadastrar (0 a 1000)
PHOTO_IMPROVEMENT = 1.15  # só troca a foto se a nova for 15% melhor
RESTORE_SAME = 0.99  # amostra atual igual a uma do backup (gravadas com 5 casas): é a mesma
RESTORE_OTHER_LIGHT = 0.5  # amostra atual menos parecida que isso com todas do backup: outra luz


def normalize(v: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(v)
    return v / n if n > 0 else v


def fit_prototypes(prototypes: list[np.ndarray], maximum: int = MAX_PROTOTYPES,
                   reserved: Counter[str] | None = None) -> list[np.ndarray]:
    """Deixa no máximo `maximum` amostras em cada conjunto de ângulo (frente e os dois lados).

    Passando do limite, das duas amostras mais parecidas do conjunto sai a de pior qualidade (empate: a mais
    antiga). Assim uma ruim nunca tira o lugar de uma boa, e uma de lado não disputa com uma de frente.
    As sem ângulo medido (de antes da 1.3.33) ficam só no espaço que sobra e são as primeiras a sair.
    A primeira (a do cadastro) fica sempre. `reserved`: lugares guardados para as suspensas, por conjunto.
    """
    kept, reserved = list(prototypes), reserved or Counter()
    if len(kept) <= maximum - sum(reserved.values()):
        return kept
    groups: dict[str, list[int]] = {side: [] for side in (*SIDES, UNMEASURED)}
    for i, sample in enumerate(kept):
        groups[side_of(sample)].append(i)
    stay: list[int] = []
    for side in SIDES:
        stay += _trim(kept, groups[side], maximum - reserved[side])
    free = len(SIDES) * maximum - len(stay) - sum(reserved[side] for side in SIDES)
    stay += _trim(kept, groups[UNMEASURED], min(maximum, free) - reserved[UNMEASURED])
    return [kept[i] for i in sorted(stay)]


def _trim(samples: list[np.ndarray], group: list[int], limit: int) -> list[int]:
    """Tira as repetidas de um conjunto (posições em `samples`) até caber em `limit`; a posição 0 nunca sai."""
    group = list(group)
    if len(group) <= max(limit, 0):
        return group
    block = np.stack([samples[i] for i in group])
    sims = block @ block.T
    np.fill_diagonal(sims, -np.inf)
    quality = [quality_of(samples[i]) for i in group]
    while len(group) > max(limit, 0) and group != [0]:
        a, b = sorted(int(n) for n in np.unravel_index(int(np.argmax(sims)), sims.shape))
        out = b if group[a] == 0 or quality[b] < quality[a] else a
        group.pop(out)
        quality.pop(out)
        sims = np.delete(np.delete(sims, out, axis=0), out, axis=1)
    return group


def _holds(identity: Identity, sample: np.ndarray) -> bool:
    return any(e is sample for e in identity.all_prototypes)


def unknown_label(identity_id: str) -> str:
    """Nome exibido de um visitante sem nome."""
    return t('Desconhecido ({id})', id=identity_id)

# referência de luz no rosto de cada pessoa: o valor que só 25% dos quadros guardados passam
FACE_REF_PERCENTILE = 75
FACE_REF_MIN = 30  # quadros mínimos para ter referência (antes disso vale a luz do ambiente)
FACE_REF_KEEP = 300  # quadros guardados por pessoa (os mais recentes)

UNKNOWN_HUE = 14  # laranja: é a de quem não foi identificado, no Histórico
LOGGED_NAMES = 30  # nomes na linha do log ao abrir
CLOSEST = 50  # pessoas com a semelhança informada em cada comparação
MIN_HUE_DISTANCE = 15  # matizes mais próximas que isto parecem a mesma cor


@dataclass
class Identity:
    id: str
    prototypes: list[np.ndarray]  # amostras com luz normal
    name: str | None = None
    recognitions: int = 1
    created_at: float = field(default_factory=time.time)
    photo_score: float = 0.0
    last_seen: float | None = None  # último reconhecimento
    last_room: str | None = None  # ambiente do último reconhecimento
    # amostras com pouca luz (imagem escura ou câmera no infravermelho): um conjunto à parte, para
    # as de noite nunca tirarem o lugar das de luz normal (nem o contrário)
    night_prototypes: list[np.ndarray] = field(default_factory=list)
    # brilho do rosto em quadros bons e reconhecidos, com cor, por câmera (slug do ambiente; mais
    # recentes no fim). A referência é da própria pessoa (o tom de pele não conta) e de cada câmera
    # (cada uma tem a sua exposição e o seu ângulo). Só decide a gaveta das amostras novas; as amostras
    # continuam valendo para reconhecer em todas as câmeras.
    face_light: dict[str, list[float]] = field(default_factory=dict)
    hue: int | None = None  # cor da pessoa na página (matiz, 0 a 179); None: ainda sem nome

    def __setattr__(self, name: str, value) -> None:
        if name in ('prototypes', 'night_prototypes'):
            value = tracked(value)
        elif name in ('id', 'name'):
            self.__dict__['_touched'] = touch()
        elif name in ('hue', 'created_at', 'photo_score'):
            self.__dict__['_edited'] = touch()
        self.__dict__[name] = value
        if name in ('prototypes', 'night_prototypes'):
            self.__dict__['_touched'] = touch()

    @property
    def stamp(self) -> int:
        """O número da última mudança nas amostras ou no nome (ver tracked.py)."""
        return max(self._touched, self.prototypes.stamp, self.night_prototypes.stamp)  # type: ignore[attr-defined]

    @property
    def edited(self) -> int:
        """O número da última mudança em algo que é gravado no cadastro."""
        return max(self.stamp, self._edited)  # type: ignore[attr-defined]

    def face_reference(self, room: str) -> float | None:
        """Brilho típico do rosto desta pessoa com boa luz nesta câmera (None com poucos quadros)."""
        values = self.face_light.get(room) or []
        if len(values) < FACE_REF_MIN:
            return None
        return float(np.percentile(values, FACE_REF_PERCENTILE))

    @property
    def all_prototypes(self) -> list[np.ndarray]:
        return self.prototypes + self.night_prototypes

    def samples_text(self) -> str:
        """Ex.: '45' ou '45 + 15 com luminosidade baixa' (para o log e o painel)."""
        night = f' + {len(self.night_prototypes)} com luminosidade baixa' if self.night_prototypes else ''
        return f'{len(self.prototypes)}{night}'

    @classmethod
    def from_dict(cls, d: dict) -> Identity:
        weight = OLD_PHOTO_SCORE_WEIGHT.get(d.get('photo_score_version'), 0.0)
        return cls(
            id=d['id'],
            prototypes=[unpack(p) for p in d.get('prototypes') or []],
            night_prototypes=[unpack(p) for p in d.get('night_prototypes') or []],
            name=clean_name(d.get('name')) or None,  # nome gravado com quebra de linha (versões antigas)
            recognitions=d.get('recognitions', 1),
            created_at=d.get('created_at', time.time()),
            photo_score=float(d.get('photo_score', 0.0)) * weight,
            last_seen=d.get('last_seen'),
            last_room=d.get('last_room'),
            # a de antes da 0.25.6 era uma lista só, misturando as câmeras: é descartada
            face_light={str(k): [float(v) for v in vals] for k, vals in d['face_light'].items()}
            if isinstance(d.get('face_light'), dict) else {},
            hue=d['hue'] % 180 if isinstance(d.get('hue'), int) else None,
        )

    def to_dict(self) -> dict:
        return {
            'id': self.id,
            'name': self.name,
            'prototypes': [pack(p) for p in self.prototypes],
            'night_prototypes': [pack(p) for p in self.night_prototypes],
            'recognitions': self.recognitions,
            'created_at': self.created_at,
            'photo_score': float(self.photo_score),  # float do Python (float32 não vai para JSON)
            'photo_score_version': PHOTO_SCORE_VERSION,
            'last_seen': self.last_seen,
            'last_room': self.last_room,
            'face_light': self.face_light,
            'hue': self.hue,
        }


def _as_stored(identity: Identity, d: dict) -> bool:
    """A pessoa ficou igual ao que foi lido? Se não (ex.: nota de foto de outra versão), vai na próxima gravação."""
    return (d.get('photo_score_version') == PHOTO_SCORE_VERSION
            and (identity.name, identity.hue, identity.photo_score) == (d.get('name'), d.get('hue'), d.get('photo_score')))


@dataclass
class Match:
    """Resultado da comparação de um rosto com a galeria."""

    name: str | None  # nome exibido da pessoa mais parecida
    identity: Identity | None
    sim: float
    margin: float  # diferença para a segunda pessoa mais parecida (1.0 se não houver)
    runner_up: str | None
    scores: dict[str, float] = field(default_factory=dict)  # semelhança com cada pessoa (nome exibido); ver CLOSEST


class Index(NamedTuple):
    """O que se procura a toda hora, pronto. É outro a cada mudança nas amostras, nos nomes ou em quem está cadastrado."""

    stamp: int  # o da última mudança
    compared: list[Identity]  # quem tem amostras
    by_id: dict[str, Identity]
    by_name: dict[str, list[Identity]]  # nome exibido
    names: dict[str, str]  # ID -> nome exibido


class Gallery:
    def __init__(self, store: PeopleStore, photos: PhotoStore, fixed_names: dict[str, str] | None = None) -> None:
        self.store, self.photos = store, photos
        self.fixed_names = fixed_names or {}  # opção "Renomear IDs": ID -> nome
        data, self._dirty = store.load()
        self._lookup: tuple[int, Index] = -1, Index(-1, [], {}, {}, {})  # (a última mudança vista, o índice): trocados juntos
        self.identities = [Identity.from_dict(d) for d in data]
        # quem está gravado, e o número da última mudança já gravada: só quem mudou depois dela é gravado
        self._stored = set() if self._dirty else {i.id for i, d in zip(self.identities, data, strict=True) if _as_stored(i, d)}
        self._stored_at = latest()
        del data
        self._saved_at = 0.0
        self.on_saved: Callable[[float], object] = lambda ms: None  # recebe quanto levou cada gravação
        self.unsaved = False  # a última gravação falhou (disco cheio, sem permissão)
        # (pessoa, amostras que ela tinha, amostras que chegaram): o que entrou em cadastro que já existia, para
        # o SuspectWatch conferir. Só leitura: não muda o que é guardado
        self.entries: list[tuple[Identity, list[np.ndarray], list[np.ndarray]]] = []
        self.outranked = 0  # do último Juntar amostras: recusadas por serem piores que as parecidas
        self.renewed = 0  # da última entrada: quase iguais, de formato antigo, que deram lugar às novas
        self.protect = False  # suspender sozinho as amostras de outra pessoa (o Hub liga, pela opção do App)
        self._matrix = SampleMatrix()
        self.quarantine = store.held
        self.blocked: list[SuspendedSample] = []  # as barradas na última entrada de amostras
        self._dirty |= self._give_colors()
        self._finish_suspensions()
        names = sorted({self.display_name(i) for i in self.identities})
        more = t(' e mais {names}', names=len(names) - LOGGED_NAMES) if len(names) > LOGGED_NAMES else ''
        log(t('Galeria: {identities} IDs ({names}{more})', identities=len(self.identities), names=', '.join(names[:LOGGED_NAMES]), more=more))
        self.save(force=True)

    # ------------------------------------------------------------ básico ---
    @property
    def identities(self) -> TrackedList:
        return self._identities

    @identities.setter
    def identities(self, people: list[Identity]) -> None:
        self._identities = TrackedList(people)

    @property
    def index(self) -> Index:
        looked, index = self._lookup
        if looked != (now := latest()):
            people = list(self._identities)
            stamp = max((self._identities.stamp, *(i.stamp for i in people)))  # a mudança pode ter sido em quem não está na galeria (ensaio)
            if stamp != index.stamp:
                by_id: dict[str, Identity] = {}
                by_name: dict[str, list[Identity]] = {}
                for i in people:
                    by_id.setdefault(i.id, i)
                    by_name.setdefault(self.display_name(i), []).append(i)
                index = Index(stamp, [i for i in people if i.prototypes or i.night_prototypes], by_id, by_name,
                              {i.id: self.display_name(i) for i in people})
            self._lookup = now, index
        return index

    @property
    def checks_path(self) -> Path:
        """O banco com o resultado da conferência das suspeitas."""
        return self.store.database.path.with_name(NAME)

    def display_name(self, identity: Identity) -> str:
        return self.fixed_names.get(identity.id) or identity.name or unknown_label(identity.id)

    def has_name(self, identity: Identity) -> bool:
        """Pessoa com nome (na galeria ou na opção "Renomear IDs"), não um visitante."""
        return identity.name is not None or identity.id in self.fixed_names

    def get(self, identity_id: str) -> Identity | None:
        return self.index.by_id.get(identity_id.strip().upper())

    def by_name(self, name: str | None, exclude: Identity | None = None) -> Identity | None:
        """ID que já tem esse nome exibido; prefere o que tem a melhor foto."""
        if not name:
            return None
        found = [i for i in self.index.by_name.get(name, ()) if i is not exclude]
        return max(found, key=lambda i: (self.photos.exists(i.id), i.photo_score), default=None)

    def _give_colors(self) -> bool:
        """Cada pessoa com nome recebe uma cor, que não muda mais: a do nome, ou a mais distante das outras se for parecida com a de alguém."""
        painted = False
        for identity in self.identities:
            if identity.hue is not None or not self.has_name(identity):
                continue
            taken = {UNKNOWN_HUE, *(i.hue for i in self.identities if i.hue is not None)}

            def distance(hue: int, taken: set[int] = taken) -> int:
                return min(min(abs(hue - t), 180 - abs(hue - t)) for t in taken)
            wanted = name_hue(self.display_name(identity))
            identity.hue = wanted if distance(wanted) >= MIN_HUE_DISTANCE else max(range(180), key=distance)
            painted = True
        return painted

    def color(self, identity: Identity) -> tuple[int, int, int]:
        return hue_color(identity.hue) if identity.hue is not None else name_color(self.display_name(identity))

    def save(self, force: bool = False) -> None:
        if not (self._dirty and (force or time.time() - self._saved_at > SAVE_INTERVAL)):
            return
        self._give_colors()
        self._saved_at = time.time()  # antes de gravar: com o disco cheio, tenta de novo só no próximo intervalo
        began = time.perf_counter()
        whole, now = not self.store.ready, latest()  # a conversão leva o cadastro inteiro; `now`: o que mudar daqui em diante fica para a próxima
        everyone = {i.id for i in self.identities}
        changed = [i for i in self.identities if whole or i.edited > self._stored_at or i.id not in self._stored]
        try:
            self.store.save([i.to_dict() for i in changed], everyone)
        except OSError as e:
            # não sobe: interrompia o cadastro no meio, e a mesma visita era cadastrada de novo a cada volta
            self.unsaved = True
            if (text := error_text(t('gravar a galeria'), e)) is not None:
                log(text)
            return
        if self.unsaved:
            log(t('Galeria gravada: o que estava pendente está salvo'))
        self._stored, self._stored_at = everyone, now
        self._dirty = self.unsaved = False
        self.on_saved(1000 * (time.perf_counter() - began))

    @staticmethod
    def _photo_done(action, *args) -> bool:
        """Grava, copia ou apaga uma foto; falha de disco vai para o log e não interrompe o cadastro."""
        try:
            action(*args)
        except OSError as e:
            if (text := error_text(t('gravar a foto'), e)) is not None:
                log(text)
            return False
        return True

    def shift_clock(self, seconds: float) -> None:
        """O relógio andou `seconds` (negativo: para trás): a próxima gravação automática acompanha."""
        self._saved_at += seconds

    # ------------------------------------------------------ reconhecimento ---
    def evaluate(self, emb: np.ndarray) -> Match:
        """Pessoa mais parecida e a margem para a segunda (de nome diferente)."""
        best_by_name: dict[str, tuple[float, Identity]] = {}
        for identity, sim in self._closest(emb):
            name = self.display_name(identity)
            if name not in best_by_name or sim > best_by_name[name][0]:
                best_by_name[name] = (sim, identity)
        if not best_by_name:
            return Match(None, None, 0.0, 1.0, None)
        ranking = sorted(best_by_name.items(), key=lambda kv: kv[1][0], reverse=True)
        name, (sim, identity) = ranking[0]
        runner_up = ranking[1] if len(ranking) > 1 else None
        margin = sim - runner_up[1][0] if runner_up else 1.0
        scores = {n: s for n, (s, _i) in ranking}
        return Match(name, identity, sim, margin, runner_up[0] if runner_up else None, scores)

    def similarities(self, emb: np.ndarray) -> tuple[list[Identity], np.ndarray]:
        """A maior semelhança com cada pessoa que tem amostras."""
        people = self.index.compared
        return people, self._matrix.best(people, emb)

    def _closest(self, emb: np.ndarray) -> list[tuple[Identity, float]]:
        """As pessoas e a semelhança com cada uma; num cadastro grande, só as CLOSEST mais parecidas."""
        people, sims = self.similarities(emb)
        if len(people) > CLOSEST:
            picked = np.sort(np.argpartition(-sims, CLOSEST)[:CLOSEST]).tolist()
            if len({self.display_name(people[n]) for n in picked}) > 1:  # a margem precisa da segunda pessoa, de outro nome
                return [(people[n], float(sims[n])) for n in picked]
        return list(zip(people, sims.tolist(), strict=True))

    def weak(self, identity: Identity) -> bool:
        """Cadastro com poucas amostras (ex.: feito por outra câmera): pode não reconhecer a pessoa."""
        return len(identity.all_prototypes) < WEAK_PROTOTYPES

    def similarity(self, identity: Identity, emb: np.ndarray) -> float:
        """Maior semelhança com as amostras da pessoa (luz normal e pouca luz)."""
        return float(np.max(np.stack(identity.all_prototypes) @ emb))

    def _add(self, identity: Identity, new: list[np.ndarray], night: bool) -> None:
        """Soma amostras à gaveta da luz em que foram vistas (cada conjunto de ângulo com seu limite).

        O lugar das suspensas fica reservado: restaurar nunca tira outra amostra.
        """
        reserved = Counter(side_of(s.vector) for s in self.quarantine.of(identity.id, FROM_GALLERY, night))
        if night:
            identity.night_prototypes = fit_prototypes(identity.night_prototypes + new, reserved=reserved)
        else:
            identity.prototypes = fit_prototypes(identity.prototypes + new, reserved=reserved)

    @staticmethod
    def alike(identity: Identity, emb: np.ndarray, night: bool) -> list[np.ndarray] | None:
        """As guardadas quase iguais a esta; None se alguma não pode sair (a do cadastro ou uma da outra luz)."""
        stored, drawer = identity.all_prototypes, identity.night_prototypes if night else identity.prototypes
        found = [e for e in stored if float(e @ emb) >= NEAR_DUPLICATE]
        fixed = any(e is stored[0] or not any(e is d for d in drawer) for e in found)
        return None if fixed else found

    def twins(self, identity: Identity, sample: np.ndarray, night: bool) -> list[np.ndarray] | None:
        """As guardadas quase iguais a esta, que sairiam para ela entrar; None se ela não deve entrar.

        A de formato antigo sai sempre: não tem nota para comparar, e a nova reconhece os mesmos rostos. A do formato
        atual só sai para uma de nota melhor e do mesmo ângulo.
        """
        found, quality = self.alike(identity, sample, night), quality_of(sample)
        if not found:
            return found
        if format_of(sample) < SAMPLE_FORMAT or quality < RENEW_MIN_QUALITY:
            return None
        worse = (format_of(e) < format_of(sample) or side_of(e) == side_of(sample) and quality_of(e) < quality for e in found)
        return found if all(worse) else None

    def _renew(self, identity: Identity, new: list[np.ndarray], night: bool) -> None:
        """Soma amostras à gaveta; cada uma toma o lugar das quase iguais piores, que só saem se ela ficar."""
        for sample in new:
            out = self.twins(identity, sample, night) or []
            before = identity.night_prototypes if night else identity.prototypes
            left = [e for e in before if not any(e is o for o in out)]
            if night:
                identity.night_prototypes = left
            else:
                identity.prototypes = left
            self._add(identity, [sample], night)
            if _holds(identity, sample):
                self.renewed += sum(format_of(e) < SAMPLE_FORMAT for e in out)
            elif night:
                identity.night_prototypes = before
            else:
                identity.prototypes = before

    def count_recognition(self, identity: Identity) -> None:
        identity.recognitions += 1

    def note_face_light(self, identity: Identity, room: str, brightness: float) -> None:
        """Brilho do rosto num quadro bom e reconhecido, com cor, nesta câmera (base da referência)."""
        values = identity.face_light.get(room, []) + [round(float(brightness), 1)]
        identity.face_light[room] = values[-FACE_REF_KEEP:]

    def mark_seen(self, identity: Identity, now: float, room: str) -> None:
        """Guarda quando e onde a pessoa foi reconhecida pela última vez (gravado com o resto)."""
        identity.last_seen, identity.last_room = now, room

    def activity(self) -> dict[str, dict]:
        """O que muda a cada reconhecimento, por ID (ver people_store.ACTIVITY)."""
        return {i.id: {name: getattr(i, name) for name in ACTIVITY} for i in self.identities}

    def take_activity(self, found: dict[str, dict]) -> None:
        """Junta a atividade guardada no histórico: vale a mais nova e, na contagem, a maior."""
        for identity in self.identities:
            if not (kept := found.get(identity.id)):
                continue
            total = max(kept['recognitions'] or 0, identity.recognitions)  # com o histórico indisponível, a contagem recomeçou
            if (kept['last_seen'] or 0) >= (identity.last_seen or 0):
                for name in ACTIVITY:
                    setattr(identity, name, kept[name])
            identity.recognitions = total

    def learn(self, identity: Identity, emb: np.ndarray, sim: float, learn_threshold: float,
              night: bool = False) -> bool:
        """Guarda amostra nova só quando o reconhecimento é bem seguro (evita misturar pessoas).

        Devolve se ela ficou: com o conjunto cheio, a pior que as parecidas não entra. `self.renewed`: quantas
        quase iguais, de formato antigo, deram lugar a ela.
        """
        self.renewed = 0
        if sim < learn_threshold or self.belongs_to_other(identity, emb):
            return False
        sample = came_by(emb, LEARNED)
        if self.twins(identity, sample, night) is None:
            return False
        self._renew(identity, [sample], night)
        if not _holds(identity, sample):
            return False
        self._dirty = True
        return True

    @staticmethod
    def select_prototypes(embs: list[np.ndarray], maximum: int = VARIED_PER_CAPTURE) -> list[np.ndarray]:
        """Média + até `maximum` amostras variadas de cada ângulo, as melhores primeiro, sem as quase iguais.

        A média é só dos rostos de frente, se houver: misturada com os de lado, não pareceria nenhum dos dois.
        """
        front = [e for e in embs if side_of(e) not in (LEFT, RIGHT)] or embs
        mean = with_info(normalize(np.mean(front, axis=0)), merge_info(front))
        closest = max(front, key=lambda e: float(mean @ e))  # a média não tem rosto: o segundo modelo usa o mais parecido
        mean.crop = getattr(closest, 'crop', None)
        chosen: list[np.ndarray] = [mean]
        count = Counter([side_of(chosen[0])])
        for e in sorted(embs, key=quality_of, reverse=True):
            side = side_of(e)
            if count[side] < maximum and float(np.max(np.stack(chosen) @ e)) < NEAR_DUPLICATE:
                chosen.append(e)
                count[side] += 1
        return chosen

    # ------------------------------------------------------------- edição ---
    def apply_fixed_names(self) -> None:
        """Grava na galeria o nome da opção "Renomear IDs" (vale mesmo se a opção for tirada depois)."""
        for identity in self.identities:
            fixed = self.fixed_names.get(identity.id)
            if fixed and identity.name != fixed:
                self.rename(identity, fixed)
                log(t('{id} gravado na galeria como {fixed} (opção "Renomear IDs")', id=identity.id, fixed=fixed))

    def rename(self, identity: Identity, name: str) -> None:
        identity.name = name
        self._dirty = True
        self.save(force=True)

    def delete(self, ids: list[str]) -> None:
        """Apaga IDs (amostras e foto)."""
        targets = {i.strip().upper() for i in ids if i.strip()}
        for identity in [i for i in self.identities if i.id in targets]:
            self.store.forget(identity.id)
            self.identities.remove(identity)
            self.quarantine.forget(identity.id)
            Checks(self.checks_path).forget(identity.id)
            self._dirty = True
            note(f'ID apagado: {identity.id} ({self.display_name(identity)})')
        self.save(force=True)

    def name_visitor(self, identity: Identity, name: str, embs: list[np.ndarray], night: bool = False) -> Identity:
        """Dá nome a um visitante; se o nome já existe, junta o visitante a essa pessoa."""
        self.blocked = []
        new = self._to_enroll(embs)
        existing = self.by_name(name, exclude=identity)
        if existing is None:
            identity.name = name
            self._add(identity, new, night)
            target = identity
        else:
            before = existing.all_prototypes
            kept = self._admit(existing, [(identity.prototypes, False), (identity.night_prototypes, True), (new, night)])
            self.entries.append((existing, before, kept))
            if (identity.last_seen or 0) > (existing.last_seen or 0):
                existing.last_seen, existing.last_room = identity.last_seen, identity.last_room
            if (kept and self.photos.exists(identity.id) and identity.photo_score > existing.photo_score
                    and self._photo_done(self.photos.copy, identity.id, existing.id)):
                existing.photo_score = identity.photo_score
            self.identities.remove(identity)  # a pasta dele só sai depois de tudo gravado na da pessoa
            self.quarantine.move(identity.id, existing.id)
            Checks(self.checks_path).forget(identity.id)
            target = existing
        self._dirty = True
        self.save(force=True)
        return target

    def _to_enroll(self, embs: list[np.ndarray]) -> list[np.ndarray]:
        return [came_by(e, ENROLLED) for e in self.select_prototypes(embs)] if embs else []

    def try_join(self, visitor: Identity, trial: Identity, embs: list[np.ndarray], night: bool) -> tuple[list[np.ndarray], list[Strong]]:
        """Ensaio de `name_visitor` em `trial`, uma cópia do cadastro da pessoa: nada é gravado, e a galeria não muda.

        Devolve as amostras que chegariam ao cadastro e o motivo de cada uma que ficaria suspensa.
        """
        groups, renewed = [(visitor.prototypes, False), (visitor.night_prototypes, True), (self._to_enroll(embs), night)], self.renewed
        held = {id(e): verdict for e, verdict in self._foreign(trial, [e for samples, _ in groups for e in samples])}
        arriving = [[e for e in samples if id(e) not in held] for samples, _ in groups]
        for samples, (_, dark) in zip(arriving, groups, strict=True):
            self._renew(trial, samples, dark)
        self.renewed = renewed
        return [e for samples in arriving for e in samples], list(held.values())

    def enroll(self, embs: list[np.ndarray], name: str | None = None, night: bool = False) -> Identity:
        """Cadastra uma pessoa nova; se o nome já existe, as amostras vão para essa pessoa."""
        self.blocked = []
        prototypes: list[np.ndarray] = [came_by(e, ENROLLED if name else VISITOR) for e in self.select_prototypes(embs)]
        identity = self.by_name(name)
        if identity is not None:
            before = identity.all_prototypes
            self.entries.append((identity, before, self._admit(identity, [(prototypes, night)])))
        else:
            identity = Identity(id=f'FACE-{uuid.uuid4().hex[:8].upper()}', prototypes=[], name=name)
            self._add(identity, prototypes, night)
            self.identities.append(identity)
        self._dirty = True
        self.save(force=True)
        return identity

    def add_samples(self, identity: Identity, embs: list[np.ndarray], night: bool = False) -> int:
        """Soma amostras novas a um ID (cadastro guiado), no conjunto da luz em que foram vistas.

        Devolve quantas entraram. `self.outranked`: quantas não ficaram, por serem piores que as parecidas;
        `self.renewed`: quantas quase iguais, de formato antigo, deram lugar às novas.
        """
        self.renewed = 0
        new: list[np.ndarray] = [e for e in (came_by(s, GUIDED) for s in self.select_prototypes(embs))
                                 if self.twins(identity, e, night) is not None]
        before = identity.all_prototypes
        admitted = self._admit(identity, [(new, night)])
        new = [e for e in admitted if _holds(identity, e)]
        self.outranked = len(admitted) - len(new)
        self.entries.append((identity, before, new))
        self._dirty = True
        self.save(force=True)
        return len(new)

    def restore_samples(self, identity: Identity, embs: list, night_embs: list | None = None) -> int:
        """Devolve a um ID amostras antigas dele (ex.: de um backup). Devolve quantas ficaram.

        As antigas de luz normal voltam em primeiro (a do cadastro original volta a ser a
        protegida). Das atuais de luz normal: as que são cópia de uma antiga saem; as que não se
        parecem com nenhuma antiga (semelhança < RESTORE_OTHER_LIGHT) foram vistas em outra luz e
        passam para o conjunto de pouca luz (ex.: cadastro guiado no escuro antes de existirem os
        dois conjuntos); as demais ficam, se couberem.
        """
        restored, restored_night = ([with_info(normalize(np.asarray(e, np.float32)), info_of(e)) for e in group]
                                    for group in (embs, night_embs or []))
        old = np.stack(restored) if restored else None
        keep: list[np.ndarray] = []
        to_night: list[np.ndarray] = []
        for p in identity.prototypes:
            best = float(np.max(old @ p)) if old is not None else 1.0
            if best >= RESTORE_SAME:
                continue  # a mesma amostra que já está no backup
            (to_night if best < RESTORE_OTHER_LIGHT else keep).append(p)
        identity.prototypes, night = [], identity.night_prototypes
        identity.night_prototypes = []
        self._add(identity, restored + keep, False)
        self._add(identity, restored_night + night + to_night, True)
        self._dirty = True
        self.save(force=True)
        return sum(any(p is r for r in restored + restored_night) for p in identity.all_prototypes)

    # ---------------------------------------------------------- suspensão ---
    def closest_other(self, name: str, emb: np.ndarray) -> tuple[str | None, float]:
        """A pessoa mais parecida que não tem esse nome."""
        people, sims = self.similarities(emb)
        for n in np.argsort(-sims):
            if (other := self.display_name(people[n])) != name:
                return other, float(sims[n])
        return None, 0.0

    def _like_other(self, name: str, emb: np.ndarray) -> bool:
        """Alguma outra pessoa com nome tem SUPPORT amostras parecidas com esta? É o mínimo da evidência forte."""
        people, found = self.index.compared, Counter[str]()
        counts = self._matrix.alike(people, emb, ALIKE - 0.001)  # a folga cobre o arredondamento da conta
        for n in np.flatnonzero(counts):
            if self.has_name(people[n]):
                found[self.display_name(people[n])] += int(counts[n])  # dois IDs com o mesmo nome são a mesma pessoa
        return any(total >= SUPPORT for other, total in found.items() if other != name)

    def _screen(self, identity: Identity, embs: list[np.ndarray]) -> list[Strong]:
        if not self.protect or not self.has_name(identity):
            return [Strong('proteção desligada')] * len(embs)
        name = self.display_name(identity)
        if not any(self._like_other(name, e) for e in embs):  # sem isso não há evidência forte, e comparar tudo seria à toa
            return [Strong('evidências insuficientes para suspender')] * len(embs)
        own = [e for i in self.index.by_name.get(name, ()) for e in i.all_prototypes]
        return screen_entry(embs, own, Crowd(self), name, self.different_from(name))

    def different_from(self, name: str) -> frozenset[str]:
        """Nomes que o usuário confirmou serem de outra pessoa, mesmo com o rosto muito parecido."""
        found = set()
        for pair in self.quarantine.different:
            names = [self.display_name(i) for i in map(self.get, pair) if i is not None]
            if len(names) == 2 and name in names:
                found.add(names[1] if names[0] == name else names[0])
        return frozenset(found - {name})

    def set_different(self, ids: tuple[str, str], different: bool) -> bool:
        """Guarda (ou desfaz) a confirmação de que os dois IDs são pessoas diferentes. Devolve se gravou."""
        before, pair = self.quarantine.different, sorted(ids)
        self.quarantine.different = [p for p in before if p != pair] + ([pair] if different else [])
        if self.quarantine.save():
            return True
        self.quarantine.different = before
        return False

    def belongs_to_other(self, identity: Identity, emb: np.ndarray) -> bool:
        """A amostra é, com evidências fortes, de outra pessoa cadastrada (não é aprendida)."""
        return not self._screen(identity, [emb])[0].refusal

    def _foreign(self, identity: Identity, embs: list[np.ndarray]) -> list[tuple[np.ndarray, Strong]]:
        """Das amostras que chegam, as de outra pessoa, com o motivo. As que o usuário já restaurou não contam."""
        released = self.quarantine.released.get(identity.id, [])
        return [(e, verdict) for e, verdict in zip(embs, self._screen(identity, embs), strict=True)
                if not verdict.refusal and fingerprint(e) not in released]

    def _admit(self, identity: Identity, groups: list[tuple[list[np.ndarray], bool]]) -> list[np.ndarray]:
        """Põe no cadastro as amostras que chegam (amostras, pouca luz?). As de outra pessoa ficam suspensas,
        sem entrar: num cadastro cheio, elas tirariam o lugar das boas. Devolve as que entraram."""
        arriving = [(e, night) for embs, night in groups for e in embs]
        light = {id(e): night for e, night in arriving}
        now = time.time()
        held = [(emb, self._record(identity, emb, light[id(emb)], FROM_ENTRY, now, verdict))
                for emb, verdict in self._foreign(identity, [e for e, _ in arriving])]
        if held and not self._hold([record for _, record in held]):
            held = []  # sem gravar em disco, suspender poderia perder a amostra: entra, e o aviso continua
        self.blocked = [record for _, record in held]
        out = {id(emb) for emb, _ in held}
        for embs, night in groups:
            self._renew(identity, [e for e in embs if id(e) not in out], night)
        return [e for e, _ in arriving if id(e) not in out]

    def _record(self, identity: Identity, emb: np.ndarray, night: bool, origin: str, now: float,
                verdict: Strong) -> SuspendedSample:
        other = self.by_name(verdict.resembles)
        return SuspendedSample(fingerprint(emb), identity.id, self.display_name(identity), origin, night, now, verdict.resembles,
                               other.id if other else None, list(verdict.evidence), dict(verdict.measures), emb,
                               original=origin == FROM_GALLERY and emb is identity.all_prototypes[0]
                               and not any(s.original for s in self.quarantine.of(identity.id)))  # suspensa, ela continua sendo a original

    def _hold(self, records: list[SuspendedSample]) -> bool:
        """Guarda as suspensas no disco ANTES de elas saírem da galeria. Devolve se gravou."""
        before, new = self.quarantine.samples, {(r.identity_id, r.code) for r in records}
        self.quarantine.samples = [s for s in before if (s.identity_id, s.code) not in new] + records
        if self.quarantine.save():
            return True
        self.quarantine.samples = before
        return False

    def suspend(self, wanted: list[tuple[str, bool, np.ndarray, Strong]]) -> list[SuspendedSample]:
        """Tira amostras do reconhecimento, guardando-as inteiras: (ID, pouca luz?, amostra, motivo)."""
        now, records = time.time(), []
        for identity_id, night, emb, verdict in wanted:
            identity = self.get(identity_id)
            if identity is None or fingerprint(emb) in self.quarantine.released.get(identity.id, []):
                continue
            drawer = identity.night_prototypes if night else identity.prototypes
            if any(e is emb for e in drawer):  # a galeria pode ter mudado desde a conferência
                records.append(self._record(identity, emb, night, FROM_GALLERY, now, verdict))
        if not records or not self._hold(records):
            return []
        self._finish_suspensions()
        self.save(force=True)
        return records

    def _finish_suspensions(self) -> None:
        """Tira da galeria o que está suspenso (também ao abrir, se o App caiu entre as duas gravações)."""
        for identity in self.identities:
            for night in (False, True):
                codes = {s.code for s in self.quarantine.of(identity.id, night=night)}
                drawer = identity.night_prototypes if night else identity.prototypes
                left = [e for e in drawer if fingerprint(e) not in codes] if codes else drawer
                if len(left) == len(drawer) or not left and len(identity.all_prototypes) == len(drawer):
                    continue  # nada a tirar, ou o ID ficaria sem nenhuma amostra
                if night:
                    identity.night_prototypes = left
                else:
                    identity.prototypes = left
                self._dirty = True

    def restore_suspended(self, records: list[SuspendedSample]) -> list[SuspendedSample]:
        """Devolve amostras suspensas ao cadastro, cada uma no lugar que tinha. Elas não são mais suspensas.

        O cadastro e as suspensas vão na mesma gravação: se não der, tudo fica como estava.
        """
        wanted, held = {s.place for s in records}, self.quarantine.samples
        done = [s for s in held if s.place in wanted and self.get(s.identity_id) is not None]
        if not done:
            return []
        before = {i.id: (i.prototypes, i.night_prototypes) for i in self.identities}
        released = {k: list(v) for k, v in self.quarantine.released.items()}
        for identity in self.identities:
            for night in (False, True):
                if any(s.identity_id == identity.id and s.night == night for s in done):
                    self._put_back(identity, night, done)
        self.quarantine.samples = [s for s in held if not any(s is d for d in done)]
        for record in done:
            self.quarantine.released.setdefault(record.identity_id, []).append(record.code)
        self._dirty = True
        self.save(force=True)
        if not self.unsaved:
            return done
        self.quarantine.samples, self.quarantine.released = held, released
        for identity in self.identities:
            identity.prototypes, identity.night_prototypes = before[identity.id]
        return []

    def _put_back(self, identity: Identity, night: bool, done: list[SuspendedSample]) -> None:
        """Devolve à gaveta as de `done`; a do cadastro original volta a ser a primeira."""
        mine = [s for s in done if s.identity_id == identity.id and s.night == night]
        codes = {s.code for s in mine}  # a única amostra do ID fica no cadastro mesmo suspensa: não pode voltar em dobro
        drawer = [e for e in (identity.night_prototypes if night else identity.prototypes) if fingerprint(e) not in codes]
        back = [s for s in mine if s.origin == FROM_GALLERY]
        drawer = [s.vector for s in back if s.original] + drawer + [s.vector for s in back if not s.original]
        if night:
            identity.night_prototypes = drawer
        else:
            identity.prototypes = drawer
        if arrived := [s.vector for s in mine if s.origin == FROM_ENTRY]:
            self._add(identity, arrived, night)

    # -------------------------------------------------------------- fotos ---
    def has_photo(self, identity: Identity) -> bool:
        return self.photos.exists(identity.id)

    def photo(self, identity: Identity) -> bytes | None:
        return self.photos.read(identity.id)

    def save_photo(self, identity: Identity, jpeg: bytes, score: float, minimum: float = MIN_PHOTO_SCORE) -> bool:
        """Guarda a foto se for melhor que a atual (uma por pessoa, a melhor até agora).

        `minimum` 0 só no cadastro feito pelo usuário: uma foto ruim mostra quem é até aparecer
        uma aceitável, que a troca sozinha.
        """
        if score < minimum or score <= identity.photo_score * PHOTO_IMPROVEMENT:
            return False
        if not self._photo_done(self.photos.write, identity.id, jpeg):
            return False
        identity.photo_score = float(score)
        self._dirty = True
        return True

    def restore_photo(self, identity: Identity, jpeg: bytes, score: float) -> None:
        """Volta uma foto guardada antes, com a nota dela (sem comparar com a atual)."""
        if self._photo_done(self.photos.write, identity.id, jpeg):
            identity.photo_score = float(score)
        self.mark_dirty()

    def mark_dirty(self) -> None:
        self._dirty = True
        self.save(force=True)

    def demote_photo(self, identity: Identity) -> None:
        """Zera a nota da foto: ela continua aparecendo até chegar uma aceitável, que a troca."""
        identity.photo_score = 0.0
        self._dirty = True
        self.save(force=True)

    def best_photo(self, name: str) -> bytes | None:
        """Melhor foto entre os IDs com esse nome exibido."""
        found = [i for i in self.index.by_name.get(name, ()) if self.photos.exists(i.id)]
        if not found:
            return None
        return self.photos.read(max(found, key=lambda i: i.photo_score).id)
