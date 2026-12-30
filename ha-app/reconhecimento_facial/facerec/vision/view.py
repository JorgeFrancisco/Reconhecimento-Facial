"""Diz se a câmera continua apontada para o mesmo lugar, comparando pontos da imagem.

A posição que a iM4 informa pelo ONVIF é fixa (30/12/2026): só a imagem mostra que ela girou. Medido no mesmo dia, em
1.344 comparações com giros simulados a partir de 1% da largura: nenhuma resposta errada; com 60% da imagem
tapada, parte delas foi "não sei".

A imagem de referência nunca é guardada: só os pontos (posição e 32 bytes que descrevem a volta de cada um).
"""

from __future__ import annotations

import base64
import functools
from dataclasses import dataclass

import cv2
import numpy as np

SAME, MOVED, UNSURE = 'mesma', 'girou', 'não sei'
SIZE = (640, 360)  # a comparação usa sempre este tamanho
MAX_POINTS = 1000
RATIO = 0.8  # o melhor par de um ponto precisa ser tão mais parecido que o segundo
MIN_POINTS = 12  # pontos que concordam com o mesmo movimento
MAX_SHIFT = 5.0  # px (de 640) que a imagem pode andar e ainda ser a mesma
# O logotipo e o relógio que a câmera escreve ficam no lugar quando ela gira. Eles ocupam até 3 das 16 partes da
# imagem: para ser a mesma, os pontos que não andaram precisam estar em mais partes que isso.
PARTS = 4
MIN_PARTS = 5


@functools.lru_cache(maxsize=1)
def _tools():
    return cv2.createCLAHE(3, (8, 8)), cv2.ORB.create(MAX_POINTS, fastThreshold=7), cv2.BFMatcher(cv2.NORM_HAMMING)


@dataclass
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
        return compare(self, self) == SAME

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


def compare(before: View, now: View) -> str:
    if min(len(before.points), len(now.points)) < MIN_POINTS:
        return UNSURE
    pairs = [p[0] for p in _tools()[2].knnMatch(before.marks, now.marks, k=2)
             if len(p) == 2 and p[0].distance < RATIO * p[1].distance]
    if len(pairs) < MIN_POINTS:
        return UNSURE
    a = before.points[[p.queryIdx for p in pairs]]
    b = now.points[[p.trainIdx for p in pairs]]
    move, agree = cv2.estimateAffinePartial2D(a, b, method=cv2.RANSAC, ransacReprojThreshold=4)
    if move is None or int(agree.sum()) < MIN_POINTS or not 0.8 < np.hypot(move[0, 0], move[1, 0]) < 1.25:
        return UNSURE
    center = np.array([SIZE[0] / 2, SIZE[1] / 2, 1.0])
    if np.hypot(*(move @ center - center[:2])) > MAX_SHIFT:
        return MOVED
    kept = (a[agree.ravel() == 1] / np.array(SIZE) * PARTS).astype(int)
    return SAME if len({tuple(p) for p in kept.tolist()}) >= MIN_PARTS else UNSURE
