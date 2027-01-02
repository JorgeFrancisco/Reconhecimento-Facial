"""Rostos e modelos falsos para testar o núcleo sem câmera, sem modelos e sem fotos de ninguém."""

from __future__ import annotations

import json
import os
import sys
import unittest
import zlib

import numpy as np

from facerec.liveness import Liveness

SEED = int(os.environ.get('FACEREC_SEED', '42'))  # a CI usa uma diferente a cada execução
RNG = np.random.default_rng(SEED)
_run = unittest.TestCase.run


def _seeded_run(self, result=None):
    """Cada teste começa do próprio sorteio: dá o mesmo resultado sozinho, na suíte ou em outra ordem."""
    RNG.bit_generator.state = np.random.default_rng([SEED, zlib.crc32(self.id().encode())]).bit_generator.state
    bad = len(result.failures) + len(result.errors) if result is not None else 0
    done = _run(self, result)
    if result is not None and len(result.failures) + len(result.errors) > bad:
        print(f'\nPara repetir: FACEREC_SEED={SEED} python -m unittest {self.id()}', file=sys.stderr)
    return done


unittest.TestCase.run = _seeded_run


def unit(v: np.ndarray) -> np.ndarray:
    return (v / np.linalg.norm(v)).astype(np.float32)


def random_person() -> np.ndarray:
    """Embedding de uma pessoa inventada (vetores aleatórios de 512-d são quase ortogonais)."""
    return unit(RNG.normal(size=512))


def sample_of(person: np.ndarray, noise: float = 0.03) -> np.ndarray:
    """Outro quadro da mesma pessoa: o mesmo embedding com um pouco de ruído."""
    return unit(person + RNG.normal(scale=noise, size=512))


def with_similarity(target: np.ndarray, sim: float) -> np.ndarray:
    """Embedding com semelhança exata `sim` ao vetor `target` (ex.: o protótipo de uma pessoa)."""
    other = RNG.normal(size=target.shape[0])
    other -= (other @ target) * target
    return unit(sim * target + np.sqrt(1 - sim**2) * other / np.linalg.norm(other))


class FakeFace:
    def __init__(self, x: float, y: float, side: float = 120, confidence: float = 0.95, frontal: bool = True) -> None:
        self.bbox = np.array([x, y, x + side, y + side], np.float32)
        self.confidence = confidence
        nose_x = x + side * 0.5 if frontal else x + side * 0.75
        self.landmarks = np.array(
            [[x + side * 0.3, y + side * 0.4], [x + side * 0.7, y + side * 0.4], [nose_x, y + side * 0.6],
             [x + side * 0.35, y + side * 0.8], [x + side * 0.65, y + side * 0.8]],
            np.float32,
        )


class FakeDetector:
    def __init__(self) -> None:
        self.faces: list[FakeFace] = []

    def detect(self, _frame):
        return list(self.faces)


class FakeRecognizer:
    """Devolve, para cada rosto, o embedding combinado no teste (pela posição x do rosto)."""

    def __init__(self) -> None:
        self.embeddings: dict[float, np.ndarray] = {}
        self.norm = 20.0  # tamanho do vetor: ~22 num rosto nítido, ~12 num borrado

    def get_embedding(self, _frame, landmarks):
        x = float(landmarks[0][0])
        return self.norm * min(self.embeddings.items(), key=lambda kv: abs(kv[0] - x))[1][None]


class FakeQuality:
    def is_child(self, _frame, _face):
        return False

    def __init__(self, learn_ok: bool = True) -> None:
        self.learn_ok = learn_ok
        self.learn_checks = 0
        self.mask = 0.0  # probabilidade de rosto coberto devolvida pelo FaceAttribNet falso
        self.pose = (0.0, 0.0)  # (vertical, lateral) da cabeça, em graus
        self.face_q = 0.5  # nota de qualidade (eDifFIQA) de todo rosto

    def covered(self, _frame, _face):
        return self.mask

    def photo_score(self, _frame, _face, _current):
        return 0.0, ''

    def face_quality(self, _frame, _face):
        return self.face_q

    def angles(self, _frame, _face):
        return self.pose

    def learn_check(self, _frame, _face, _min_quality=0.35):
        self.learn_checks += 1
        return (True, '') if self.learn_ok else (False, 'qualidade 0.30')


class FakeLiveness(Liveness):
    """As regras de verdade, com a nota combinada no teste no lugar do modelo."""

    def __init__(self) -> None:
        super().__init__()
        self.alive: float | None = 0.95  # None: modelo ainda carregando
        self.alive_at: dict[float, float] = {}  # idem, só para o rosto nesta posição x

    def score(self, _frame, face):
        return self.alive_at.get(float(face.bbox[0]), self.alive)


def open_gallery(directory):
    """A galeria de uma pasta, como o App a abre."""
    from facerec.gallery import Gallery, PeopleStore
    store = PeopleStore(directory / 'gallery.json')
    return Gallery(store, store.photos)


def on_disk(path) -> list[dict]:
    """As pessoas gravadas no disco, com o banco e as pastas ao lado de `path` (onde ficava o arquivo único)."""
    from facerec.gallery import PeopleStore
    return json.loads(PeopleStore(path).bundle())['items']


def taken(engine) -> list[dict]:
    """Os resumos das passagens terminadas desde a última vez."""
    passages, engine.passages = engine.passages, []
    return passages


def passage(at: float, room: str, result: str, *people: tuple, seconds: float = 4, **columns) -> dict:
    """Uma passagem para o banco; cada pessoa é (nome, ID, semelhança, reconhecida)."""
    return {'at': at, 'room': room, 'ended': at + seconds, 'result': result, 'side': 40, **columns,
            'people': [dict(zip(('name', 'person_id', 'similarity', 'recognized'), person)) for person in people]}
