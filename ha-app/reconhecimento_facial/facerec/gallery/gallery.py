"""Galeria de pessoas: cada ID tem nome opcional, várias amostras (protótipos) de embedding e uma foto."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field

import numpy as np

from ..config import clean_name
from ..log import error_text, log
from .photos import PhotoStore
from .store import GalleryStore

MAX_PROTOTYPES = 45  # amostras guardadas por pessoa em cada conjunto (luz normal e pouca luz)
NEAR_DUPLICATE = 0.85  # amostra mais parecida que isso com uma guardada não traz informação nova
VARIED_PER_CAPTURE = 15  # de um cadastro ou Juntar amostras, entram no máximo tantas amostras variadas
SAVE_INTERVAL = 60.0  # s entre gravações automáticas (aprendizado)
PHOTO_SCORE_VERSION = 5  # versão da fórmula da nota da foto
OLD_PHOTO_SCORE_WEIGHT: dict[int | None, float] = {5: 1.0, 4: 0.6, 3: 0.35}  # notas de fórmulas antigas valem menos
WEAK_PROTOTYPES = 3  # cadastro com menos amostras que isso é fraco (completa pela pessoa nova)
MIN_PHOTO_SCORE = 120.0  # foto aceitável: mínimo para guardar e para cadastrar (0 a 1000)
PHOTO_IMPROVEMENT = 1.15  # só troca a foto se a nova for 15% melhor
RESTORE_SAME = 0.99  # amostra atual igual a uma do backup (gravadas com 5 casas): é a mesma
RESTORE_OTHER_LIGHT = 0.5  # amostra atual menos parecida que isso com todas do backup: outra luz


def normalize(v: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(v)
    return v / n if n > 0 else v


def fit_prototypes(prototypes: list[np.ndarray], maximum: int = MAX_PROTOTYPES) -> list[np.ndarray]:
    """Deixa no máximo `maximum` amostras, tirando as mais repetidas (não as mais antigas).

    Cada amostra mostra a pessoa num ângulo, numa luz e numa câmera. Passando do limite, sai a
    amostra mais parecida com outra que fica (a mais antiga das duas), e assim ângulos e câmeras
    diferentes continuam juntos. A primeira (a do cadastro) fica sempre.
    """
    kept = list(prototypes)
    if len(kept) <= maximum:
        return kept
    sims = np.stack(kept) @ np.stack(kept).T
    np.fill_diagonal(sims, -np.inf)
    while len(kept) > maximum:
        nearest = sims.max(axis=1)
        nearest[0] = -np.inf  # a amostra do cadastro nunca sai
        i = int(np.argmax(nearest))  # empate: a mais antiga
        kept.pop(i)
        sims = np.delete(np.delete(sims, i, axis=0), i, axis=1)
    return kept


def unknown_label(identity_id: str) -> str:
    """Nome exibido de um visitante sem nome."""
    return f'Desconhecido ({identity_id})'

# referência de luz no rosto de cada pessoa: o valor que só 25% dos quadros guardados passam
FACE_REF_PERCENTILE = 75
FACE_REF_MIN = 30  # quadros mínimos para ter referência (antes disso vale a luz do cômodo)
FACE_REF_KEEP = 300  # quadros guardados por pessoa (os mais recentes)


@dataclass
class Identity:
    id: str
    prototypes: list[np.ndarray]  # amostras com luz normal
    name: str | None = None
    recognitions: int = 1
    created_at: float = field(default_factory=time.time)
    photo_score: float = 0.0
    last_seen: float | None = None  # último reconhecimento
    last_room: str | None = None  # cômodo do último reconhecimento
    # amostras com pouca luz (imagem escura ou câmera no infravermelho): um conjunto à parte, para
    # as de noite nunca tirarem o lugar das de luz normal (nem o contrário)
    night_prototypes: list[np.ndarray] = field(default_factory=list)
    # brilho do rosto em quadros bons e reconhecidos, com cor, por câmera (slug do cômodo; mais
    # recentes no fim). A referência é da própria pessoa (o tom de pele não conta) e de cada câmera
    # (cada uma tem a sua exposição e o seu ângulo). Só decide a gaveta das amostras novas; as amostras
    # continuam valendo para reconhecer em todas as câmeras.
    face_light: dict[str, list[float]] = field(default_factory=dict)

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
        """Ex.: '45' ou '45 + 15 com pouca luz' (para o log e o painel)."""
        night = f' + {len(self.night_prototypes)} com pouca luz' if self.night_prototypes else ''
        return f'{len(self.prototypes)}{night}'

    @classmethod
    def from_dict(cls, d: dict) -> Identity:
        weight = OLD_PHOTO_SCORE_WEIGHT.get(d.get('photo_score_version'), 0.0)
        return cls(
            id=d['id'],
            prototypes=[np.asarray(p, np.float32) for p in d.get('prototypes') or []],
            night_prototypes=[np.asarray(p, np.float32) for p in d.get('night_prototypes') or []],
            name=clean_name(d.get('name')) or None,  # nome gravado com quebra de linha (versões antigas)
            recognitions=d.get('recognitions', 1),
            created_at=d.get('created_at', time.time()),
            photo_score=float(d.get('photo_score', 0.0)) * weight,
            last_seen=d.get('last_seen'),
            last_room=d.get('last_room'),
            # a de antes da 0.25.6 era uma lista só, misturando as câmeras: é descartada
            face_light={str(k): [float(v) for v in vals] for k, vals in d['face_light'].items()}
            if isinstance(d.get('face_light'), dict) else {},
        )

    def to_dict(self) -> dict:
        return {
            'id': self.id,
            'name': self.name,
            'prototypes': [p.round(5).tolist() for p in self.prototypes],
            'night_prototypes': [p.round(5).tolist() for p in self.night_prototypes],
            'recognitions': self.recognitions,
            'created_at': self.created_at,
            'photo_score': float(self.photo_score),  # float do Python (float32 não vai para JSON)
            'photo_score_version': PHOTO_SCORE_VERSION,
            'last_seen': self.last_seen,
            'last_room': self.last_room,
            'face_light': self.face_light,
        }


@dataclass
class Match:
    """Resultado da comparação de um rosto com a galeria."""

    name: str | None  # nome exibido da pessoa mais parecida
    identity: Identity | None
    sim: float
    margin: float  # diferença para a segunda pessoa mais parecida (1.0 se não houver)
    runner_up: str | None
    scores: dict[str, float] = field(default_factory=dict)  # semelhança com cada pessoa (nome exibido)


class Gallery:
    def __init__(self, store: GalleryStore, photos: PhotoStore, fixed_names: dict[str, str] | None = None) -> None:
        self.store, self.photos = store, photos
        self.fixed_names = fixed_names or {}  # opção "Renomear IDs": ID -> nome
        data, self._dirty = store.load()
        self.identities = [Identity.from_dict(d) for d in data]
        self._saved_at = 0.0
        self.unsaved = False  # a última gravação falhou (disco cheio, sem permissão)
        names = ', '.join(sorted({self.display_name(i) for i in self.identities}))
        log(f'Galeria: {len(self.identities)} IDs ({names})')
        self.save(force=True)

    # ------------------------------------------------------------ básico ---
    def display_name(self, identity: Identity) -> str:
        return self.fixed_names.get(identity.id) or identity.name or unknown_label(identity.id)

    def has_name(self, identity: Identity) -> bool:
        """Pessoa com nome (na galeria ou na opção "Renomear IDs"), não um visitante."""
        return identity.name is not None or identity.id in self.fixed_names

    def get(self, identity_id: str) -> Identity | None:
        wanted = identity_id.strip().upper()
        return next((i for i in self.identities if i.id == wanted), None)

    def by_name(self, name: str | None, exclude: Identity | None = None) -> Identity | None:
        """ID que já tem esse nome exibido; prefere o que tem a melhor foto."""
        if not name:
            return None
        found = [i for i in self.identities if i is not exclude and self.display_name(i) == name]
        return max(found, key=lambda i: (self.photos.exists(i.id), i.photo_score), default=None)

    def save(self, force: bool = False) -> None:
        if not (self._dirty and (force or time.time() - self._saved_at > SAVE_INTERVAL)):
            return
        self._saved_at = time.time()  # antes de gravar: com o disco cheio, tenta de novo só no próximo intervalo
        try:
            self.store.save([i.to_dict() for i in self.identities])
        except OSError as e:
            # não sobe: interrompia o cadastro no meio, e a mesma visita era cadastrada de novo a cada volta
            self.unsaved = True
            if (text := error_text('gravar a galeria', e)) is not None:
                log(text)
            return
        if self.unsaved:
            log('Galeria gravada: o que estava pendente está salvo')
        self._dirty = self.unsaved = False

    @staticmethod
    def _photo_done(action, *args) -> bool:
        """Grava, copia ou apaga uma foto; falha de disco vai para o log e não interrompe o cadastro."""
        try:
            action(*args)
        except OSError as e:
            if (text := error_text('gravar a foto', e)) is not None:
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
        for identity in self.identities:
            sim = self.similarity(identity, emb)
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

    def weak(self, identity: Identity) -> bool:
        """Cadastro com poucas amostras (ex.: feito por outra câmera): pode não reconhecer a pessoa."""
        return len(identity.all_prototypes) < WEAK_PROTOTYPES

    def similarity(self, identity: Identity, emb: np.ndarray) -> float:
        """Maior semelhança com as amostras da pessoa (luz normal e pouca luz)."""
        return float(np.max(np.stack(identity.all_prototypes) @ emb))

    @staticmethod
    def _add(identity: Identity, new: list[np.ndarray], night: bool) -> None:
        """Soma amostras ao conjunto da luz em que foram vistas (cada conjunto com seu limite)."""
        if night:
            identity.night_prototypes = fit_prototypes(identity.night_prototypes + new)
        else:
            identity.prototypes = fit_prototypes(identity.prototypes + new)

    def count_recognition(self, identity: Identity) -> None:
        identity.recognitions += 1

    def note_face_light(self, identity: Identity, room: str, brightness: float) -> None:
        """Brilho do rosto num quadro bom e reconhecido, com cor, nesta câmera (base da referência)."""
        values = identity.face_light.get(room, []) + [round(float(brightness), 1)]
        identity.face_light[room] = values[-FACE_REF_KEEP:]
        self._dirty = True

    def mark_seen(self, identity: Identity, now: float, room: str) -> None:
        """Guarda quando e onde a pessoa foi reconhecida pela última vez (gravado com o resto)."""
        identity.last_seen, identity.last_room = now, room
        self._dirty = True

    def learn(self, identity: Identity, emb: np.ndarray, sim: float, learn_threshold: float,
              night: bool = False) -> bool:
        """Guarda amostra nova só quando o reconhecimento é bem seguro (evita misturar pessoas)."""
        if not learn_threshold <= sim < NEAR_DUPLICATE:
            return False
        self._add(identity, [emb], night)
        self._dirty = True
        return True

    @staticmethod
    def select_prototypes(embs: list[np.ndarray], maximum: int = VARIED_PER_CAPTURE) -> list[np.ndarray]:
        """Média + amostras variadas (ângulos diferentes), sem repetir as quase iguais."""
        chosen = [normalize(np.mean(embs, axis=0))]
        for e in embs:
            if len(chosen) >= maximum:
                break
            if float(np.max(np.stack(chosen) @ e)) < NEAR_DUPLICATE:
                chosen.append(e)
        return chosen

    # ------------------------------------------------------------- edição ---
    def apply_fixed_names(self) -> None:
        """Grava na galeria o nome da opção "Renomear IDs" (vale mesmo se a opção for tirada depois)."""
        for identity in self.identities:
            fixed = self.fixed_names.get(identity.id)
            if fixed and identity.name != fixed:
                self.rename(identity, fixed)
                log(f'{identity.id} gravado na galeria como {fixed} (opção "Renomear IDs")')

    def rename(self, identity: Identity, name: str) -> None:
        identity.name = name
        self._dirty = True
        self.save(force=True)

    def delete(self, ids: list[str]) -> None:
        """Apaga IDs (amostras e foto)."""
        targets = {i.strip().upper() for i in ids if i.strip()}
        for identity in [i for i in self.identities if i.id in targets]:
            self._photo_done(self.photos.delete, identity.id)
            self.identities.remove(identity)
            self._dirty = True
            log(f'ID apagado: {identity.id} ({self.display_name(identity)})')
        self.save(force=True)

    def name_visitor(self, identity: Identity, name: str, embs: list[np.ndarray], night: bool = False) -> Identity:
        """Dá nome a um visitante; se o nome já existe, junta o visitante a essa pessoa."""
        new = self.select_prototypes(embs) if embs else []
        existing = self.by_name(name, exclude=identity)
        if existing is None:
            identity.name = name
            self._add(identity, new, night)
            target = identity
        else:
            self._add(existing, identity.prototypes, False)
            self._add(existing, identity.night_prototypes, True)
            self._add(existing, new, night)
            if (identity.last_seen or 0) > (existing.last_seen or 0):
                existing.last_seen, existing.last_room = identity.last_seen, identity.last_room
            if (self.photos.exists(identity.id) and identity.photo_score > existing.photo_score
                    and self._photo_done(self.photos.copy, identity.id, existing.id)):
                existing.photo_score = identity.photo_score
            self._photo_done(self.photos.delete, identity.id)
            self.identities.remove(identity)
            target = existing
        self._dirty = True
        self.save(force=True)
        return target

    def enroll(self, embs: list[np.ndarray], name: str | None = None, night: bool = False) -> Identity:
        """Cadastra uma pessoa nova; se o nome já existe, as amostras vão para essa pessoa."""
        prototypes = self.select_prototypes(embs)
        identity = self.by_name(name)
        if identity is not None:
            self._add(identity, prototypes, night)
        else:
            identity = Identity(id=f'FACE-{uuid.uuid4().hex[:8].upper()}', prototypes=[], name=name)
            self._add(identity, prototypes, night)
            self.identities.append(identity)
        self._dirty = True
        self.save(force=True)
        return identity

    def add_samples(self, identity: Identity, embs: list[np.ndarray], night: bool = False) -> int:
        """Soma amostras novas a um ID (cadastro guiado), no conjunto da luz em que foram vistas.

        Devolve quantas entraram.
        """
        new = [e for e in self.select_prototypes(embs)
               if not identity.all_prototypes or self.similarity(identity, e) < NEAR_DUPLICATE]
        self._add(identity, new, night)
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
        restored = [normalize(np.asarray(e, np.float32)) for e in embs]
        restored_night = [normalize(np.asarray(e, np.float32)) for e in night_embs or []]
        old = np.stack(restored) if restored else None
        keep: list[np.ndarray] = []
        to_night: list[np.ndarray] = []
        for p in identity.prototypes:
            best = float(np.max(old @ p)) if old is not None else 1.0
            if best >= RESTORE_SAME:
                continue  # a mesma amostra que já está no backup
            (to_night if best < RESTORE_OTHER_LIGHT else keep).append(p)
        identity.prototypes = fit_prototypes(restored + keep)
        identity.night_prototypes = fit_prototypes(restored_night + identity.night_prototypes + to_night)
        self._dirty = True
        self.save(force=True)
        return sum(any(p is r for r in restored + restored_night) for p in identity.all_prototypes)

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
        found = [i for i in self.identities if self.display_name(i) == name and self.photos.exists(i.id)]
        if not found:
            return None
        return self.photos.read(max(found, key=lambda i: i.photo_score).id)
