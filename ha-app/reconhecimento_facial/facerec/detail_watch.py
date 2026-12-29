"""Com dois streams, quando o principal deve ficar aberto e quando o leitor dele travou."""

from __future__ import annotations

# o principal fecha depois deste tempo sem movimento, sem rosto e sem ninguém no ambiente (e reabre no
# primeiro movimento ou rosto visto no secundário, que fica sempre aberto)
DETAIL_IDLE = 120.0
# Principal entregando imagem inútil (o leitor dele travou ao abrir: imagem velha ou estragada, mas
# chegando no ritmo, então a sincronia e o vigia de quadros não percebem): o recorte não acha por
# STUCK_DETAIL_AFTER s, em pelo menos STUCK_DETAIL_MISSES quadros em sincronia e nenhum acerto, o
# rosto que o secundário vê com confiança >= STUCK_DETAIL_CONFIDENCE. Aí o ambiente reabre o principal.
# Com o principal bom, a pessoa se mexendo faz o recorte errar de vez em quando, nunca 30 s seguidos.
STUCK_DETAIL_AFTER = 30.0
STUCK_DETAIL_MISSES = 40
STUCK_DETAIL_CONFIDENCE = 0.9


class DetailWatch:
    def __init__(self, now: float) -> None:
        self.wanted_at = now  # última vez que o principal foi necessário (começa aberto: o App aprende o tamanho dele)
        self.misses = 0  # recortes sem rosto seguidos
        self.miss_since: float | None = None

    def restart(self, now: float) -> None:
        """O relógio do sistema voltou: recomeça os tempos."""
        self.wanted_at = now
        self.forget_misses()

    def wanted(self, now: float) -> bool:
        """O principal foi necessário há menos de DETAIL_IDLE s."""
        return now - self.wanted_at < DETAIL_IDLE

    def missed(self, confidence: float, now: float) -> None:
        """O recorte do principal não achou um rosto que o secundário vê com esta confiança."""
        if confidence < STUCK_DETAIL_CONFIDENCE:
            return
        if self.miss_since is None:
            self.miss_since = now
        self.misses += 1

    def forget_misses(self) -> None:
        self.misses, self.miss_since = 0, None

    def stuck(self, now: float) -> str | None:
        """O principal parece travado (ver STUCK_DETAIL_AFTER)? Diz o porquê."""
        if self.miss_since is None or self.misses < STUCK_DETAIL_MISSES:
            return None
        if now - self.miss_since < STUCK_DETAIL_AFTER:
            return None
        return (f'o recorte não achou o rosto em {self.misses} quadros seguidos '
                f'({now - self.miss_since:.0f} s), com o rosto nítido no secundário')
