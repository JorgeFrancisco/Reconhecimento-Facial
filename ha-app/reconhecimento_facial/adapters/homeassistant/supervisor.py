"""Conversa com o Supervisor do HA: credenciais do MQTT, sensores do HA e migração das opções do App."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator

import requests
import websocket

from facerec.i18n import t
from facerec.config import has_legacy_options, migrate_option_keys
from facerec.log import log

SUPERVISOR = 'http://supervisor'
HA_EVENTS = 'ws://supervisor/core/websocket'
EVENTS_ANSWER = 10  # s de espera por uma resposta do HA
EVENTS_QUIET = 30  # s sem nenhum aviso até perguntar ao HA se a conexão ainda vale
ALL_LINES = 200_000  # linhas do log pedidas ao HA: tudo o que ele ainda tiver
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


def ha_language() -> str | None:
    """O idioma do HA (ex.: "pt-BR"); None se ele não respondeu."""
    try:
        answer = requests.get(f'{SUPERVISOR}/core/api/config', headers=_headers(), timeout=3)
        return answer.json().get('language') if answer.ok else None
    except Exception:  # noqa: BLE001 - sem resposta, vale o idioma do navegador
        return None


def ha_state_changes(entities: list[str]) -> Iterator[dict[str, str | None]]:
    """Estados dessas entidades: primeiro os de agora, depois só os que mudarem, assim que o HA avisar.

    Dá erro quando a conexão cai ou o HA recusa: quem chama decide quando tentar de novo.
    """
    ws = websocket.create_connection(HA_EVENTS, timeout=EVENTS_ANSWER)
    try:
        _expect(ws, 'auth_required')
        ws.send(json.dumps({'type': 'auth', 'access_token': os.environ['SUPERVISOR_TOKEN']}))
        _expect(ws, 'auth_ok')
        ws.send(json.dumps({'id': 1, 'type': 'subscribe_entities', 'entity_ids': entities}))
        if not _expect(ws, 'result').get('success'):
            raise ConnectionError(t('o HA recusou o pedido de avisos'))
        last_id, waiting = 1, False
        while True:
            ws.settimeout(EVENTS_ANSWER if waiting else EVENTS_QUIET)
            try:
                message = json.loads(ws.recv())
            except websocket.WebSocketTimeoutException:
                if waiting:
                    raise
                last_id, waiting = last_id + 1, True
                ws.send(json.dumps({'id': last_id, 'type': 'ping'}))
                continue
            waiting = False
            if message.get('type') == 'event' and (states := _states(message['event'])):
                yield states
    finally:
        ws.close()


def _expect(ws, kind: str) -> dict:
    message = json.loads(ws.recv())
    if message.get('type') != kind:
        raise ConnectionError(t('o HA respondeu {answer} em vez de {kind}', answer=message.get('type'), kind=kind))
    return message


def _states(event: dict) -> dict[str, str | None]:
    """Do formato compacto do HA: "a" são os estados inteiros, "c" as mudanças e "r" as entidades removidas."""
    states = {entity: new.get('s') for entity, new in event.get('a', {}).items()}
    states |= {entity: change['+']['s'] for entity, change in event.get('c', {}).items() if 's' in change.get('+', {})}
    return states | {entity: None for entity in event.get('r', [])}


def mqtt_service() -> dict:
    """Host, porta, usuário e senha do broker MQTT (Mosquitto). Espera até o Supervisor ter o broker."""
    warned = False
    while True:
        try:
            data = requests.get(f'{SUPERVISOR}/services/mqtt', headers=_headers(), timeout=10).json()['data']
            if data['host'] and data['port']:
                return data
            reason = t('sem endereço')
        except (requests.RequestException, ValueError, KeyError, TypeError) as e:
            reason = f'{type(e).__name__}: {e}'
        if not warned:
            warned = True  # uma vez só: a espera pode ser longa
            log(t('Broker MQTT ainda não disponível ({reason}). Nova tentativa a cada {wait:g} s', reason=reason, wait=MQTT_RETRY))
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
        log(t('Opções do App convertidas para o formato novo (os valores configurados foram mantidos)'))
        return options
    except Exception as e:  # noqa: BLE001 - sem migração, o App segue com as opções que recebeu
        log(t('Não foi possível converter as opções antigas do App: {e}', e=e))
        return None


def own_log() -> list[str]:
    """O log do App que o HA ainda guarda, com a hora de cada linha."""
    answer = requests.get(f'{SUPERVISOR}/addons/self/logs', params={'lines': str(ALL_LINES), 'verbose': '', 'no_colors': ''},
                          headers={**_headers(), 'Accept': 'text/x-log'}, timeout=60)
    answer.raise_for_status()
    return answer.content.decode('utf-8', 'replace').splitlines()
