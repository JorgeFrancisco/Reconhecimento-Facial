"""Sensor de movimento das câmeras que têm um no HA (ex.: Motion Alarm da integração ONVIF).

Lido em segundo plano, pela API do HA, para o laço principal nunca esperar a rede. Serve
qualquer câmera, de qualquer marca, que tenha um binary_sensor de movimento no HA: basta pôr
a entidade na opção `motion_entity` da câmera.
"""

from __future__ import annotations

import threading
import time

from facerec.log import log

from .supervisor import ha_state

POLL = 0.5  # s entre leituras (os sensores ONVIF chegam ao HA com ~1 s de atraso)


class CameraMotion:
    def __init__(self, entities: list[str], read=ha_state) -> None:
        self.entities = [e for e in dict.fromkeys(entities) if e]
        self._read = read
        self._states: dict[str, bool | None] = {e: None for e in self.entities}
        self._warned: set[str] = set()
        if self.entities:
            log(f'Sensor de movimento das câmeras: {", ".join(self.entities)}')
            threading.Thread(target=self._loop, name='movimento-cameras', daemon=True).start()

    def moving(self, entity: str) -> bool | None:
        """Movimento agora? None se a câmera não tem o sensor ou ele está indisponível."""
        return self._states.get(entity)

    def poll_once(self) -> None:
        for entity in self.entities:
            state = self._read(entity)
            value = True if state == 'on' else False if state == 'off' else None
            if value is None and entity not in self._warned:
                self._warned.add(entity)  # uma vez só: a câmera segue como antes, sem o sensor
                log(f'Sensor de movimento {entity} indisponível ({state}): a câmera segue sem ele')
            elif value is not None:
                self._warned.discard(entity)
            self._states[entity] = value

    def _loop(self) -> None:
        while True:
            self.poll_once()
            time.sleep(POLL)
