"""Como o App roda: dentro do Home Assistant (o normal) ou avulso, sem ele.

Quem escolhe é a instalação, pela variável FACEREC_STANDALONE=1, e não a página: assim ninguém desliga o login por
engano. Sem a variável, a página só responde ao Supervisor do HA, que já pede o login dele.

Variáveis do modo avulso (todas opcionais):
  FACEREC_DATA                                  pasta dos dados (padrão: /data)
  FACEREC_BACKUP                                pasta da cópia diária da galeria (vazia: sem cópia)
  FACEREC_LISTEN                                endereço da página (padrão: 0.0.0.0:8099)
  FACEREC_MQTT_HOST, _PORT, _USER, _PASSWORD    broker MQTT próprio (sem o _HOST: sem MQTT)
"""

from __future__ import annotations

import os
from pathlib import Path

STANDALONE = os.environ.get('FACEREC_STANDALONE') == '1'
SHARED = 'app'  # no avulso, identificador das entidades comuns: o App começa sem nenhuma câmera


def option(name: str, default: str = '') -> str:
    return (os.environ.get(f'FACEREC_{name}') if STANDALONE else '') or default


def backup_folder() -> Path | None:
    return Path(folder) if (folder := option('BACKUP')) else None


def listen() -> tuple[str, int]:
    host, _, port = option('LISTEN', '0.0.0.0:8099').rpartition(':')
    return host, int(port)


def own_broker() -> dict | None:
    """O broker MQTT de quem instalou; None: o App roda sem MQTT."""
    if not (host := option('MQTT_HOST')):
        return None
    return {'host': host, 'port': int(option('MQTT_PORT', '1883')), 'username': option('MQTT_USER'), 'password': option('MQTT_PASSWORD')}
