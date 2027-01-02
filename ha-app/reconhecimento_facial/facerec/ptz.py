"""Girar a câmera (pan/tilt) falando direto com ela, pelo padrão ONVIF, com o endereço e a senha do próprio vídeo.

Cada toque é um movimento contínuo curto: manda andar, espera e manda parar. Nas iM4 (01/12/2026), abaixo da
velocidade 0,15 a câmera não anda, e a posição que ela informa é fixa: não serve para saber onde ela está.
"""

from __future__ import annotations

import base64
import hashlib
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree
from xml.sax.saxutils import escape

import requests

from .i18n import t
from .log import log

PORTS = (80, 8000, 8080, 2020)  # portas comuns do ONVIF
ANSWER = 5.0  # s de espera pela câmera
MAX_ANSWER = 512 * 1024
RETRY = 300.0  # s até procurar de novo, se a câmera não respondeu
SOAP = 'http://www.w3.org/2003/05/soap-envelope'
DEVICE = 'http://www.onvif.org/ver10/device/wsdl'
MEDIA = 'http://www.onvif.org/ver10/media/wsdl'
PTZ = 'http://www.onvif.org/ver20/ptz/wsdl'
SCHEMA = 'http://www.onvif.org/ver10/schema'
SECURITY = 'http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-'

DIRECTIONS = {'up': (0, 1), 'left': (-1, 0), 'right': (1, 0), 'down': (0, -1)}
STEPS = {  # nome: (velocidade, s andando)
    'Ajuste fino': (0.15, 0.1), 'Mínimo': (0.2, 0.3), 'Baixo': (0.35, 0.4),
    'Médio': (0.5, 0.5), 'Alto': (0.75, 0.75), 'Máximo': (1.0, 1.0),
}
DEFAULT_STEP = 'Médio'


class NoAnswer(Exception):
    """A câmera não respondeu, ou recusou o pedido."""


