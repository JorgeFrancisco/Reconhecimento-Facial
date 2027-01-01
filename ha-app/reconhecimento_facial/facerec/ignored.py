"""Rostos que a região de exclusão ignorou, para o log dizer onde estavam: foto na tela (parado) ou alguém (andando).

Um rosto ignorado não vira passagem. Sem este registro, uma pessoa escondida pela região não deixaria rastro. Só números:
nenhuma imagem.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from .still_photo import PHOTO_SHIFT, moved

GONE_AFTER = 5.0  # s sem ver o rosto para escrever a linha dele
LONGEST = 60.0  # s: um rosto que não sai da tela ganha uma linha a cada tanto
NEAR = 3.0  # até quantos lados de rosto ele pode ter andado entre duas leituras e ainda ser o mesmo


@dataclass(eq=False)
class Seen:
    start: float
    last: float
    boxes: list[tuple] = field(default_factory=list)

    def text(self) -> str:
        sides = [max(x2 - x1, y2 - y1) for x1, y1, x2, y2 in self.boxes]
        (ax, ay), (bx, by) = _center(self.boxes[0]), _center(self.boxes[-1])
        farthest = max(moved(self.boxes[0], box) for box in self.boxes)
        where = (f'parado em {ax},{ay}' if farthest <= PHOTO_SHIFT else
                 f'de {ax},{ay} a {bx},{by}, afastou-se {farthest:.1f} rostos')
        since = time.strftime('%H:%M:%S', time.localtime(self.start))
        return (f'Ignorado na região de exclusão: {since}, {self.last - self.start:.0f} s, {len(self.boxes)} leituras, '
                f'{min(sides):.0f} a {max(sides):.0f} px, {where}')

    def row(self) -> dict:
        """O mesmo, em colunas."""
        sides = [max(x2 - x1, y2 - y1) for x1, y1, x2, y2 in self.boxes]
        (ax, ay), (bx, by) = _center(self.boxes[0]), _center(self.boxes[-1])
        return {'event': 'Região de exclusão', 'seconds': round(self.last - self.start, 1), 'frames': len(self.boxes), 'side': round(min(sides)),
                'side_max': round(max(sides)), 'x': ax, 'y': ay, 'x_end': bx, 'y_end': by,
                'moved': round(max(moved(self.boxes[0], box) for box in self.boxes), 2)}


class IgnoredFaces:
    def __init__(self) -> None:
        self._seen: list[Seen] = []

    def add(self, box, now: float) -> None:
        box = tuple(float(v) for v in box[:4])
        near = min(self._seen, key=lambda s: moved(s.boxes[-1], box), default=None)
        if near is None or moved(near.boxes[-1], box) > NEAR or near.last == now:  # dois na mesma imagem são dois
            near = Seen(now, now)
            self._seen.append(near)
        near.boxes.append(box)
        near.last = now

    def finished(self, now: float) -> list[Seen]:
        """Quem já saiu, ou está ali há muito tempo."""
        done = [s for s in self._seen if now - s.last >= GONE_AFTER or now - s.start >= LONGEST]
        self._seen = [s for s in self._seen if s not in done]
        return done


def _center(box: tuple) -> tuple[int, int]:
    x1, y1, x2, y2 = box
    return round((x1 + x2) / 2), round((y1 + y2) / 2)
