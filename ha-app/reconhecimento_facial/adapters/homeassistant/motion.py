"""Sensor de movimento das câmeras que têm um no HA (ex.: Motion Alarm da integração ONVIF).

O HA avisa quando o sensor muda, em segundo plano, para o laço principal nunca esperar a rede.
Perguntar a cada 0,5 s gastava 2,2% de um núcleo, quase o mesmo que reconhecer os rostos; isso só
acontece agora enquanto os avisos não funcionam (ex.: HA reiniciando). Serve
qualquer câmera, de qualquer marca, que tenha um binary_sensor de movimento no HA: basta pôr
a entidade na opção `motion_entity` da câmera.
"""

from __future__ import annotations

import threading
import time

from facerec.i18n import t
from facerec.log import log

from .supervisor import ha_state, ha_state_changes

POLL = 0.5  # s entre leituras, sem os avisos (os sensores ONVIF chegam ao HA com ~1 s de atraso)
EVENTS_RETRY = 30.0  # s lendo assim até tentar os avisos de novo


class CameraMotion:
    def __init__(self, entities: list[str], read=ha_state, changes=ha_state_changes) -> None:
        self.entities = [e for e in dict.fromkeys(entities) if e]
        self._read, self._changes = read, changes
        self._events_ok: bool | None = None  # os avisos funcionam? (None: ainda não tentou)
        self._states: dict[str, bool | None] = {e: None for e in self.entities}
        self._warned: set[str] = set()
        if self.entities:
            log(t('Sensor de movimento das câmeras: {entities}', entities=', '.join(self.entities)))
            threading.Thread(target=self._loop, name='movimento-cameras', daemon=True).start()

    def moving(self, entity: str) -> bool | None:
        """Movimento agora? None se a câmera não tem o sensor ou ele está indisponível."""
        return self._states.get(entity)

    def poll_once(self) -> None:
        for entity in self.entities:
            self._set(entity, self._read(entity))

    def _set(self, entity: str, state: str | None) -> None:
        value = True if state == 'on' else False if state == 'off' else None
        if value is None and entity not in self._warned:
            self._warned.add(entity)  # uma vez só: a câmera segue como antes, sem o sensor
            log(t('Sensor de movimento {entity} indisponível ({state}): a câmera segue sem ele', entity=entity, state=state))
        elif value is not None:
            self._warned.discard(entity)
        self._states[entity] = value

    def _loop(self) -> None:
        while True:
            try:
                self._listen()
                reason = t('o HA encerrou os avisos')
            except Exception as e:  # noqa: BLE001 - sem os avisos, o sensor continua sendo lido
                reason = f'{type(e).__name__}: {e}'
            if self._events_ok is not False:  # uma vez por queda
                self._events_ok = False
                log(t('Sensor de movimento das câmeras: sem os avisos do HA ({reason}); lendo a cada {poll:g} s', reason=reason, poll=POLL))
            until = time.monotonic() + EVENTS_RETRY
            while time.monotonic() < until:
                self.poll_once()
                time.sleep(POLL)

    def _listen(self) -> None:
        """Recebe os avisos do HA até a conexão cair."""
        first = True
        for states in self._changes(self.entities):
            if first:  # o primeiro traz o estado de agora; entidade que faltar nele não existe no HA
                states, first = {e: None for e in self.entities} | states, False
                self._events_ok = True
                log(t('Sensor de movimento das câmeras: o HA avisa quando muda'))
            for entity, state in states.items():
                if entity in self._states:
                    self._set(entity, state)
