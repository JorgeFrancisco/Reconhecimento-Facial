"""Prova de vida: o rosto é de uma pessoa ou de uma foto ou tela?

Separada do reconhecimento: recebe a imagem e o rosto, não sabe de quem ele é e não consulta a galeria. Quem
usa a resposta decide o que fazer com ela: o motor não aprende de quem foi reprovado, e a pessoa confirmada exige
a aprovação. Para trocar o modelo, basta outra classe com o mesmo `score`.
"""

from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING, NamedTuple

import numpy as np

from .i18n import t
from .log import error_text, log

if TYPE_CHECKING:  # só para os tipos: em uso, o modelo é importado na primeira vez
    from uniface.spoofing import MiniFASNet

MIN_LIVE = 0.8  # probabilidade (MiniFASNet) a partir da qual é rosto de verdade, não foto ou tela
# daqui para baixo é foto ou tela; entre os dois limites, a nota não decide. Medido em 02/01/2027, em 186 sequências de pessoas
# de verdade e 438 de ataques, por vídeo: nessa faixa caem 3% dos quadros da família, 9% dos reais públicos e 13% das telas
ATTACK_BELOW = 0.5
MIN_SURROUNDINGS = 1.8  # imagem / rosto: com menos que isso, a borda do celular fica de fora e a tela passa por rosto
LIVE_RETRY = 600.0  # s até tentar carregar o modelo de novo, se falhou (ex.: sem internet para baixar)

REAL, ATTACK = 'real', 'attack'  # o modelo decidiu
DOUBTFUL = 'doubtful'  # o modelo respondeu, mas a nota não basta: não aprova, e sozinha não reprova
INFRARED, TOO_CLOSE, NO_MODEL = 'infrared', 'too_close', 'no_model'  # sem resposta: não aprova nem reprova


class Proof(NamedTuple):
    """Resposta da prova de vida para um rosto num quadro."""

    result: str  # REAL, ATTACK, DOUBTFUL ou por que não houve resposta
    score: float | None = None  # probabilidade de ser um rosto de verdade (None: sem resposta)


def too_close(frame: np.ndarray, face) -> bool:
    """O rosto enche a imagem: a prova de vida não vê o que há em volta dele e não vale.

    Medido com foto e vídeo no celular, na webcam (27/12/2026): com a imagem até 1,7 vez o rosto, a tela às
    vezes passou por rosto de verdade; acima disso, nunca. O rosto real, na distância normal, fica de 2 para cima.
    """
    x1, y1, x2, y2 = face.bbox[:4]
    height, width = frame.shape[:2]
    return bool(height < MIN_SURROUNDINGS * (y2 - y1) or width < MIN_SURROUNDINGS * (x2 - x1))


class Liveness:
    """Uma só para todas as câmeras: não guarda nada de um rosto para o outro."""

    def __init__(self) -> None:
        self._spoofer: MiniFASNet | None = None
        self._loading: threading.Thread | None = None
        self._retry_at = 0.0
        self._lock = threading.Lock()  # duas câmeras precisando do modelo: ele é carregado uma vez

    def obstacle(self, frame: np.ndarray, face, infrared: bool) -> str:
        """Por que a prova de vida não vale neste quadro ('' se vale). Não roda o modelo."""
        if infrared:  # o modelo foi treinado com imagem colorida
            return INFRARED
        return TOO_CLOSE if too_close(frame, face) else ''

    def check(self, frame: np.ndarray, face, infrared: bool) -> Proof:
        obstacle = self.obstacle(frame, face, infrared)
        if obstacle:
            return Proof(obstacle)
        score = self.score(frame, face)
        if score is None:
            return Proof(NO_MODEL)
        return Proof(REAL if score >= MIN_LIVE else DOUBTFUL if score >= ATTACK_BELOW else ATTACK, score)

    def score(self, frame: np.ndarray, face) -> float | None:
        """Probabilidade de ser um rosto de verdade, não foto ou tela (MiniFASNet). None: ainda sem o modelo.

        Ele carrega numa thread: na primeira vez é baixado, e uma internet lenta pararia as câmeras.
        """
        if self._spoofer is None:
            with self._lock:
                now = time.monotonic()
                if self._loading is None or (not self._loading.is_alive() and now >= self._retry_at):
                    self._retry_at = now + LIVE_RETRY
                    self._loading = threading.Thread(target=self._load, daemon=True)
                    self._loading.start()
            return None
        result = self._spoofer.predict(frame, face.bbox)
        return float(result.confidence) if result.is_real else 0.0

    def _load(self) -> None:
        try:
            from uniface.spoofing import MiniFASNet

            self._spoofer = MiniFASNet()
        except Exception as e:  # noqa: BLE001 - sem o modelo, nada é aprendido, mas o reconhecimento segue
            if (text := error_text(t('carregar a prova de vida'), e)) is not None:
                log(text)
