"""Em que idioma a página responde: o escolhido em Ajustes, ou o do Home Assistant (no avulso, o do navegador)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from facerec.i18n import LANGUAGES, accepted, nearest

from . import mode
from .supervisor import ha_language

AUTO = 'auto'
CHECK_AGAIN = 600.0  # s entre consultas ao HA: o idioma dele pode mudar


class Languages:
    def __init__(self, choice: Callable[[], str] = lambda: AUTO) -> None:
        self.choice = choice
        self._lock = threading.Lock()
        self._ha: str | None = None
        self._asked_at = -CHECK_AGAIN

    def of(self, browser: str | None) -> str:
        """O idioma para quem pede, pelo Accept-Language do navegador."""
        choice = self.choice()
        if choice in LANGUAGES:
            return choice
        return accepted(browser) if mode.STANDALONE or (ha := self._of_ha()) is None else nearest(ha)

    def _of_ha(self) -> str | None:
        """Sem resposta do HA, vale a última que ele deu."""
        with self._lock:
            if time.monotonic() - self._asked_at >= CHECK_AGAIN:
                self._ha = ha_language() or self._ha
                self._asked_at = time.monotonic()
            return self._ha
