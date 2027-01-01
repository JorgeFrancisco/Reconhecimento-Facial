"""Reconhece o lugar pelos contornos, quando a luz mudou demais para os pontos de `view.py`.

Ao apagar a luz, ou quando a câmera passa para o infravermelho, o brilho de tudo muda, e os pontos deixam de combinar. Os contornos
dos móveis e das paredes continuam onde estavam: aqui vale só a direção deles, não o brilho nem qual lado é o mais claro.
A imagem é dividida em partes, e cada uma diz quanto andou: uma pessoa ou um móvel que mudou de lugar estraga só a parte dele.

O desenho dos contornos mostra o ambiente, então fica só na memória: nunca vai para o disco.
"""

from __future__ import annotations

import functools

import cv2
import numpy as np

from .view import SIZE, Shift

WIDTH, HEIGHT = 320, 180
SCALE = SIZE[0] / WIDTH  # as medidas saem em px de SIZE, como as de `view.measure`
PARTS = 4  # por lado
REACH = 40  # px (de WIDTH) procurados para cada lado
MIN_OUTLINE = 60  # px de contorno para uma parte opinar
MIN_PEAK = 4.0  # quanto o melhor lugar se destaca dos outros (desvios-padrão)
SAME_MOVE = 4.0  # px (de SIZE) entre partes que andaram juntas
# O logotipo e o relógio da câmera ficam parados num giro, e ocupam até 3 partes
MIN_AGREE = 6


@functools.lru_cache(maxsize=1)
def _contrast():
    return cv2.createCLAHE(3, (8, 8))


class Outline:
    """Os contornos de uma imagem: a direção de cada um, com o dobro do ângulo (o lado claro e o escuro dão o mesmo valor)."""

    def __init__(self, frame: np.ndarray) -> None:
        gray = cv2.cvtColor(cv2.resize(frame, (WIDTH, HEIGHT), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        smooth = cv2.GaussianBlur(_contrast().apply(gray), (0, 0), 1.2).astype(np.float32)
        x, y = cv2.Sobel(smooth, cv2.CV_32F, 1, 0), cv2.Sobel(smooth, cv2.CV_32F, 0, 1)
        power = x * x + y * y
        size = np.sqrt(power)
        self.seen = size > np.maximum(1.3 * cv2.blur(size, (25, 25)), 8)
        safe = np.where(self.seen, power, 1)
        self.lines = np.dstack([(x * x - y * y) / safe * self.seen, 2 * x * y / safe * self.seen]).astype(np.float32)


def outline_shift(before: Outline, now: Outline) -> Shift | None:
    """Quanto a imagem andou; None se as partes não concordam (outro lugar, imagem tapada ou sem contornos)."""
    around = cv2.copyMakeBorder(now.lines, REACH, REACH, REACH, REACH, cv2.BORDER_CONSTANT)
    wide, high, moves = WIDTH // PARTS, HEIGHT // PARTS, []
    for top in range(0, HEIGHT, high):
        for left in range(0, WIDTH, wide):
            part = np.s_[top:top + high, left:left + wide]
            if np.count_nonzero(before.seen[part]) < MIN_OUTLINE:
                continue
            near = around[top:top + high + 2 * REACH, left:left + wide + 2 * REACH]
            match = cv2.GaussianBlur(cv2.matchTemplate(near, before.lines[part], cv2.TM_CCORR), (0, 0), 0.8)
            _low, best, _where, (x, y) = cv2.minMaxLoc(match)
            if best - float(match.mean()) >= MIN_PEAK * float(match.std()):
                moves.append(((x - REACH) * SCALE, (y - REACH) * SCALE))
    if len(moves) < MIN_AGREE:
        return None
    found = np.array(moves)
    together = np.hypot(*(found[:, None] - found[None]).transpose(2, 0, 1)) <= SAME_MOVE
    group = together[int(together.sum(axis=1).argmax())]
    return Shift(np.median(found[group], axis=0), int(group.sum())) if group.sum() >= MIN_AGREE else None
