"""Acompanhamento de rostos entre quadros (uma trilha por rosto).

A trilha junta os últimos quadros da mesma pessoa: a média deles cancela o ruído de um
quadro ruim, os nítidos pesam mais (quem passa andando tem poucos), e o nome reconhecido continua valendo por alguns segundos em quadros ruins.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from .gallery import normalize
from .passages import PassageLog
from .second_opinion import Doubt
from .still_photo import StillPhoto

TRACK_VALIDITY = 2.0  # s sem ver o rosto até a trilha ser considerada outra pessoa
# Pessoa já reconhecida que ficou parada de perfil: depois de tantas leituras seguidas sem certeza, a mesma imagem só
# é reconhecida de novo a cada RETRY_STILL s. Quem ainda não tem nome, se mexe ou vira o rosto nunca espera.
MISSES_TO_WAIT = 8
RETRY_STILL = 1.0
STILL_SHIFT = 0.12  # quanto um ponto do rosto pode andar (fração do lado do rosto) e ele ainda contar como parado
TRACK_FORGET = 5.0  # s sem ver o rosto até a trilha ser descartada
FRAMES_AVERAGE = 8  # últimos quadros usados na média do reconhecimento
# Peso do quadro na média do reconhecimento: o tamanho do vetor que o modelo (ArcFace MNET) devolve, antes de
# normalizar, cai com o borrão (mediana de 22 num rosto nítido e de 15 num muito borrado). Medido em 27/12/2026
# com 9.777 fotos e borrão simulado: com um quadro nítido em sete, reconhecer a pessoa subiu de 40% para 72%.
BLURRED_NORM = 10.0  # daqui para baixo, o quadro só tem o peso mínimo
MIN_SHARPNESS = 0.3
SHARP_SECONDS = 3.0  # s em que o quadro nítido pesa mais que o atual (depois, pode já ser outra pessoa no lugar)
# Rosto bom (de frente, nítido) muito diferente da média da trilha é OUTRA pessoa no mesmo
# lugar (ex.: duas pessoas se cruzando). A mesma pessoa, de frente, fica bem acima disso.
MIN_SIM_SAME_TRACK = 0.3
MAX_SAMPLES = 60  # amostras de pessoa nova guardadas (em memória) por trilha
# números de trilha únicos entre todas as câmeras (o cadastro compartilhado guarda esses números)
_TRACK_IDS = itertools.count(1)


@dataclass
class Track:
    id: int
    box: tuple[float, float, float, float]
    seen: float
    created: float
    name: str | None = None  # nome reconhecido (herdado por alguns segundos em quadros ruins)
    named_at: float = 0.0
    embs: list = field(default_factory=list)  # últimos quadros (média do reconhecimento)
    emb_marks: list = field(default_factory=list)  # (peso pela nitidez, hora) de cada um deles, na mesma ordem
    good_embs: list = field(default_factory=list)  # últimos quadros bons (média do aprendizado)
    # por que o último rosto bom não vale como amostra ('' se vale): foto ou tela, perto demais...
    not_live: str = ''
    good_brights: list = field(default_factory=list)  # brilho do rosto nesses quadros bons
    samples: list = field(default_factory=list)  # amostras de pessoa nova (desconhecida)
    sample_qualities: list = field(default_factory=list)  # qualidade (eDifFIQA) de cada amostra, na mesma ordem
    learned_at: float = 0.0
    in_calm: bool = False  # apareceu com a imagem parada: não soma com outras passagens para a oferta de cadastro
    from_nowhere: bool = False  # apareceu com o ambiente vazio e a imagem parada: quase sempre um rosto falso
    photo: bytes | None = None  # melhor rosto da pessoa nova nesta trilha
    photo_score: float = 0.0
    passage: PassageLog = field(default_factory=PassageLog)  # o que aconteceu nesta trilha (histórico)
    angle_at: float = 0.0  # última medida do ângulo da cabeça (só registro)
    quality_at: float = 0.0  # última nota de qualidade do rosto (registro da luz no rosto)
    ignored: bool = False  # rosto sempre ruim e sem semelhança com ninguém (ex.: um bicho): fica de fora
    checked_at: float = 0.0  # última vez que o rosto ignorado foi reconhecido de novo, para conferir
    checked_box: tuple | None = None  # onde ele estava nessa vez
    ignored_box: tuple | None = None  # onde ele estava ao passar a ser ignorado
    # última conferência que reconheceu a pessoa com certeza (0 = a última não reconheceu)
    confirmed_at: float = 0.0
    confirmed_id: str | None = None  # ID reconhecido nessa conferência
    confirmed_sim: float = 0.0
    misses: int = 0  # leituras seguidas que não reconheceram a pessoa com certeza
    tried_at: float = 0.0  # última leitura, os pontos do rosto nela e o que ela mostrou (FaceView)
    tried_points: np.ndarray | None = None
    tried_view: Any = None
    # só registro (nitidez e velocidade de cada quadro): onde e quando o rosto foi lido pela última vez
    read_center: tuple[float, float] | None = None
    read_at: float = 0.0
    still_photo: StillPhoto = field(default_factory=StillPhoto)  # parece uma foto parada (ver still_photo.py)
    doubt: Doubt = field(default_factory=Doubt)  # perguntas ao segundo modelo (ver second_opinion.py)

    def tried(self, face, view, now: float) -> None:
        """Guarda a leitura deste quadro, para saber se o próximo é a mesma imagem."""
        self.misses = 0 if self.confirmed_at else self.misses + 1
        self.tried_at, self.tried_view = now, view
        self.tried_points = np.array(face.landmarks, dtype=np.float32)

    def forget_identity(self, identity_id: str, name: str | None, person: str | None) -> None:
        """O ID foi apagado. `name`: nome que sai com ele (None: outro ID tem o mesmo); `person`: quem era de fato."""
        if self.confirmed_id == identity_id:
            self.confirmed_at, self.confirmed_id, self.confirmed_sim = 0.0, None, 0.0
            self.tried_points = self.tried_view = None  # a próxima leitura é feita de novo
        if name is None:
            return
        if self.name == name:
            self.name = person
            self.clear_samples()
        self.passage.forget(name, person)

    def speed(self, face, now: float) -> float | None:
        """Quantos rostos de largura ele andou por segundo desde a última leitura (None: é a primeira)."""
        x1, y1, x2, y2 = box_of(face)
        center, before, elapsed = ((x1 + x2) / 2, (y1 + y2) / 2), self.read_center, now - self.read_at
        self.read_center, self.read_at = center, now
        if before is None or elapsed <= 0:
            return None
        return float(np.hypot(center[0] - before[0], center[1] - before[1]) / max(x2 - x1, 1.0) / elapsed)

    def still(self, face) -> bool:
        """O rosto está no mesmo lugar, tamanho e ângulo da última leitura."""
        if self.tried_points is None:
            return False
        x1, y1, x2, y2 = box_of(face)
        shift = np.abs(np.asarray(face.landmarks) - self.tried_points).max()
        return bool(shift <= STILL_SHIFT * max(x2 - x1, y2 - y1))

    def add_sample(self, emb: np.ndarray, quality: float) -> None:
        """Amostra de pessoa nova, com a qualidade do rosto (só as boas entram no cadastro)."""
        self.samples = (self.samples + [emb])[-MAX_SAMPLES:]
        self.sample_qualities = (self.sample_qualities + [quality])[-MAX_SAMPLES:]

    def clear_samples(self) -> None:
        self.samples, self.sample_qualities = [], []

    def add_embedding(self, emb: np.ndarray, good: bool, brightness: float | None = None,
                      norm: float = 0.0, now: float = 0.0) -> None:
        self.embs = (self.embs + [emb])[-FRAMES_AVERAGE:]
        weight = max(norm - BLURRED_NORM, MIN_SHARPNESS) ** 3
        self.emb_marks = (self.emb_marks + [(weight, now)])[-FRAMES_AVERAGE:]
        if good:
            self.good_embs = (self.good_embs + [emb])[-FRAMES_AVERAGE:]
            if brightness is not None:
                self.good_brights = (self.good_brights + [brightness])[-FRAMES_AVERAGE:]

    def forget_good(self) -> None:
        """Foto ou tela nesta trilha: a média do aprendizado recomeça do zero."""
        self.good_embs, self.good_brights = [], []

    def mean_embedding(self) -> np.ndarray | None:
        return normalize(np.mean(self.embs, axis=0)) if self.embs else None

    def recognition_embedding(self) -> np.ndarray | None:
        """Média dos últimos quadros em que os nítidos pesam mais: é com ela que se dá o nome.

        Um quadro nítido antigo pesa no máximo como o atual: senão, quem tomasse o lugar da pessoa com o
        rosto borrado continuaria com o nome dela enquanto esse quadro estivesse na média.
        """
        if not self.embs:
            return None
        current, now = self.emb_marks[-1]
        weights = [w if now - at <= SHARP_SECONDS else min(w, current) for w, at in self.emb_marks]
        return normalize(np.average(self.embs, axis=0, weights=weights))

    def mean_good_embedding(self) -> np.ndarray | None:
        return normalize(np.mean(self.good_embs, axis=0)) if self.good_embs else None


def box_of(face) -> tuple[float, float, float, float]:
    x1, y1, x2, y2 = (float(v) for v in face.bbox[:4])
    return x1, y1, x2, y2


def same_place(a, b) -> bool:
    """Mesmo rosto em quadros seguidos: caixas que se sobrepõem ou centros próximos."""
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix = max(0.0, min(ax2, bx2) - max(ax1, bx1))
    iy = max(0.0, min(ay2, by2) - max(ay1, by1))
    inter = ix * iy
    union = (ax2 - ax1) * (ay2 - ay1) + (bx2 - bx1) * (by2 - by1) - inter
    if union > 0 and inter / union >= 0.2:
        return True
    return _center_distance(a, b) < 1.2 * max(ax2 - ax1, ay2 - ay1, bx2 - bx1, by2 - by1)


def _center_distance(a, b) -> float:
    return float(np.hypot((a[0] + a[2] - b[0] - b[2]) / 2, (a[1] + a[3] - b[1] - b[3]) / 2))


class Tracker:
    def __init__(self) -> None:
        self.tracks: list[Track] = []
        self._used: set[int] = set()
        self.miss = ''  # por que a última busca de trilha reconhecida não achou (para o log)

    def begin_frame(self, now: float) -> list[Track]:
        """Descarta as trilhas que saíram de vista e as devolve (viram passagens no histórico)."""
        gone = [t for t in self.tracks if now - t.seen >= TRACK_FORGET]
        self.tracks = [t for t in self.tracks if now - t.seen < TRACK_FORGET]
        self._used = set()
        return gone

    def ignored_at(self, face, now: float) -> Track | None:
        """Trilha ignorada no lugar deste rosto, se houver (sem calcular o reconhecimento)."""
        box = box_of(face)
        return next((t for t in self.tracks if t.ignored and t.id not in self._used
                     and now - t.seen < TRACK_VALIDITY and same_place(t.box, box)), None)

    def confirmed_at(self, face, now: float, recheck: float) -> Track | None:
        """Trilha reconhecida com certeza há menos de `recheck` s no lugar deste rosto, se houver.

        Só vale com uma trilha só por perto e rosto de tamanho parecido: outra pessoa passando
        na frente (mais perto ou mais longe da câmera) é reconhecida na hora.
        """
        box = box_of(face)
        nearby = [t for t in self.tracks if t.id not in self._used and now - t.seen < TRACK_VALIDITY
                  and same_place(t.box, box)]
        if len(nearby) != 1:
            self.miss = 'sem_trilha' if not nearby else 'varias_trilhas'
            return None
        track = nearby[0]
        if not track.confirmed_at:
            self.miss = 'nao_confirmada'
            return None
        if now - track.confirmed_at >= recheck:
            self.miss = 'conferir_de_novo'
            return None
        side, track_side = box[2] - box[0], track.box[2] - track.box[0]
        if not 0.75 <= side / max(track_side, 1.0) <= 1.33:
            self.miss = 'tamanho'
            return None
        return track

    def waiting_at(self, face, now: float) -> Track | None:
        """Trilha de quem já foi reconhecido e está parado, com as últimas leituras sem certeza: ler a mesma
        imagem de novo agora daria o mesmo resultado (ver MISSES_TO_WAIT). None: reconhecer já."""
        box = box_of(face)
        nearby = [t for t in self.tracks if t.id not in self._used and now - t.seen < TRACK_VALIDITY
                  and same_place(t.box, box)]
        if len(nearby) != 1:
            return None
        track = nearby[0]
        wait = (track.name and not track.confirmed_at and track.misses >= MISSES_TO_WAIT
                and now - track.tried_at < RETRY_STILL and track.still(face))
        return track if wait else None

    def near(self, face, now: float) -> Track | None:
        """Trilha válida mais perto deste rosto, pela posição (sem olhar o reconhecimento)."""
        box = box_of(face)
        nearby = [t for t in self.tracks if t.id not in self._used and now - t.seen < TRACK_VALIDITY
                  and same_place(t.box, box)]
        return min(nearby, key=lambda t: _center_distance(t.box, box), default=None)

    def touch(self, track: Track, face, now: float) -> None:
        """O rosto da trilha foi visto de novo neste quadro (sem reconhecimento)."""
        track.box, track.seen = box_of(face), now
        self._used.add(track.id)

    def assign(self, face, emb: np.ndarray, reliable: bool, now: float) -> Track:
        """Trilha deste rosto: a do mesmo lugar ou uma nova.

        Com rosto confiável (de frente, nítido), a trilha também precisa ser parecida com o
        rosto; senão é outra pessoa que passou pelo mesmo lugar e ganha trilha nova (não herda
        o nome de quem estava ali). Com rosto ruim, vale só a posição, como antes.
        """
        box = box_of(face)
        nearby = [
            t for t in self.tracks
            if t.id not in self._used and now - t.seen < TRACK_VALIDITY and same_place(t.box, box)
        ]
        track, unlike = None, None
        if nearby and reliable:
            scored = [(float(t.mean_embedding() @ emb), t) for t in nearby if t.embs]
            best = max(scored, key=lambda s: s[0], default=None)
            if best is not None and best[0] >= MIN_SIM_SAME_TRACK:
                track = best[1]
            elif best is not None:
                unlike = best[0]
        elif nearby:
            track = min(nearby, key=lambda t: _center_distance(t.box, box))
        if track is None:
            track = Track(id=next(_TRACK_IDS), box=box, seen=now, created=now)
            track.passage.started = self._why_new(box, unlike, now)
            self.tracks.append(track)
        track.box, track.seen = box, now
        self._used.add(track.id)
        return track

    def _why_new(self, box, unlike: float | None, now: float) -> str:
        """Por que este rosto não continuou uma trilha aberta (só registro: mostra por que uma passagem se divide)."""
        if unlike is not None:
            return f'diferente do rosto que estava ali (semelhança {unlike:.2f})'
        free = [t for t in self.tracks if t.id not in self._used and not t.ignored]
        if not free:
            return 'nenhum outro rosto há pouco'
        last = max(free, key=lambda t: t.seen)
        away = _center_distance(last.box, box) / max(box[2] - box[0], 1.0)
        return f'longe do último rosto ({away:.1f} rostos, {now - last.seen:.1f} s depois)'
