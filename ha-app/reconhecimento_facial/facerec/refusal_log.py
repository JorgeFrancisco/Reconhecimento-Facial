"""Registro das recusas da pessoa confirmada, para achar a causa (luz, ângulo, distância, movimento, fundo).

Só registro: nada aqui muda a decisão, nem um erro ao medir. Não guarda imagem.
"""

from __future__ import annotations

import numpy as np

from .i18n import t
from .liveness import Liveness
from .log import error_text, log, record
from .records import REFUSALS
from .vision.light import face_brightness
from .vision.quality import QualityModels, face_side

WINDOW = 60.0  # s
MAX_LINES = 30  # por câmera a cada WINDOW: as medidas extras custam, e o resto continua no total do minuto


class RefusalLog:
    """Uma linha por quadro recusado, com o que se mede do rosto naquele quadro."""

    def __init__(self, quality: QualityModels, liveness: Liveness, room: str, slug: str = '') -> None:
        self.quality, self.liveness, self.room, self.slug = quality, liveness, room, slug or room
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
                live = self.liveness.score(frame, face)
            x, y, bright = (x1 + x2) / 2 / width, (y1 + y2) / 2 / height, face_brightness(frame, face)
            line = (f'[{self.room}] Não confirmou: {reason} | semelhança {sim:.2f}, rosto de verdade {"-" if live is None else f"{live:.0%}"}, '
                    f'rosto {face_side(face):.0f} px em {x:.0%} x {y:.0%}, ângulo lateral {yaw:.0f}° vertical {pitch:.0f}°, brilho {bright:.0f}')
            record(REFUSALS, self.slug, line, [{
                'reason': reason, 'similarity': round(float(sim), 2), 'live': None if live is None else round(float(live), 2), 'side': round(face_side(face)),
                'x': round(x, 2), 'y': round(y, 2), 'yaw': round(float(yaw)), 'pitch': round(float(pitch)), 'brightness': round(float(bright))}])
        except Exception as e:  # noqa: BLE001 - é só registro: a confirmação e a presença seguem
            if (text := error_text(t('registrar a recusa {room}', room=self.room), e)) is not None:
                log(text)
