"""Luz de um ambiente: a do quadro, a que o HA mostra e em que conjunto cada amostra fica."""

from __future__ import annotations

import numpy as np

from .config import CameraConfig
from .log import record
from .records import LIGHTS
from .vision.light import INFRARED, NORMAL, REF_LOW, LightReference, bright_part, light_level, light_mode

LIGHT_STABLE = 10.0  # s com a mesma luz até o sensor de luz do ambiente mudar (ignora oscilações)


class RoomLight:
    def __init__(self, camera: CameraConfig, reference: LightReference | None = None) -> None:
        self.camera = camera
        self.reference = reference or LightReference()  # parte clara típica de dia nesta câmera
        self.color = self.brightness = self.bright = 0.0  # cor (~0 no infravermelho), brilho e parte clara
        self.night = False  # pouca luz: escuro ou infravermelho (as amostras vão para outro conjunto)
        self.current: str | None = None  # luz do ambiente para o HA (só muda depois de LIGHT_STABLE s igual)
        self.seen: str | None = None  # luz do quadro atual
        self.since = 0.0  # desde quando

    @property
    def infrared(self) -> bool:
        return self.seen == INFRARED

    def measure(self, frame: np.ndarray, now: float) -> None:
        """Mede a luz na imagem que está sempre aberta (com dois streams, o secundário)."""
        self.color, self.brightness = light_level(frame)
        self.bright = bright_part(frame)
        mode = light_mode(self.color, self.brightness, self.seen, self.bright, self.reference.value)  # com histerese
        self.night = mode != NORMAL
        self._update(mode, now)

    def _update(self, mode: str, now: float) -> None:
        """Troca a luz do ambiente só quando a nova luz se mantém por LIGHT_STABLE s."""
        if mode != self.seen:
            self.seen, self.since = mode, now
        if mode != self.current and (self.current is None or now - self.since >= LIGHT_STABLE):
            ref = self.reference.value
            light = (f'parte clara {self.bright:.0f}, {100 * self.bright / ref:.0f}% da referência {ref:.0f}' if ref
                     else f'brilho {self.brightness:.0f}, ainda sem referência')
            record(LIGHTS, self.camera.slug, f'[{self.camera.room}] Luz: {mode} (cor {self.color:.1f}, {light})',
                   [{'light': mode, 'color': round(self.color, 1), 'bright_part': round(self.bright), 'day_reference': round(ref) if ref else None}])
            self.current = mode

    def restart(self, now: float) -> None:
        """O relógio do sistema voltou: a luz atual conta a partir de agora."""
        self.since = now

    def sample_night(self, identity, face_bright: float | None) -> tuple[bool, str]:
        """Em que luz guardar uma amostra desta pessoa: (pouca luz?, como foi decidido).

        No infravermelho é sempre pouca luz (a imagem inteira fica sem cor). Com cor, decide pelo
        rosto: pouca luz quando o brilho dele fica abaixo de REF_LOW do brilho típico do rosto da
        própria pessoa com boa luz (o tom de pele não conta). Sem essa referência ainda (pessoa
        nova, poucos quadros), vale a luz do ambiente.
        """
        if self.infrared:
            return True, 'infravermelho'
        ref = identity.face_reference(self.camera.slug) if identity is not None else None
        if ref is None or face_bright is None:
            return self.night, 'ambiente'
        return face_bright < REF_LOW * ref, 'rosto'
