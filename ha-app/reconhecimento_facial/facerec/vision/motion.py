"""Movimento e estabilidade da luz, medidos numa miniatura do quadro (custo quase zero).

- Movimento liga o modo rápido (detecção em todo quadro) por alguns segundos.
- Logo depois de a luz acender ou apagar, a câmera ainda está ajustando a exposição:
  nesse intervalo nenhuma foto é trocada (evita foto estourada ou escura).
"""

from __future__ import annotations

import cv2
import numpy as np

EXPOSURE_WINDOW = 4.0  # s observados para decidir se a luz mudou
BRIGHTNESS_JUMP = 12  # variação de brilho médio que conta como luz mudando
PIXEL_CHANGE = 25  # diferença de um pixel que conta como mudança


class MotionGate:
    def __init__(self, sensitivity: float) -> None:
        self.sensitivity = sensitivity
        self.previous: np.ndarray | None = None
        self.brightness: list[tuple[float, float]] = []
        self.stable_from = 0.0
        self.motion = 0.0  # quanto a imagem mudou no último quadro
        self.max_motion = 0.0  # maior movimento desde a última estatística (para calibrar)

    def update(self, frame: np.ndarray, now: float) -> tuple[bool, bool]:
        """Devolve (houve movimento, exposição estável)."""
        mini = cv2.GaussianBlur(cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (160, 90)), (5, 5), 0)
        mini[:8, :] = 0  # ignora a faixa de cima, onde a câmera escreve o relógio
        self.brightness = [(t, b) for t, b in self.brightness if now - t < EXPOSURE_WINDOW]
        self.brightness.append((now, float(mini[8:].mean())))
        values = [b for _, b in self.brightness]
        if max(values) - min(values) > BRIGHTNESS_JUMP:
            self.stable_from = now + EXPOSURE_WINDOW
        motion = 1.0 if self.previous is None else float((cv2.absdiff(mini, self.previous) > PIXEL_CHANGE).mean())
        self.previous, self.motion = mini, motion
        self.max_motion = max(self.max_motion, motion)
        return motion > self.sensitivity, now >= self.stable_from
