"""Rosto de uma foto num porta-retratos ou numa tela: não sai do lugar e nunca passa na prova de vida.

Ele tem boa imagem, então não cabe na regra do rosto ignorado (sempre ruim). Sem isto, a foto numa tela contava como
pessoa no ambiente, era reconhecida em toda imagem (CPU do App em 153% de um núcleo, e 68% com a tela apagada) e o
*Juntar amostras* descartava os rostos bons de quem estava sozinho, por haver mais de um na imagem.

Só uma das duas condições não basta. Medido em 29/12/2026: em 225 leituras de uma foto na tela, nenhuma passou na
prova de vida, e ela andou no máximo 5% do tamanho do rosto. Em 210 passagens de pessoas em vídeo, de frente,
nenhuma teve todas as leituras reprovadas; mas uma pessoa parada também quase não anda, e um vídeo na tela anda.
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


@dataclass
class StillPhoto:
    reads: int = 0  # leituras seguidas reprovadas na prova de vida, sem sair do lugar
    box: tuple | None = None  # onde o rosto estava na primeira delas

    def place(self, box: tuple) -> None:
        """Onde o rosto está agora. Se ele andou, não é a foto: a contagem recomeça."""
        if self.box is None:
            return
        x1, y1, x2, y2 = self.box
        shift = np.hypot(box[0] + box[2] - x1 - x2, box[1] + box[3] - y1 - y2) / 2
        if shift > PHOTO_SHIFT * max(x2 - x1, y2 - y1):
            self.reads, self.box = 0, None

    def read(self, live: float, box: tuple) -> None:
        """Mais uma leitura da prova de vida (probabilidade de ser um rosto de verdade)."""
        self.place(box)
        if live >= PHOTO_LIVE:
            self.reads, self.box = 0, None
            return
        self.reads, self.box = self.reads + 1, self.box or box
