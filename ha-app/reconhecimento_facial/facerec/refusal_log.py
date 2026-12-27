"""Registro das recusas da pessoa confirmada, para achar a causa (luz, ângulo, distância, movimento, fundo).

Só registro: nada aqui muda a decisão, nem um erro ao medir. Não guarda imagem.
"""

from __future__ import annotations

import numpy as np

from .log import error_text, log
from .vision.light import face_brightness
from .vision.quality import QualityModels, face_side

WINDOW = 60.0  # s
MAX_LINES = 30  # por câmera a cada WINDOW: as medidas extras custam, e o resto continua no total do minuto


class RefusalLog:
    """Uma linha por quadro recusado, com o que se mede do rosto naquele quadro."""

    def __init__(self, quality: QualityModels, room: str) -> None:
        self.quality, self.room = quality, room
        self._start, self._lines = float('-inf'), 0

    def write(self, frame: np.ndarray, face, reason: str, sim: float, now: float, live: float | None = None) -> None:
        """`live`: a prova de vida, se a decisão já mediu; senão, é medida aqui."""
        if not 0 <= now - self._start < WINDOW:
            self._start, self._lines = now, 0
        if self._lines >= MAX_LINES:
            return
        self._lines += 1
        try:
            height, width = frame.shape[:2]
            x1, y1, x2, y2 = (float(v) for v in face.bbox[:4])
            pitch, yaw = self.quality.angles(frame, face)
            if live is None:
                live = self.quality.live(frame, face)
            log(f'[{self.room}] Não confirmou: {reason} | semelhança {sim:.2f}, '
                f'rosto de verdade {"-" if live is None else f"{live:.0%}"}, '
                f'rosto {face_side(face):.0f} px em {(x1 + x2) / 2 / width:.0%} x {(y1 + y2) / 2 / height:.0%}, '
                f'ângulo lateral {yaw:.0f}° vertical {pitch:.0f}°, brilho {face_brightness(frame, face):.0f}')
        except Exception as e:  # noqa: BLE001 - é só registro: a confirmação e a presença seguem
            if (text := error_text(f'registrar a recusa {self.room}', e)) is not None:
                log(text)
