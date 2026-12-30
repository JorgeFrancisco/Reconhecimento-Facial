"""Diz se a câmera continua apontada para o mesmo lugar, comparando pontos da imagem.

A posição que a iM4 informa pelo ONVIF é fixa (30/12/2026): só a imagem mostra que ela girou. Medido no mesmo dia, em
1.344 comparações com giros simulados a partir de 1% da largura: nenhuma resposta errada; com 60% da imagem
tapada, parte delas foi "não sei". Com a luz mudando durante a tarde, sobravam 17 pontos em comum e a medida errava até 8 px
sem a câmera girar: por isso poucos pontos, ou pontos num canto só, não dizem nada.

A imagem de referência nunca é guardada: só os pontos (posição e 32 bytes que descrevem a volta de cada um).
"""

from __future__ import annotations

import base64
import functools
from dataclasses import dataclass

import cv2
import numpy as np

SIZE = (640, 360)  # a comparação usa sempre este tamanho
MAX_POINTS = 1000
RATIO = 0.8  # o melhor par de um ponto precisa ser tão mais parecido que o segundo
MIN_POINTS = 25  # pontos que concordam com o mesmo movimento
# O logotipo e o relógio que a câmera escreve ficam no lugar quando ela gira. Eles ocupam até 3 das 16 partes da
# imagem: os pontos que concordam precisam estar em mais partes que isso. Espalhados, eles também medem melhor.
PARTS = 4
MIN_PARTS = 5
STILL = 3.0  # px: um ponto que andou até isso ficou no lugar


@functools.lru_cache(maxsize=1)
def _tools():
    return cv2.createCLAHE(3, (8, 8)), cv2.ORB.create(MAX_POINTS, fastThreshold=7), cv2.BFMatcher(cv2.NORM_HAMMING)


@dataclass(eq=False)  # cada vista só é igual a ela mesma: comparar os pontos com == dá erro
class View:
    """Os pontos de uma imagem."""

    points: np.ndarray  # (n, 2)
    marks: np.ndarray  # (n, 32)

    @classmethod
    def of(cls, frame: np.ndarray) -> View:
        contrast, finder, _matcher = _tools()
        gray = cv2.cvtColor(cv2.resize(frame, SIZE, interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        points, marks = finder.detectAndCompute(contrast.apply(gray), None)
        if marks is None:
            return cls(np.zeros((0, 2), np.float32), np.zeros((0, 32), np.uint8))
        return cls(np.array([p.pt for p in points], np.float32), marks)

    @property
    def usable(self) -> bool:
        """Dá para reconhecer este lugar depois (uma imagem lisa ou escura demais não tem pontos)."""
        return measure(self, self) is not None

    def to_json(self) -> dict:
        return {'points': base64.b64encode(self.points.astype('<f4').tobytes()).decode(),
                'marks': base64.b64encode(self.marks.tobytes()).decode()}

    @classmethod
    def from_json(cls, raw: dict) -> View:
        """ValueError, KeyError ou TypeError se o conteúdo não serve."""
        points = np.frombuffer(base64.b64decode(raw['points']), '<f4').reshape(-1, 2).astype(np.float32)
        marks = np.frombuffer(base64.b64decode(raw['marks']), np.uint8).reshape(-1, 32)
        if len(points) != len(marks) or not np.isfinite(points).all():
            raise ValueError('pontos da imagem incompletos')
        return cls(points, marks)


@dataclass(eq=False)
class Shift:
    """Quanto a imagem andou entre duas vistas do mesmo lugar."""

    move: np.ndarray  # (x, y) do centro, em px de SIZE
    points: int  # quantos pontos concordam


def measure(before: View, now: View) -> Shift | None:
    """None se não dá para saber: outro lugar, imagem tapada, escura ou com luz muito diferente."""
    if min(len(before.points), len(now.points)) < MIN_POINTS:
        return None
    pairs = [p[0] for p in _tools()[2].knnMatch(before.marks, now.marks, k=2)
             if len(p) == 2 and p[0].distance < RATIO * p[1].distance]
    if len(pairs) < MIN_POINTS:
        return None
    a = before.points[[p.queryIdx for p in pairs]]
    b = now.points[[p.trainIdx for p in pairs]]
    # Um giro move a imagem inteira. Pontos parados em várias partes provam que a câmera não girou, mesmo que a maioria
    # tenha andado junto: uma cadeira, uma coberta ou um monitor têm mais pontos que uma parede.
    still = np.hypot(*(b - a).T) <= STILL
    if _spread(a[still]):
        return Shift(np.median((b - a)[still], axis=0), int(still.sum()))
    move, agree = cv2.estimateAffinePartial2D(a, b, method=cv2.RANSAC, ransacReprojThreshold=4)
    if move is None or not 0.8 < np.hypot(move[0, 0], move[1, 0]) < 1.25 or not _spread(a[agree.ravel() == 1]):
        return None
    center = np.array([SIZE[0] / 2, SIZE[1] / 2, 1.0])
    return Shift(move @ center - center[:2], int(agree.sum()))


def _spread(points: np.ndarray) -> bool:
    """Os pontos são bastantes e estão em várias partes da imagem."""
    parts = (points / np.array(SIZE) * PARTS).astype(int)
    return len(points) >= MIN_POINTS and len({tuple(p) for p in parts.tolist()}) >= MIN_PARTS
