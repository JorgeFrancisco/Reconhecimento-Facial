"""Ritmo da detecção de rostos de uma câmera: rápido com movimento, devagar com o ambiente parado."""

from __future__ import annotations

from .config import Settings

ACTIVE_AFTER_TRIGGER = 6.0  # s no modo rápido depois de movimento ou de um rosto
STEADY_AFTER_MOTION = 2.0  # s sem movimento até a detecção entrar no ritmo calmo
QUIET_AFTER = 5.0  # s com o sensor de movimento da câmera desligado (e nada mexendo) até economizar


class DetectionPace:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.active_until = 0.0
        self.last_detection = 0.0
        self.moved_at = 0.0
        # sensor de movimento da câmera (None: a câmera não tem, ou ele está indisponível)
        self.camera_motion: bool | None = None
        self.camera_quiet_since = 0.0
        self.saving = False  # no último quadro valeu o ritmo econômico (log de minuto)

    def restart(self) -> None:
        """O relógio do sistema voltou: sem isto, a detecção esperaria ele alcançar a hora de antes."""
        self.last_detection = self.active_until = self.moved_at = self.camera_quiet_since = 0.0

    def speed_up(self, now: float) -> None:
        self.active_until = now + ACTIVE_AFTER_TRIGGER

    def moved(self, now: float) -> None:
        self.moved_at = now
        self.speed_up(now)

    def active(self, now: float) -> bool:
        return now < self.active_until

    def camera_sensor(self, moving: bool | None, now: float) -> bool:
        """Estado do sensor de movimento da câmera; devolve True se ele acabou de ligar.

        O detector do próprio App continua valendo: basta um dos dois ver movimento para acelerar.
        Só o instante em que o sensor liga conta como movimento (com alguém parado na frente da
        câmera ele fica ligando e desligando, e isso não pode impedir o ritmo calmo).
        """
        turned_on = bool(moving) and self.camera_motion is not True
        if turned_on:
            self.moved(now)
        if moving is False and self.camera_motion is not False:
            self.camera_quiet_since = now
        self.camera_motion = moving
        return turned_on

    def due(self, now: float, occupied: bool, everyone_known: bool) -> bool:
        """Está na hora de procurar rostos? Se estiver, conta a partir de agora."""
        detect = now - self.last_detection >= self._interval(now, occupied, everyone_known)
        if detect:
            self.last_detection = now
        return detect

    def _interval(self, now: float, occupied: bool, everyone_known: bool) -> float:
        """Ritmo adaptativo: com o ambiente vazio, detecta só a cada `idle_interval` s; com todos na
        imagem já reconhecidos e nada se mexendo, a cada `steady_interval` s."""
        self.saving = False
        if self.active(now) or occupied:
            return self.settings.steady_interval if everyone_known and self._still(now) else 0.0
        if self.quiet(now):  # a câmera também não vê movimento: procura menos
            self.saving = True
            return self.settings.quiet_interval
        return self.settings.idle_interval

    def _still(self, now: float) -> bool:
        return self.settings.steady_interval > 0 and now - self.moved_at >= STEADY_AFTER_MOTION

    def quiet(self, now: float) -> bool:
        """Câmera sem movimento há QUIET_AFTER s e o detector do App também quieto."""
        return (self.camera_motion is False and now - self.camera_quiet_since >= QUIET_AFTER
                and now - self.moved_at >= QUIET_AFTER)
