"""Objetos que o detector do quadro inteiro confunde com um rosto (ex.: o laço de uma árvore de Natal).

O recorte do stream principal quase nunca acha rosto neles, e eles não saem do lugar. Sem isto, o objeto
contava como uma segunda pessoa na imagem, e o *Juntar amostras* recusava os rostos bons de quem estava sozinho.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .vision.dual import iou

OBJECT_AFTER = 20  # recortes sem rosto no mesmo lugar para ser um objeto (~4 s)
MAX_MISSES = 2 * OBJECT_AFTER
HIT_WORTH = 5  # um rosto achado ali desconta tantos recortes sem rosto (alguém de perfil é achado às vezes)
SPOT_MEMORY = 120.0  # s sem detecção ali para esquecer o lugar
SAME_SPOT_IOU = 0.3


@dataclass
class _Spot:
    box: Any
    misses: int
    seen: float


class FalseFaces:
    def __init__(self) -> None:
        self.spots: list[_Spot] = []

    def _at(self, box, now: float) -> _Spot | None:
        self.spots = [s for s in self.spots if now - s.seen < SPOT_MEMORY]
        return max((s for s in self.spots if iou(s.box, box) >= SAME_SPOT_IOU), key=lambda s: iou(s.box, box), default=None)

    def missed(self, box, now: float) -> None:
        """O recorte do principal não achou rosto aqui."""
        spot = self._at(box, now)
        if spot is None:
            self.spots.append(_Spot(box, 1, now))
            return
        spot.box, spot.misses, spot.seen = box, min(spot.misses + 1, MAX_MISSES), now

    def found(self, box, now: float, sure: bool) -> None:
        """O recorte achou um rosto aqui. `sure`: rosto bom ou de alguém reconhecido (é mesmo uma pessoa)."""
        spot = self._at(box, now)
        if spot is not None:
            spot.misses = 0 if sure else max(spot.misses - HIT_WORTH, 0)

    def is_object(self, box, now: float) -> bool:
        spot = self._at(box, now)
        return spot is not None and spot.misses >= OBJECT_AFTER

    def clear(self) -> None:
        self.spots = []
