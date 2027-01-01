"""Região de exclusão: quadradinhos marcados na imagem onde um rosto pequeno não conta (ex.: a tela que passa fotos).

Só o rosto pequeno e inteiro dentro da região é ignorado: quem passa na frente dela tem o rosto bem maior. Se a câmera
girar, a região cobriria outro lugar: ela para de valer, e volta sozinha quando a câmera volta. Na dúvida, não vale:
é melhor a foto da tela aparecer do que uma pessoa ser ignorada.

A luz muda ao longo do dia, e a imagem de quando a região foi marcada deixa de servir para comparar. Por isso o App vai
guardando vistas mais novas do mesmo lugar, cada uma com o quanto já andou desde a primeira: um giro lento se soma e é visto.
Elas vão para o disco com a região: depois de um reinício à noite, a vista de quando ela foi marcada, de dia, não bastaria.

Quando a luz muda de uma vez (alguém a apaga, ou a câmera passa para o infravermelho), nenhuma vista serve. Aí o lugar é
reconhecido pelos contornos da última imagem em que ele estava certo, e a imagem nova vira mais uma vista.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

import numpy as np

from .vision.outline import Outline, outline_shift
from .vision.view import Shift, View, measure

COLUMNS, ROWS = 32, 18  # quadradinhos da imagem (60 px cada, em 1920x1080)
# Lado máximo do rosto ignorado, em fração da largura da imagem (77 px em 1920). Medido na Sala em 30/12/2026: rostos
# de 30 a 38 px na tela, e de 91 px ou mais em quem passava ao lado dela.
MAX_FACE = 0.04
MIN_INSIDE = 0.9  # quanto do rosto precisa estar dentro da região
CHECK_EVERY = 5.0  # s entre conferências de que a câmera não girou
CHECK_SOON = 1.0  # idem, com boa parte da imagem mudando (a câmera pode estar girando)
BIG_CHANGE = 0.2
UNSURE_FOR = 30.0  # s sem conseguir conferir (alguém tapando a imagem) até a região parar de valer
MAX_SHIFT = 5.0  # px (de 640) que a imagem pode andar e ainda ser a mesma
CLEAR = 100  # pontos em comum com que uma vista basta; com menos, as outras também são comparadas
LEARN = 50  # pontos em comum para uma imagem virar vista nova: com menos, a medida é imprecisa
LEARN_EVERY = 60.0  # s entre vistas novas
KEPT = 6  # vistas guardadas, contando a primeira

NONE, ON, TURNED, WAITING = 'sem região', 'válida', 'câmera movida', 'conferindo'
LOST = 'não é válida'  # o App não reconhece o lugar há UNSURE_FOR: giro grande, luz muito diferente ou imagem tapada


@dataclass(eq=False)  # procurada na lista por ser ela mesma, não pelo conteúdo
class Known:
    """Uma vista do lugar marcado, e quanto ela está fora da primeira."""

    view: View
    offset: np.ndarray


@dataclass(eq=False)
class Drawn:
    """Os contornos de uma imagem do lugar marcado, e quanto ela está fora da primeira vista. Só na memória."""

    outline: Outline
    offset: np.ndarray


class Exclusion:
    def __init__(self) -> None:
        self.cells: frozenset[tuple[int, int]] = frozenset()  # (coluna, linha)
        self.view: View | None = None  # para onde a câmera apontava quando a região foi marcada
        self.state = NONE
        self._known: list[Known] = []  # a primeira é a de quando a região foi marcada; a última, a usada por último
        self._drawn: list[Drawn] = []  # a primeira confirmada desde que o App iniciou e a última
        self.unsaved = False  # há vista nova que ainda não foi para o disco
        self._checked_at = self._sure_at = self._learned_at = 0.0

    def set(self, cells: Iterable[tuple[int, int]], view: View | None) -> None:
        self.cells = frozenset(cells) if view is not None else frozenset()
        self.view = view if self.cells else None
        self._known = [Known(self.view, np.zeros(2))] if self.view is not None else []
        self._drawn = []
        self.unsaved = False
        self.state = WAITING if self.cells else NONE  # só vale depois da primeira conferência
        self.restart()

    @property
    def invalid(self) -> bool:
        """Há uma região marcada, e ela deixou de valer."""
        return self.state in (TURNED, LOST)

    def restart(self) -> None:
        """A próxima imagem é conferida na hora (região nova, ou o relógio do sistema voltou)."""
        self._checked_at = self._sure_at = self._learned_at = 0.0

    def check(self, frame: np.ndarray, change: float, now: float) -> str | None:
        """Confere, de tempos em tempos, se a câmera aponta para o mesmo lugar. Devolve o estado, se mudou."""
        if self.view is None or now - self._checked_at < (CHECK_SOON if change >= BIG_CHANGE else CHECK_EVERY):
            return None
        self._checked_at, before = now, self.state
        self._sure_at = self._sure_at or now  # o prazo do "não sei" conta da primeira conferência
        moved = self._moved(frame, now)
        if moved is None:
            if self.state in (ON, WAITING) and now - self._sure_at >= UNSURE_FOR:
                self.state = LOST
        elif moved > MAX_SHIFT:
            self.state = TURNED
        else:
            self.state, self._sure_at = ON, now
        return self.state if self.state != before else None

    def _moved(self, frame: np.ndarray, now: float) -> float | None:
        """Quanto a imagem andou desde que a região foi marcada, em px; None se não dá para comparar."""
        view = View.of(frame)
        offset = self._by_points(view, now)
        if offset is not None:
            if np.hypot(*offset) <= MAX_SHIFT:  # a primeira fica: medir sempre dela não soma os erros
                self._drawn[1:] = [Drawn(Outline(frame), offset)]
            return float(np.hypot(*offset))
        offset = self._by_outline(Outline(frame)) if self._drawn else None
        if offset is None:
            return None
        if view.usable:
            self._learn(view, offset, now)  # com esta luz, daqui em diante os pontos bastam
        return float(np.hypot(*offset))

    def _by_outline(self, outline: Outline) -> np.ndarray | None:
        """Os contornos só confirmam que é o mesmo lugar: em outro, algumas partes podem concordar por acaso com um giro."""
        for drawn in self._drawn:
            if (shift := outline_shift(drawn.outline, outline)) is not None and np.hypot(*(offset := drawn.offset + shift.move)) <= MAX_SHIFT:
                return offset
        return None

    def _by_points(self, view: View, now: float) -> np.ndarray | None:
        best: tuple[Shift, Known] | None = None
        for known in reversed(self._known):  # quase sempre a primeira comparação basta
            shift = measure(known.view, view)
            if shift is not None and (best is None or shift.points > best[0].points):
                best = shift, known
                if shift.points >= CLEAR:
                    break
        if best is None:
            return None
        shift, known = best
        offset = known.offset + shift.move
        if known is not self._known[0]:
            self._known.append(self._known.pop(self._known.index(known)))
        if LEARN <= shift.points < CLEAR and np.hypot(*offset) <= MAX_SHIFT:
            self._learn(view, offset, now)
        return offset

    def _learn(self, view: View, offset: np.ndarray, now: float) -> None:
        if now - self._learned_at < LEARN_EVERY:
            return
        self._known.append(Known(view, offset))
        self._learned_at, self.unsaved = now, True
        if len(self._known) > KEPT:
            del self._known[1]  # a menos usada; a primeira fica sempre

    def blocks(self, box, width: int, height: int) -> bool:
        """O rosto é pequeno e está dentro da região."""
        x1, y1, x2, y2 = (float(v) for v in box[:4])
        if self.state != ON or not 0 < max(x2 - x1, y2 - y1) <= MAX_FACE * width or x2 <= x1 or y2 <= y1:
            return False
        # nas medidas dos quadradinhos: cada um vai de n a n + 1
        x1, x2, y1, y2 = x1 * COLUMNS / width, x2 * COLUMNS / width, y1 * ROWS / height, y2 * ROWS / height
        inside = sum(max(0.0, min(x2, c + 1) - max(x1, c)) * max(0.0, min(y2, r + 1) - max(y1, r))
                     for c, r in self.cells)
        return inside >= MIN_INSIDE * (x2 - x1) * (y2 - y1)

    def to_json(self) -> dict:
        return {'cells': sorted(self.cells), 'view': self.view.to_json() if self.view is not None else None,
                'later': [{'view': k.view.to_json(), 'offset': [float(n) for n in k.offset]} for k in self._known[1:]]}

    def load(self, raw) -> None:
        """Região guardada. Conteúdo estragado dá ValueError, KeyError ou TypeError, e nada muda."""
        self.set(valid_cells(raw['cells']), View.from_json(raw['view']))
        if self.cells:
            self._known += _later_views(raw.get('later'))


def _later_views(raw) -> list[Known]:
    """As vistas mais novas do arquivo. Uma estragada é deixada de lado: a região continua com as outras."""
    found = []
    for item in raw if isinstance(raw, list) else []:
        try:
            view, offset = View.from_json(item['view']), np.array(item['offset'], float)
        except (ValueError, KeyError, TypeError):
            continue
        if offset.shape == (2,) and float(np.hypot(*offset)) <= MAX_SHIFT:  # só se aprende vista do mesmo lugar
            found.append(Known(view, offset))
    return found[-(KEPT - 1):]


def valid_cells(raw) -> list[tuple[int, int]]:
    """Os quadradinhos recebidos de fora; ValueError se algum não existe."""
    if not isinstance(raw, list):
        raise ValueError('lista de quadradinhos inválida')
    cells = []
    for cell in raw:
        if (not isinstance(cell, list) or len(cell) != 2 or any(type(n) is not int for n in cell)
                or not (0 <= cell[0] < COLUMNS and 0 <= cell[1] < ROWS)):
            raise ValueError('quadradinho inválido')
        cells.append((cell[0], cell[1]))
    return cells
