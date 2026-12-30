"""Rosto de uma foto num porta-retratos ou numa tela: não sai do lugar e nunca passa na prova de vida.

Ele tem boa imagem, então não cabe na regra do rosto ignorado (sempre ruim). Sem isto, a foto numa tela contava como
pessoa no ambiente, era reconhecida em toda imagem (CPU do App em 153% de um núcleo, e 68% com a tela apagada) e o
*Juntar amostras* descartava os rostos bons de quem estava sozinho, por haver mais de um na imagem.

Só uma das duas condições não basta. Medido em 29/12/2026: em 225 leituras de uma foto na tela, nenhuma passou na
prova de vida, e ela andou no máximo 5% do tamanho do rosto. Em 210 passagens de pessoas em vídeo, de frente,
nenhuma teve todas as leituras reprovadas; mas uma pessoa parada também quase não anda, e um vídeo na tela anda.

A tela troca de foto e some da busca por alguns segundos: cada volta era uma trilha nova, com 2 a 14 leituras, e a contagem
recomeçava (30/12/2026). Por isso as leituras reprovadas também se somam por lugar da imagem (PhotoPlaces).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

PHOTO_AFTER = 20  # leituras seguidas reprovadas, no mesmo lugar, para ser uma foto (5 s ou mais)
# idem, onde já havia um rosto ignorado há pouco (a tela acendeu de novo). Uma pessoa andando pelo ambiente teve no
# máximo 4 seguidas sem sair do lugar, em 283 leituras
PHOTO_AGAIN = 10
PHOTO_LIVE = 0.5  # prova de vida daqui para cima: pode ser uma pessoa, e a contagem recomeça
PHOTO_SHIFT = 0.15  # quanto o centro pode andar (fração do lado do rosto) desde a primeira leitura
PLACE_MEMORY = 24 * 3600.0  # s sem ver rosto ali para esquecer o lugar (a câmera pode ter sido virada)
MAX_PLACES = 50  # lugares lembrados: quem anda reprovado deixa um a cada passo, e os mais antigos saem


def moved(start: tuple, box: tuple) -> float:
    """Quanto o centro do rosto andou, em lados do rosto de partida."""
    x1, y1, x2, y2 = start
    shift = np.hypot(box[0] + box[2] - x1 - x2, box[1] + box[3] - y1 - y2) / 2
    return float(shift / max(x2 - x1, y2 - y1, 1.0))


@dataclass
class StillPhoto:
    reads: int = 0  # leituras seguidas reprovadas na prova de vida, sem sair do lugar
    box: tuple | None = None  # onde o rosto estava na primeira delas

    def place(self, box: tuple) -> None:
        """Onde o rosto está agora. Se ele andou, não é a foto: a contagem recomeça."""
        if self.box is None:
            return
        if moved(self.box, box) > PHOTO_SHIFT:
            self.reads, self.box = 0, None

    def read(self, live: float, box: tuple) -> None:
        """Mais uma leitura da prova de vida (probabilidade de ser um rosto de verdade)."""
        self.place(box)
        if live >= PHOTO_LIVE:
            self.reads, self.box = 0, None
            return
        self.reads, self.box = self.reads + 1, self.box or box


@dataclass
class _Place:
    box: tuple
    seen: float
    reads: int = 0  # leituras reprovadas ali, somando todas as trilhas


class PhotoPlaces:
    """Lugares da imagem onde a prova de vida só reprova, trilha após trilha.

    Uma única leitura aprovada apaga o lugar: ali pode haver uma pessoa. Com a câmera virada, o lugar antigo deixa de
    ter rosto e é esquecido; quem passar por ele anda, e só um rosto parado conta como foto.
    """

    def __init__(self) -> None:
        self.places: list[_Place] = []

    def _at(self, box: tuple) -> _Place | None:
        return next((p for p in self.places if moved(p.box, box) <= PHOTO_SHIFT), None)

    def read(self, live: float, box: tuple, now: float) -> None:
        self.places = [p for p in self.places if 0 <= now - p.seen < PLACE_MEMORY]
        if live >= PHOTO_LIVE:
            self.places = [p for p in self.places if moved(p.box, box) > PHOTO_SHIFT]
            return
        place = self._at(box)
        if place is None:
            place = _Place(box, now)
        else:
            self.places.remove(place)
        place.reads, place.seen = place.reads + 1, now
        self.places = (self.places + [place])[-MAX_PLACES:]  # o visto por último fica no fim

    def is_photo(self, box: tuple) -> bool:
        place = self._at(box)
        return place is not None and place.reads >= PHOTO_AFTER
