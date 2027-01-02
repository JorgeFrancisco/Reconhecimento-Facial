"""Situação da análise de uma câmera: separa a falha isolada da que continua.

Sem isto, uma análise que falha sempre parece um ambiente vazio: ninguém é visto, a presença acaba
e o HA recebe "Ninguém" com gente no ambiente.
"""

from __future__ import annotations

from facerec.i18n import t
from facerec.vision.camera import hide_password

ANALYSIS_ERROR = t('Erro na análise')  # estado publicado no lugar de quem está no ambiente
# s de falha contínua até publicar o erro: menos que o menor presence_timeout aceito (5 s)
ERROR_AFTER = 3.0


class AnalysisHealth:
    """Só uma detecção que termina conta como análise boa. Com o ambiente quieto, o detector roda em
    poucos quadros, e os outros passariam sem erro mesmo com ele quebrado."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._since: float | None = None  # primeira falha desde a última análise boa (relógio monotônico)
        self.error = ''  # falha contínua: o erro que a revelou (não muda a cada quadro)

    @property
    def pending(self) -> bool:
        """Falhou há pouco: ainda não se sabe se é isolada."""
        return self._since is not None and not self.error

    def failed(self, error: Exception, now: float) -> None:
        if self._since is None:
            self._since = now
        if not self.error and now - self._since >= ERROR_AFTER:
            self.error = hide_password(f'{type(error).__name__}: {error}')[:255]

    def worked(self, now: float) -> float:
        """Análise boa: esquece a falha e devolve quanto tempo ficou sem ver o ambiente (s)."""
        blind = now - self._since if self._since is not None else 0.0
        self.reset()
        return blind
