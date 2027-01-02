"""Página do App, dentro do HA (ingress) ou avulsa: quem está em cada ambiente, as pessoas, as câmeras e a região de exclusão.

No HA, o login é o dele: o servidor só responde ao Supervisor, que é quem repassa a página, e só para administradores. Avulso, o login é o do App
(access.py) e nada além da tela de entrada responde sem ele. Os pedidos são atendidos pelo
laço principal (`tick`), como os botões do MQTT: nada do motor muda no meio da análise de um quadro.

A imagem sai da memória direto para a página e nunca é gravada.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import queue
import secrets
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import Future
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import parse_qs, urlsplit

import cv2

from facerec.i18n import PT, t, translated
from facerec.i18n import page as page_in
from facerec.exclusion import COLUMNS, LOST, NONE, ON, ROWS, TURNED, WAITING, valid_cells
from facerec.history import History
from facerec.log import error_text, log, note
from facerec.records import TABLES
from facerec.ptz import DEFAULT_STEP, DIRECTIONS, STEPS, Motor, NoAnswer
from facerec.render import to_jpeg
from facerec.room import RoomVideo
from facerec.vision.compact import whole
from facerec.vision.dual import stretch
from facerec.vision.live_video import LiveVideo, NoVideo
from facerec.vision.light import INFRARED, LOW, NORMAL
from facerec.vision.view import View

from . import byte_range, storage
from .language import Languages
from .access import COOKIE, SESSION, Access
from .config_page import ConfigPage
from .history_page import history_rows
from .stats_page import StatsPage
from .mqtt import Publisher, Room
from .people import PeoplePage, Refused

PORT = 8099  # ingress_port do config.yaml (é o padrão do HA)
SUPERVISOR_IP = '172.30.32.2'
GROUPS, ADMINS = 'X-Remote-User-Groups', 'system-admin'  # quem abriu a página, dito pelo Supervisor (2026.10.4 ou mais novo)
NOT_ADMIN = t('Somente administradores do Home Assistant podem abrir esta página.')
OLD_SUPERVISOR = t('Não foi possível confirmar se você é administrador. Atualize o Supervisor do Home Assistant para a versão 2026.10.4 ou mais nova.')
ANSWER = 10.0  # s de espera pelo laço principal
MAX_BODY = 64 * 1024
SAVE_VIEWS_EVERY = 300.0  # s entre gravações das vistas novas das regiões
KEPT_VIEWS = 8  # imagens mostradas há pouco: a região vale para a que a pessoa viu, não para a de quando ela salvou
PAGE = Path(__file__).with_name('panel.html')
LOGIN_PAGE = PAGE.with_name('login.html')
NO_CAMERA = t('Nenhuma câmera cadastrada. Acrescente a primeira na aba Câmeras.')


# situação da região: (no cartão da câmera, na tela da região)
REVALIDATE = t('Se os quadradinhos estiverem sobre o lugar certo, aperte Revalidar região. Caso contrário, marque uma nova região.')
REGION_TEXTS = {
    NONE: (t('Nenhuma'), t('Nenhuma região marcada neste ambiente.')),
    ON: (t('Válida'), t('Região válida.')),
    WAITING: (t('Conferindo'), t('Conferindo se a região salva é válida. Isso leva até 30 segundos.')),
    TURNED: (t('Inválida: câmera movida'), t('A região salva não é válida: a câmera foi movida. {revalidate}', revalidate=REVALIDATE)),
    LOST: (t('Inválida'), t('A região salva não é válida: a imagem atual não corresponde à da marcação. {revalidate}', revalidate=REVALIDATE)),
}
REGION_COLOR, INVALID_COLOR = '#e53935', '#ffb300'  # a região que vale e a que deixou de valer
NOBODY_COLOR = '#969696'  # o cinza de quem não tem nome
CAMERA_ON, CAMERA_LOST, CAMERA_OFF = t('Câmera conectada'), t('Câmera desconectada'), t('Reconhecimento desligado')
# os sensores do HA mantêm os valores curtos, usados em painéis e automações; a página mostra a situação por extenso
IN_FULL = {t('Desligado'): CAMERA_OFF, t('Sem câmera'): CAMERA_LOST}
# situação: desenho que a página mostra ao lado do texto
ICONS = {CAMERA_ON: 'camera', CAMERA_LOST: 'camera-lost', CAMERA_OFF: 'camera-off', NORMAL: 'sun', LOW: 'moon', INFRARED: 'infrared'}
STEP_NAMES = {'Ajuste fino': t('Ajuste fino'), 'Mínimo': t('Mínimo'), 'Baixo': t('Baixo'), 'Médio': t('Médio'), 'Alto': t('Alto'), 'Máximo': t('Máximo')}
MOVES = {'up': t('Para cima'), 'left': t('Para a esquerda'), 'right': t('Para a direita'), 'down': t('Para baixo')}
WATCHED = 3.0  # s depois do último pedido da página até a malha parar de ser desenhada
NEW_BOXES = 5.0  # s de espera por quadrados novos
NEW_FRAME = 1.0  # s de espera por uma imagem nova, para a página ao vivo
GREEN = (80, 175, 76)  # quadrados dos rostos
NOT_SAVED = t('Alterado, mas não foi possível gravar: o ajuste vale até o App reiniciar. Verifique o espaço em disco.')

Answer = TypeVar('Answer')


def in_full(text: str) -> str:
    return IN_FULL.get(text, text)


def _inline(image) -> str:
    """A imagem dentro do próprio texto da resposta: chega sempre junto do nome certo."""
    return 'data:image/jpeg;base64,' + base64.b64encode(to_jpeg(image)).decode()


class Panel:
    def __init__(self, rooms: Sequence[RoomVideo], pub: Publisher, people: Callable[[str], list[dict]],
                 confirm_people: bool = True) -> None:
        self.rooms = {room.camera.slug: room for room in rooms}
        self.pub, self.people, self.confirm_people = pub, people, confirm_people
        self.entities: dict[str, Room] = {room.slug: room for room in pub.rooms}
        self.gallery: PeoplePage | None = None  # aba Pessoas
        self.history: History | None = None  # aba Histórico
        self.stats: StatsPage | None = None  # aba Estatísticas
        self.config: ConfigPage | None = None  # câmeras e ajustes
        self.access: Access | None = None  # login próprio, no modo avulso (None: o do HA)
        self.languages = Languages(lambda: PT)
        self.started = secrets.token_hex(8)  # muda a cada partida: a página sabe que o App reiniciou
        self.page = hashlib.sha256(PAGE.read_bytes()).hexdigest()[:12]  # muda com a versão: a página aberta se atualiza
        self.motors: dict[str, Motor] = {}  # câmeras que podem girar
        self.steps: dict = storage.load_prefs().get('ptz_steps') or {}  # passo escolhido em cada ambiente
        self.asked_at: dict[str, float] = {}  # último pedido da malha ao vivo em cada ambiente
        self.jobs: queue.SimpleQueue[tuple[Future, Callable[[], Any]]] = queue.SimpleQueue()
        self.views: dict[str, tuple[str, View]] = {}  # imagem mostrada -> (ambiente, pontos dela)
        self.saved = storage.load_regions()
        self.views_saved_at = time.monotonic()
        for slug, room in self.rooms.items():
            if slug in self.saved:
                try:
                    room.engine.exclusion.load(self.saved[slug])
                except (ValueError, KeyError, TypeError):
                    log(t('Região de exclusão {of_room} ilegível: marque novamente na página do App', of_room=room.camera.of_room))

    # ------------------------------------------------ laço principal ---
    def tick(self) -> None:
        """Atende os pedidos da página que chegaram desde a última volta."""
        while True:
            try:
                answer, job = self.jobs.get_nowait()
            except queue.Empty:
                return
            if not answer.set_running_or_notify_cancel():
                continue  # a página desistiu de esperar
            try:
                answer.set_result(job())
            except Exception as e:  # noqa: BLE001 - quem espera a resposta trata o erro
                answer.set_exception(e)

    def status(self) -> dict:
        """Tudo que as abas mostram, menos a imagem. Os textos vão prontos: a página só exibe."""
        return {
            'started': self.started, 'page': self.page, 'own_login': self.access is not None, 'empty': '' if self.rooms else NO_CAMERA, 'columns': COLUMNS,
            'rows': ROWS, 'general': {'label': t('Reconhecimento em todas as câmeras'), 'on': self.pub.all_on},
            'alerts': [{'room': slug, 'text': t('{room}: a região de exclusão não é válida.', room=self.rooms[slug].camera.room)}
                       for slug, entities in self.entities.items() if entities.region_warning],
            'waiting': self.gallery.waiting() if self.gallery is not None else None,
            'rooms': [self._status(slug, room) for slug, room in self.rooms.items()],
        }

    def _status(self, slug: str, room: RoomVideo) -> dict:
        entities = self.entities[slug]
        who, light = entities.shown
        camera = CAMERA_OFF if not room.on else CAMERA_ON if room.connected else CAMERA_LOST
        return {
            'slug': slug, 'name': room.camera.room, # sem ninguém na lista, o aviso (ex.: Ninguém) vai no mesmo formato, em cinza
            'people': self.people(slug) or self._nobody(who, entities.in_view if room.on and room.connected else ''),
            'pictures': entities.photo_on or entities.mesh_on, 'mesh': entities.mesh_on and room.on,
            'camera': camera, 'details': self._details(room, entities, camera, light),
            'video': room.on and room.connected, 'aspect': round(room.main_size[1] / room.main_size[0], 4) if room.main_size else 16 / 9, 'move': self._move_controls(slug),
            'region': REGION_TEXTS[room.engine.exclusion.state][0], 'zone': self._zone(room),
            'switches': [{'command': s.command, 'label': s.label, 'on': entities.is_on(s), 'icon': s.drawing,
                          'note': t('Desligado na aba Ajustes') if s.command == 'confirmar' and not self.confirm_people else ''}
                         for s in entities.switches()],
        }

    @staticmethod
    def _details(room: RoomVideo, entities: Room, camera: str, light: str) -> list[dict]:
        details = [{'text': text, 'icon': ICONS.get(text, '')} for text in ([camera, light] if room.on and light else [camera])]
        if room.on and entities.confirmed_names:
            details.append({'text': t('Confirmado: {names}', names=', '.join(entities.confirmed_names)), 'icon': 'check'})
        if room.on and room.connected:
            details += [{'text': t('Não confirmado: {name} ({reason})', name=name, reason=reason), 'icon': 'person'} for name, reason in entities.unconfirmed]
        if room.on and room.connected and entities.angle_on and entities.angle_now:
            details.append({'text': t('Ângulo: {angle_now}', angle_now=entities.angle_now), 'icon': 'person'})
        return details

    @staticmethod
    def _nobody(text: str, note: str) -> list[dict]:
        """O aviso no lugar das pessoas; `note` é a situação do rosto que não deu para identificar."""
        return [{'name': in_full(text) or t('Aguardando'), 'id': '', 'color': NOBODY_COLOR, 'photo': '', 'notes': [note] if note else []}]

    def watching(self, slug: str) -> bool:
        """Há alguma página aberta mostrando a malha deste ambiente?"""
        return time.monotonic() - self.asked_at.get(slug, float('-inf')) < WATCHED

    def faces(self, slug, last: str) -> dict:
        """A lista com o rosto e a malha ao vivo, assim que houver outra: `last` é a versão que a página já tem.

        Fora do laço principal: só lê a última lista que ele montou, e as imagens só são preparadas com a página aberta.
        """
        self._room(slug)
        entities, until = self.entities[slug], time.monotonic() + NEW_BOXES
        while (listed := entities.listed) is not None and listed.version == last and time.monotonic() < until:
            self.asked_at[slug] = time.monotonic()
            time.sleep(0.05)
        self.asked_at[slug] = time.monotonic()
        if listed is None or not entities.mesh_on:
            return {'people': [], 'version': ''}
        people = [{**card, **({'face': _inline(live[0]), 'mesh': _inline(live[1])} if live else {})} for card, live in zip(listed.cards, listed.live)]
        return {'people': people or self._nobody(entities.shown[0], entities.in_view), 'version': listed.version}

    def _asked(self, request, what: str) -> tuple[str, str]:
        """(ambiente, valor pedido), com o ambiente conferido."""
        if not isinstance(request, dict):
            raise Refused(t('Pedido inválido'))
        self._room(request.get('room'))
        return request['room'], str(request.get(what))

    def save_views(self, now: float | None = None) -> None:
        """Leva ao disco as vistas novas das regiões, de tempos em tempos (`now` None: o App está parando)."""
        if now is not None and now - self.views_saved_at < SAVE_VIEWS_EVERY:
            return
        fresh = {slug: r.engine.exclusion for slug, r in self.rooms.items() if slug in self.saved and r.engine.exclusion.unsaved}
        if not fresh:
            return
        self.views_saved_at = now or 0.0
        saved = {**self.saved, **{slug: exclusion.to_json() for slug, exclusion in fresh.items()}}
        if storage.save_regions(saved):
            self.saved = saved
            for exclusion in fresh.values():
                exclusion.unsaved = False

    def forget_camera(self, slug: str) -> None:
        """A câmera foi removida: a região e o passo dela não valem para outra com o mesmo nome."""
        self.saved = {k: v for k, v in self.saved.items() if k != slug}
        storage.save_regions(self.saved)
        self.steps = {k: v for k, v in self.steps.items() if k != slug}
        storage.save_prefs({**storage.load_prefs(), 'ptz_steps': self.steps})

    def past(self, room: str, kind: str, limit: str) -> dict:
        if self.history is None:
            raise Refused(t('Histórico indisponível'))
        return history_rows(self.history, [r.camera for r in self.rooms.values()], room, kind, limit,
                            self.gallery.colors() if self.gallery is not None else {})

    def _step(self, slug: str) -> str:
        step = self.steps.get(slug)
        return step if step in STEPS else DEFAULT_STEP

    def _move_controls(self, slug: str) -> dict | None:
        """Os botões de girar (None: a câmera não gira)."""
        motor = self.motors.get(slug)
        if motor is None or not motor.ready:
            return None
        return {'buttons': [{'direction': d, 'label': MOVES[d]} for d in DIRECTIONS], 'steps': [{'value': step, 'name': STEP_NAMES[step]} for step in STEPS],
                'step': self._step(slug)}

    def choose_step(self, request) -> dict:
        slug, step = self._asked(request, 'step')
        if step not in STEPS:
            raise Refused(t('Pedido inválido'))
        self.steps = {**self.steps, slug: step}
        saved = storage.save_prefs({**storage.load_prefs(), 'ptz_steps': self.steps})
        return {**self.status(), 'warning': '' if saved else NOT_SAVED}

    def move(self, request) -> dict:
        """Gira a câmera um passo. Fora do laço principal: dura até alguns segundos e não mexe no motor."""
        slug, direction = self._asked(request, 'direction')
        motor = self.motors.get(slug)
        if motor is None or not motor.ready or direction not in DIRECTIONS:
            raise Refused(t('Esta câmera não tem esse movimento'))
        try:
            motor.move(direction, self._step(slug))
        except NoAnswer as e:
            log(t('[{room}] A câmera não girou: {e}', room=motor.room, e=e))
            raise Refused(t('A câmera não respondeu ao comando de movimento. Tente novamente')) from None
        return {}

    def video(self, slug) -> LiveVideo:
        """O vídeo contínuo, de preferência do stream leve. Fora do laço principal, como a imagem."""
        room = self._room(slug)
        if not room.on:
            raise Refused(CAMERA_OFF)
        return LiveVideo(room.camera.detect_source or room.camera.source)

    def boxes(self, slug, last: str) -> dict:
        """Os quadrados dos rostos (em %), assim que mudarem: `last` é a versão que a página já tem."""
        room, entities = self._room(slug), self.entities[slug]
        until = time.monotonic() + NEW_BOXES
        while True:
            boxes = entities.boxes if entities.marks_on and room.on else []
            version = json.dumps(boxes)
            if version != last or time.monotonic() >= until:
                return {'boxes': boxes, 'version': version}
            time.sleep(0.05)

    def live(self, slug, after: int) -> tuple[bytes, int]:
        """Imagem mais nova que a de número `after`, em JPEG, e o número dela.

        Fora do laço principal, para não atrasar o reconhecimento: só lê a última imagem que o vídeo entregou.
        """
        room = self._room(slug)
        video = room.pacing
        if video is None or not room.on:
            raise Refused(CAMERA_OFF)
        image, number = video.wait(after, NEW_FRAME)
        frame = whole(image)
        if frame is None or not room.connected:
            raise Refused(CAMERA_LOST)
        height, width = room.main_size or frame.shape[:2]
        shown = stretch(frame, width / height)
        entities = self.entities[slug]
        if entities.marks_on and entities.boxes:
            shown = shown.copy() if shown is frame else shown
            high, wide = shown.shape[:2]
            for x, y, w, h in entities.boxes:
                corners = [(int(px * wide / 100), int(py * high / 100)) for px, py in ((x, y), (x + w, y + h))]
                cv2.rectangle(shown, corners[0], corners[1], GREEN, 2)
        done, jpeg = cv2.imencode('.jpg', shown, [cv2.IMWRITE_JPEG_QUALITY, 80])
        if not done:
            raise Refused(t('Não foi possível preparar a imagem'))
        return jpeg.tobytes(), number

    def switch(self, request) -> dict:
        """Liga ou desliga um botão de uma câmera (ou o geral, sem ambiente), como o interruptor do HA."""
        if not isinstance(request, dict) or not isinstance(request.get('on'), bool):
            raise Refused(t('Pedido inválido'))
        slug, on = request.get('room'), request['on']
        if slug is None:
            saved = self.pub.turn_all(on)
        else:
            self._room(slug)
            entities = self.entities[slug]
            switch = next((s for s in entities.switches() if s.command == request.get('command')), None)
            if switch is None:
                raise Refused(t('Esta câmera não tem esse botão'))
            saved = entities.turn(switch, on)
        return {**self.status(), 'warning': '' if saved else NOT_SAVED}

    def _room(self, slug) -> RoomVideo:
        room = self.rooms.get(slug) if isinstance(slug, str) else None
        if room is None:
            raise Refused(t('Ambiente não encontrado'))
        return room

    def image(self, slug) -> dict:
        """A imagem de agora, com a região dela."""
        room = self._room(slug)
        if room.engine.seen is None or not room.on or not room.connected:
            raise Refused(t('Sem imagem agora: o reconhecimento está desligado ou a câmera está indisponível'))
        frame, aspect = room.engine.seen
        done, jpeg = cv2.imencode('.jpg', stretch(frame, aspect), [cv2.IMWRITE_JPEG_QUALITY, 85])
        if not done:
            raise Refused(t('Não foi possível preparar a imagem'))
        shown = secrets.token_hex(8)
        self.views[shown] = slug, View.of(frame)
        while len(self.views) > KEPT_VIEWS:
            del self.views[next(iter(self.views))]
        return {'id': shown, 'jpeg': base64.b64encode(jpeg.tobytes()).decode(), **self._region(room)}

    @staticmethod
    def _zone(room: RoomVideo) -> dict:
        """O que a página desenha sobre a imagem."""
        exclusion = room.engine.exclusion
        return {'cells': sorted(exclusion.cells), 'color': INVALID_COLOR if exclusion.invalid else REGION_COLOR}

    def _region(self, room: RoomVideo) -> dict:
        exclusion = room.engine.exclusion
        return {**self._zone(room), 'text': REGION_TEXTS[exclusion.state][1], 'invalid': exclusion.invalid,
                'checking': exclusion.state == WAITING}

    def state(self, slug) -> dict:
        return self._region(self._room(slug))

    def save(self, request) -> dict:
        """Guarda a região marcada (sem quadradinhos: apaga)."""
        if not isinstance(request, dict):
            raise Refused(t('Pedido inválido'))
        slug = request.get('room')
        room = self._room(slug)
        try:
            cells = valid_cells(request.get('cells'))
        except ValueError:
            raise Refused(t('Pedido inválido')) from None
        view = None
        if cells:
            shown, view = self.views.get(str(request.get('id')), (None, None))
            if view is None or shown != slug:
                raise Refused(t('A imagem está desatualizada. Atualize a imagem e marque novamente'))
            if not view.usable:
                raise Refused(t('Imagem escura ou com poucos detalhes: não seria possível detectar o movimento da câmera. Tente com mais luz'))
        exclusion = room.engine.exclusion
        old = exclusion.cells, exclusion.view
        again = exclusion.invalid and exclusion.cells == frozenset(cells)  # botão Revalidar: a mesma região, na imagem de agora
        exclusion.set(cells, view)
        saved = {**self.saved, slug: exclusion.to_json()}
        if exclusion.state == NONE:
            del saved[slug]
        if not storage.save_regions(saved):
            exclusion.set(*old)
            raise Refused(t('Não foi possível gravar. Verifique o espaço em disco. Nenhuma alteração foi feita'))
        self.saved = saved
        done = 'apagada' if not cells else f'{"revalidada" if again else "marcada"}: {len(exclusion.cells)} quadradinhos'
        note(f'[{room.camera.room}] Região de exclusão {done}')
        return self._region(room) if cells else {**self._region(room), 'text': t('Região apagada.')}

    # ------------------------------------------------------- servidor ---
    def ask(self, job: Callable[[], Answer]) -> Answer:
        """Chamado por outra linha de execução: espera o laço principal fazer."""
        answer: Future = Future()
        self.jobs.put((answer, job))
        try:
            return answer.result(ANSWER)
        except TimeoutError:
            answer.cancel()
            raise Refused(t('O App está ocupado. Tente novamente')) from None

    def start(self, address: tuple[str, int] = ('0.0.0.0', PORT), allowed: str = SUPERVISOR_IP) -> ThreadingHTTPServer | None:
        """Começa a atender. Sem a página, o reconhecimento segue normalmente."""
        handler = type('Handler', (_Handler,), {'panel': self, 'allowed': allowed, 'page': PAGE.read_text(encoding='utf-8'),
                                                'login_page': LOGIN_PAGE.read_text(encoding='utf-8')})
        try:
            server = ThreadingHTTPServer(address, handler)
        except OSError as e:
            log(t('Página do App indisponível: {e}', e=e))
            return None
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, name='página', daemon=True).start()
        return server


class _Handler(BaseHTTPRequestHandler):
    panel: Panel
    allowed: str
    page: str
    login_page: str
    timeout = 15  # s de uma conexão parada

    def log_message(self, *_args) -> None:
        """Os pedidos não vão para o log."""

    def _send(self, code: int, body: bytes, kind: str, number: int | None = None, session: str | None = None) -> None:
        self.send_response(code)
        self._common(kind)
        self.send_header('Content-Length', str(len(body)))
        if number is not None:
            self.send_header('X-Image-Number', str(number))
        if session is not None:
            self.send_header('Set-Cookie', self._cookie(session))
        self.end_headers()
        self.wfile.write(body)

    def _common(self, kind: str) -> None:
        for name, value in (('Content-Type', kind), ('Cache-Control', 'no-store'),
                            ('X-Content-Type-Options', 'nosniff'),
                            ('Content-Security-Policy', "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; style-src 'unsafe-inline'; "
                                                        "script-src 'unsafe-inline'" + ("; frame-ancestors 'none'" if self.panel.access else ''))):
            self.send_header(name, value)

    def _json(self, code: int, content: dict, session: str | None = None) -> None:
        language = self._language()
        if 'page' in content:
            content = {**content, 'page': f'{content["page"]}-{language}'}  # com outro idioma, a página aberta se recarrega
        self._send(code, json.dumps(translated(content, language)).encode(), 'application/json', session=session)

    def _page(self, html: str) -> None:
        self._send(200, page_in(html, self._language()).encode(), 'text/html; charset=utf-8')

    def _language(self) -> str:
        return self.panel.languages.of(self.headers.get('Accept-Language'))

    # -------------------------------------------- login do modo avulso ---
    def _cookie(self, session: str) -> str:
        """Fora do alcance do JavaScript e de outros sites. Vazio: apaga."""
        secure = '; Secure' if self.headers.get('X-Forwarded-Proto') == 'https' else ''
        return f'{COOKIE}={session}; Path=/; Max-Age={SESSION if session else 0}; HttpOnly; SameSite=Strict{secure}'

    def _session(self) -> str:
        for part in self.headers.get('Cookie', '').split(';'):
            name, _, value = part.strip().partition('=')
            if name == COOKIE:
                return value
        return ''

    def _enter(self, access: Access, path: str) -> bool:
        """O que responde sem sessão (GET). True: já respondido."""
        if path == 'api/login':
            self._json(200, access.form())
        elif access.valid(self._session()):
            return False
        elif path == '':
            self._page(self.login_page)
        else:
            self._json(401, {'error': t('Entre novamente')})
        return True

    def _account(self, access: Access, path: str, request) -> None:
        """Entrar, sair e trocar a senha. Não passa pelo laço principal: o cálculo da senha atrasaria as câmeras."""
        address = self.client_address[0]
        if path == 'api/login':
            self._json(200, {'message': ''}, access.enter(request, address))
        elif path == 'api/password':
            self._json(200, {'message': t('Senha alterada. As outras sessões foram encerradas')}, access.change(request, address))
        else:
            access.leave(self._session())
            self._json(200, {'message': ''}, '')

    def _answer(self, job: Callable[[], dict]) -> None:
        self._reply(lambda: self._json(200, self.panel.ask(job)))

    def _reply(self, action: Callable[[], None]) -> None:
        try:
            action()
        except (ConnectionError, TimeoutError):
            pass  # a página foi fechada no meio
        except Refused as e:
            self._json(409, {'error': e.args[0]})
        except Exception as e:  # noqa: BLE001 - um pedido com problema não derruba a página
            if (text := error_text(t('página do App'), e)) is not None:
                log(text)
            self._json(500, {'error': t('Ocorreu um erro. Consulte o log do App')})

    def _gallery(self) -> PeoplePage:
        if self.panel.gallery is None:
            raise Refused(t('Galeria indisponível'))
        return self.panel.gallery

    def _stats(self, query: dict[str, list[str]]) -> dict:
        if self.panel.stats is None:
            raise Refused(t('Estatísticas indisponíveis'))
        return self.panel.stats.show(*(query.get(name, [''])[0] for name in ('part', 'period', 'room')))

    def _records(self, query: dict[str, list[str]]) -> dict:
        """Os registros de uma tabela (ver facerec/records.py): `table`, `room`, `start` e `end` (segundos desde 1970) e `limit`."""
        history, given = self.panel.history, {name: values[0] for name, values in query.items()}
        if history is None or given.get('table') not in TABLES:
            raise Refused(t('Informe a tabela em "table": {tables}', tables=', '.join(TABLES)))
        try:
            start, end, limit = float(given.get('start', 0)), float(given.get('end', 'inf')), int(given.get('limit', 100))
        except ValueError:
            raise Refused(t('"start", "end" e "limit" precisam ser números')) from None
        return history.records(given['table'], given.get('room', ''), start, end, limit)

    def _config(self) -> ConfigPage:
        if self.panel.config is None:
            raise Refused(t('Ajustes indisponíveis'))
        return self.panel.config

    def _photo(self, ident: str) -> None:
        self._send(200, self.panel.ask(lambda: self._gallery().photo(ident)), 'image/jpeg')

    def _video(self, slug: str) -> None:
        try:
            with self.panel.video(slug) as video:
                self.send_response(200)
                self._common('video/mp4')
                self.send_header('X-Codec', video.codec)
                self.end_headers()
                for data in video.pieces():
                    if not self.panel.rooms[slug].on or (self.panel.access is not None and not self.panel.access.valid(self._session())):
                        return
                    self.wfile.write(data)
        except NoVideo as e:
            raise Refused(t('Vídeo indisponível: {reason}', reason=e.args[0])) from None

    def _guided_video(self, ident: str) -> None:
        """O vídeo do Juntar amostras, inteiro ou o trecho pedido. Lido aos poucos: pode ter centenas de MB."""
        path = self.panel.ask(lambda: self._gallery().video(ident))
        try:
            file = path.open('rb')
        except FileNotFoundError:  # venceu agora
            raise Refused(t('O vídeo não está mais disponível')) from None
        with file:
            size = os.fstat(file.fileno()).st_size
            try:
                part = byte_range.asked(self.headers.get('Range'), size)
            except ValueError:
                self.send_response(416)
                self._common('text/plain')
                self.send_header('Content-Range', f'bytes */{size}')
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            start, end = part or (0, size - 1)
            self.send_response(206 if part else 200)
            self._common('video/mp4')
            self.send_header('Accept-Ranges', 'bytes')
            self.send_header('Content-Length', str(end - start + 1))
            if part:
                self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
            self.end_headers()
            file.seek(start)
            left = end - start + 1
            while left and (data := file.read(min(left, 256 * 1024))):
                self.wfile.write(data)
                left -= len(data)

    def _live(self, slug: str, after: int) -> None:
        jpeg, number = self.panel.live(slug, after)
        self._send(200, jpeg, 'image/jpeg', number)

    def _blocked(self) -> bool:
        if self.panel.access is not None:
            return False
        groups = self.headers.get(GROUPS)
        if self.client_address[0] != self.allowed:
            reason = t('Abra pelo Home Assistant')
        elif groups is None:
            reason = OLD_SUPERVISOR
        elif ADMINS not in (g.strip() for g in groups.split(',')):
            reason = NOT_ADMIN
        else:
            return False
        if urlsplit(self.path).path.strip('/'):
            self._json(403, {'error': reason})
        else:
            self._send(403, translated(reason, self._language()).encode(), 'text/plain; charset=utf-8')
        return True

    def do_GET(self) -> None:  # noqa: N802 - nome exigido pelo http.server
        if self._blocked():
            return
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        path = url.path.strip('/')
        if self.panel.access is not None and self._enter(self.panel.access, path):
            return
        self._open(path, query)

    def _open(self, path: str, query: dict[str, list[str]]) -> None:
        slug, ident = query.get('room', [''])[0], query.get('id', [''])[0]
        if path == '':
            self._page(self.page)
        elif path == 'api/status':
            self._answer(self.panel.status)
        elif path == 'api/live':
            after = query.get('after', [''])[0]
            self._reply(lambda: self._live(slug, int(after) if after.isdecimal() else 0))
        elif path == 'api/video':
            self._reply(lambda: self._video(slug))
        elif path == 'api/guided-video':
            self._reply(lambda: self._guided_video(ident))
        elif path == 'api/boxes':
            self._reply(lambda: self._json(200, self.panel.boxes(slug, query.get('version', [''])[0])))
        elif path == 'api/faces':
            self._reply(lambda: self._json(200, self.panel.faces(slug, query.get('version', [''])[0])))
        elif path == 'api/settings':
            self._answer(lambda: self._config().tuning())
        elif path == 'api/camera':
            self._answer(lambda: self._config().camera(slug))
        elif path == 'api/history':
            kind, limit = query.get('kind', [''])[0], query.get('limit', [''])[0]
            self._answer(lambda: self.panel.past(slug, kind, limit))
        elif path == 'api/stats':  # só lê o banco: fora do laço principal, para não atrasar o reconhecimento
            self._reply(lambda: self._json(200, self._stats(query)))
        elif path == 'api/records':
            self._reply(lambda: self._json(200, self._records(query)))
        elif path == 'api/people':
            self._answer(lambda: self._gallery().overview(query.get('search', [''])[0], query.get('limit', [''])[0]))
        elif path == 'api/person':
            self._answer(lambda: self._gallery().person(ident))
        elif path == 'api/join':
            self._answer(lambda: self._gallery().join(ident, query))
        elif path == 'api/photo':
            self._reply(lambda: self._photo(ident))
        elif path == 'api/image':
            self._answer(lambda: self.panel.image(slug))
        elif path == 'api/state':
            self._answer(lambda: self.panel.state(slug))
        else:
            self._json(404, {'error': t('Página não encontrada')})

    def do_POST(self) -> None:  # noqa: N802
        try:
            size = int(self.headers.get('Content-Length', ''))
        except ValueError:
            size = -1
        # lido antes de qualquer resposta: recusar com o corpo por ler derruba a conexão, e a página não recebe o motivo
        body = self.rfile.read(min(max(size, 0), 4 * MAX_BODY))
        if self._blocked():
            return
        if not 0 <= size <= MAX_BODY or self.headers.get_content_type() != 'application/json':
            self._json(400, {'error': t('Pedido inválido')})
            return
        try:
            request = json.loads(body)
        except ValueError:
            self._json(400, {'error': t('Pedido inválido')})
            return
        path, access = urlsplit(self.path).path.strip('/'), self.panel.access
        if access is not None and path != 'api/login' and not access.valid(self._session()):
            self._json(401, {'error': t('Entre novamente')})
        elif access is not None and path in ('api/login', 'api/password', 'api/logout'):
            self._reply(lambda: self._account(access, path, request))
        else:
            self._command(path, request)

    def _command(self, path: str, request) -> None:
        if path == 'api/region':
            self._answer(lambda: self.panel.save(request))
        elif path == 'api/person':
            self._answer(lambda: self._gallery().command(request))
        elif path == 'api/settings':
            self._answer(lambda: self._config().tune(request))
        elif path == 'api/camera':
            self._answer(lambda: self._config().save_camera(request))
        elif path == 'api/camera/delete':
            self._answer(lambda: self._config().delete_camera(request))
        elif path == 'api/camera/test':
            self._reply(lambda: self._json(200, self._config().test(request)))
        elif path == 'api/switch':
            self._answer(lambda: self.panel.switch(request))
        elif path == 'api/step':
            self._answer(lambda: self.panel.choose_step(request))
        elif path == 'api/move':
            self._reply(lambda: self._json(200, self.panel.move(request)))
        else:
            self._json(404, {'error': t('Página não encontrada')})