class Motor:
    """O pan/tilt de uma câmera. `ready` só depois de ela dizer que tem um."""

    def __init__(self, source: str, room: str = '') -> None:
        url = urlsplit(source) if source.startswith('rtsp') else None
        self.host = (url.hostname or '') if url else ''
        self.user, self.password = (unquote(url.username or ''), unquote(url.password or '')) if url else ('', '')
        self.room, self.ready = room, False
        self._address = self._profile = ''
        self._ahead = timedelta()  # quanto o relógio da câmera está adiantado: ela recusa senha com horário errado
        self._moving = threading.Lock()

    def start(self) -> None:
        """Procura o pan/tilt em segundo plano. Sem usuário no endereço (ex.: go2rtc) não há com quem falar."""
        if self.host and self.user:
            threading.Thread(target=self._search, name='girar câmera', daemon=True).start()

    def _search(self) -> None:
        warned = False
        while True:
            try:
                self.find()
                log(t('[{room}] Câmera com movimento pelo App', room=self.room) if self.ready else t('[{room}] Câmera sem movimento (ONVIF)', room=self.room))
                return
            except NoAnswer as e:
                if not warned:
                    log(t('[{room}] Movimento da câmera indisponível ({e}). Nova tentativa a cada {retry:.0f} min', room=self.room, e=e, retry=RETRY / 60))
                warned = True
            time.sleep(RETRY)

    def find(self) -> None:
        """Pergunta à câmera onde fica o pan/tilt e qual perfil o tem."""
        base = self._base()
        found = self._ask(f'{base}/onvif/device_service', f'<GetCapabilities xmlns="{DEVICE}"><Category>All</Category></GetCapabilities>')
        ptz, media = (found.find(f'.//{{{SCHEMA}}}{name}/{{{SCHEMA}}}XAddr') for name in ('PTZ', 'Media'))
        if ptz is None or media is None:
            return
        profiles = self._ask(base + urlsplit(media.text or '').path, f'<GetProfiles xmlns="{MEDIA}"/>')
        for profile in profiles.iter(f'{{{MEDIA}}}Profiles'):
            if profile.find(f'{{{SCHEMA}}}PTZConfiguration') is not None:
                # só o caminho vem da câmera: a senha nunca vai para outro endereço
                self._address, self._profile = base + urlsplit(ptz.text or '').path, profile.get('token', '')
                self.ready = True
                return

    def _base(self) -> str:
        """Endereço do ONVIF, achado com a pergunta da hora (a única sem senha)."""
        error = NoAnswer('sem resposta')
        host = f'[{self.host}]' if ':' in self.host else self.host
        for port in PORTS:
            base = f'http://{host}:{port}'
            try:
                answer = self._ask(f'{base}/onvif/device_service', f'<GetSystemDateAndTime xmlns="{DEVICE}"/>', signed=False)
            except NoAnswer as e:
                error = e
                continue
            self._ahead = _clock(answer) - datetime.now(timezone.utc)
            return base
        raise error

    def move(self, direction: str, step: str) -> None:
        """Um passo. Espera o anterior terminar; dá NoAnswer se a câmera não obedecer."""
        (x, y), (speed, seconds) = DIRECTIONS[direction], STEPS[step]
        profile = escape(self._profile)
        with self._moving:
            try:
                self._ask(self._address, f'<ContinuousMove xmlns="{PTZ}"><ProfileToken>{profile}</ProfileToken><Velocity>'
                                         f'<PanTilt xmlns="{SCHEMA}" x="{x * speed}" y="{y * speed}"/></Velocity></ContinuousMove>')
                time.sleep(seconds)
            finally:  # sem a resposta do primeiro pedido, ela pode estar andando
                self._ask(self._address, f'<Stop xmlns="{PTZ}"><ProfileToken>{profile}</ProfileToken>'
                                         '<PanTilt>true</PanTilt><Zoom>false</Zoom></Stop>')

    def _signature(self) -> str:
        """A senha vai embaralhada com a hora e um número sorteado, como o ONVIF pede."""
        nonce, created = os.urandom(16), (datetime.now(timezone.utc) + self._ahead).strftime('%Y-%m-%dT%H:%M:%SZ')
        digest = base64.b64encode(hashlib.sha1(nonce + created.encode() + self.password.encode()).digest()).decode()
        return (f'<s:Header><Security xmlns="{SECURITY}wssecurity-secext-1.0.xsd"><UsernameToken><Username>{escape(self.user)}</Username>'
                f'<Password Type="{SECURITY}username-token-profile-1.0#PasswordDigest">{digest}</Password>'
                f'<Nonce EncodingType="{SECURITY}soap-message-security-1.0#Base64Binary">{base64.b64encode(nonce).decode()}</Nonce>'
                f'<Created xmlns="{SECURITY}wssecurity-utility-1.0.xsd">{created}</Created></UsernameToken></Security></s:Header>')

    def _ask(self, address: str, body: str, signed: bool = True) -> ElementTree.Element:
        text = f'<s:Envelope xmlns:s="{SOAP}">{self._signature() if signed else ""}<s:Body>{body}</s:Body></s:Envelope>'
        try:
            answer = requests.post(address, text.encode(), headers={'Content-Type': 'application/soap+xml; charset=utf-8'},
                                   timeout=ANSWER, allow_redirects=False)
            if not answer.ok:
                raise NoAnswer(t('a câmera recusou o pedido, código {status_code}', status_code=answer.status_code))
            if len(answer.content) > MAX_ANSWER:
                raise NoAnswer(t('resposta grande demais'))
            return ElementTree.fromstring(answer.content)
        except requests.RequestException as e:
            raise NoAnswer(type(e).__name__) from None  # sem o texto: ele traz o endereço
        except ElementTree.ParseError:
            raise NoAnswer(t('resposta ilegível')) from None


def _clock(answer: ElementTree.Element) -> datetime:
    """A hora da câmera; a do App, se ela não disser."""
    utc = answer.find(f'.//{{{SCHEMA}}}UTCDateTime')
    try:
        if utc is None:
            raise ValueError(t('sem a hora'))
        values = [int(utc.findtext(f'.//{{{SCHEMA}}}{name}') or '') for name in ('Year', 'Month', 'Day', 'Hour', 'Minute', 'Second')]
        return datetime(values[0], values[1], values[2], values[3], values[4], min(values[5], 59), tzinfo=timezone.utc)
    except ValueError:
        return datetime.now(timezone.utc)
