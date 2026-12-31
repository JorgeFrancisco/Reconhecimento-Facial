"""Ritmo da detecção de rostos de uma câmera: rápido com movimento, devagar com o ambiente parado."""

from __future__ import annotations

from .config import Settings
from .vision.dual import iou

ACTIVE_AFTER_TRIGGER = 6.0  # s no modo rápido depois de movimento ou de um rosto
STEADY_AFTER_MOTION = 2.0  # s sem movimento até a detecção entrar no ritmo calmo
QUIET_AFTER = 5.0  # s com o sensor de movimento da câmera desligado (e nada mexendo) até economizar

# Um rosto falso (um enfeite, um vão escuro) aparece em uma ou duas imagens e some, sempre no mesmo lugar. Cada aparição
# acelerava a busca por ACTIVE_AFTER_TRIGGER s, e a próxima vinha antes de ela desacelerar: em 312 de 1.257 minutos de
# log (29/12/2026), a busca de um ambiente vazio ficou rápida sem nada se mexer, e o App quase dobrava a CPU.
STIR = 0.002  # fração da imagem que mudou: menos que isto é imagem parada (vazia, fica em 0,0003 a 0,0008)
CALM_AFTER = 10.0  # s de imagem parada, com o sensor da câmera desligado, para nada ter chegado ao ambiente
STILL_FACTOR = 2.0  # com a imagem parada, o ritmo econômico espera este tanto a mais; qualquer mudança procura na hora
PLACE_MEMORY = 120.0  # s que o lugar de um rosto que já acelerou a busca é lembrado
SAME_PLACE_IOU = 0.3


class DetectionPace:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.active_until = 0.0
        self.hurry_until = 0.0  # procurar em toda imagem até aqui, mesmo com ela parada
        self.last_detection = 0.0
        self.moved_at = self.stirred_at = 0.0
        self.places: list[tuple[tuple, float]] = []  # (caixa, até quando) dos rostos que já aceleraram a busca
        # sensor de movimento da câmera (None: a câmera não tem, ou ele está indisponível)
        self.camera_motion: bool | None = None
        self.camera_quiet_since = 0.0
        self.woke = False  # a imagem parada mudou: procurar já, sem esperar o intervalo
        self.saving = False  # no último quadro valeu o ritmo econômico (log de minuto)

    def restart(self) -> None:
        """O relógio do sistema voltou: sem isto, a detecção esperaria ele alcançar a hora de antes."""
        self.last_detection = self.active_until = self.hurry_until = self.camera_quiet_since = 0.0
        self.moved_at = self.stirred_at = 0.0
        self.places = []

    def speed_up(self, now: float) -> None:
        self.active_until = self.hurry_until = now + ACTIVE_AFTER_TRIGGER

    def face_seen(self, box: tuple, now: float, person: bool) -> None:
        """Um rosto na imagem. Com ela parada, o que se repete no mesmo lugar não acelera a busca, a não ser que já
        seja uma pessoa acompanhada (`person`). O ambiente continua ativo (stream principal aberto)."""
        self.active_until = now + ACTIVE_AFTER_TRIGGER
        places = [(b, until) for b, until in self.places if until > now]
        again = any(iou(b, box) >= SAME_PLACE_IOU for b, _until in places)
        self.places = [p for p in places if iou(p[0], box) < SAME_PLACE_IOU] + [(box, now + PLACE_MEMORY)]
        if person or not again or not self.calm(now):
            self.hurry_until = now + ACTIVE_AFTER_TRIGGER

    def image_change(self, motion: float, now: float) -> None:
        """Quanto a imagem mudou neste quadro, mesmo pouco demais para contar como movimento."""
        if motion >= STIR:
            self.woke = self.woke or self.calm(now)
            self.stirred_at = now

    def calm(self, now: float) -> bool:
        """Nada se mexe há CALM_AFTER s, nem para o sensor da câmera: ninguém chegou ao ambiente nesse tempo."""
        return (self.settings.steady_interval > 0 and self.camera_motion is not True
                and now - max(self.moved_at, self.stirred_at) >= CALM_AFTER)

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
            self.last_detection, self.woke = now, False
        return detect

    def _interval(self, now: float, occupied: bool, everyone_known: bool) -> float:
        """Ritmo adaptativo: com o ambiente vazio, detecta só a cada `idle_interval` s; com todos na
        imagem já reconhecidos e nada se mexendo, a cada `steady_interval` s."""
        self.saving = False
        if self.active(now) or occupied:
            slow = everyone_known and self._still(now) or now >= self.hurry_until and self.calm(now)
            return self.settings.steady_interval if slow else 0.0
        if self.woke:
            return 0.0
        if self.quiet(now):  # nada se mexe no ambiente: procura menos
            self.saving = True
            return self.settings.quiet_interval * (STILL_FACTOR if self.calm(now) else 1.0)
        return self.settings.idle_interval

    def _still(self, now: float) -> bool:
        return self.settings.steady_interval > 0 and now - self.moved_at >= STEADY_AFTER_MOTION

    def quiet(self, now: float) -> bool:
        """Câmera sem movimento há QUIET_AFTER s e o detector do App também quieto. Sem o sensor da câmera, o App
        decide sozinho, e exige mais: a imagem inteira parada há CALM_AFTER s."""
        if self.camera_motion is None:
            return self.calm(now)
        return (self.camera_motion is False and now - self.camera_quiet_since >= QUIET_AFTER
                and now - self.moved_at >= QUIET_AFTER)
