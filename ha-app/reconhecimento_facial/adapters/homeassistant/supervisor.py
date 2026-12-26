"""Conversa com o Supervisor do HA: credenciais do MQTT e migração das opções do App."""

from __future__ import annotations

import os
import time

import requests

from facerec.config import has_legacy_options, migrate_option_keys
from facerec.log import log

SUPERVISOR = 'http://supervisor'
MQTT_RETRY = 10  # s entre tentativas de achar o broker MQTT


def _headers() -> dict:
    return {'Authorization': f'Bearer {os.environ["SUPERVISOR_TOKEN"]}'}


def ha_state(entity_id: str) -> str | None:
    """Estado de uma entidade do HA (pela API do HA, através do Supervisor); None se não deu."""
    try:
        answer = requests.get(f'{SUPERVISOR}/core/api/states/{entity_id}', headers=_headers(), timeout=3)
        return answer.json().get('state') if answer.ok else None
    except Exception:  # noqa: BLE001 - sem resposta, a câmera segue sem o sensor (como antes)
        return None


def mqtt_service() -> dict:
    """Host, porta, usuário e senha do broker MQTT (Mosquitto). Espera até o Supervisor ter o broker."""
    warned = False
    while True:
        try:
            data = requests.get(f'{SUPERVISOR}/services/mqtt', headers=_headers(), timeout=10).json()['data']
            if data['host'] and data['port']:
                return data
            reason = 'sem endereço'
        except (requests.RequestException, ValueError, KeyError, TypeError) as e:
            reason = f'{type(e).__name__}: {e}'
        if not warned:
            warned = True  # uma vez só: a espera pode ser longa
            log(f'Broker MQTT ainda não disponível ({reason}). Tentando de novo a cada {MQTT_RETRY} s')
        time.sleep(MQTT_RETRY)


def migrate_options(schema_keys: set[str]) -> dict | None:
    """Passa as opções salvas no formato antigo (nomes em pt-BR, câmera única) para o atual.

    Ao atualizar, o Supervisor só entrega ao App as chaves que existem no config.yaml novo,
    mas guarda as antigas. Aqui elas são lidas, convertidas e gravadas de volta, para a
    configuração da pessoa não voltar ao padrão. Devolve as opções convertidas, ou None se
    não havia nada para converter (ou se o Supervisor não respondeu).
    """
    try:
        info = requests.get(f'{SUPERVISOR}/addons/self/info', headers=_headers(), timeout=10).json()['data']
        saved = info.get('options') or {}
        if not has_legacy_options(saved):
            return None
        options = {k: v for k, v in migrate_option_keys(saved).items() if k in schema_keys}
        answer = requests.post(
            f'{SUPERVISOR}/addons/self/options', headers=_headers(), json={'options': options}, timeout=10
        )
        answer.raise_for_status()
        log('Opções do App convertidas para o formato novo (os valores configurados foram mantidos)')
        return options
    except Exception as e:  # noqa: BLE001 - sem migração, o App segue com as opções que recebeu
        log(f'Não consegui converter as opções antigas do App: {e}')
        return None
