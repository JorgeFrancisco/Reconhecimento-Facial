"""Página do App dentro do HA (ingress): quem está em cada ambiente, os botões de cada câmera e a região de exclusão.

O login é o do HA. O servidor só responde ao Supervisor, que é quem repassa a página. Os pedidos são atendidos pelo
laço principal (`tick`), como os botões do MQTT: nada do motor muda no meio da análise de um quadro.

A imagem sai da memória direto para a página e nunca é gravada.
"""

from __future__ import annotations

import base64
import json
import queue
import secrets
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import Future
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import cv2

from facerec.exclusion import COLUMNS, LOST, NONE, ON, ROWS, TURNED, WAITING, valid_cells
from facerec.log import error_text, log
from facerec.room import RoomVideo
from facerec.vision.dual import stretch
from facerec.vision.view import View

from . import storage
from .mqtt import Publisher, Room

PORT = 8099  # ingress_port do config.yaml (é o padrão do HA)
SUPERVISOR_IP = '172.30.32.2'
ANSWER = 10.0  # s de espera pelo laço principal
MAX_BODY = 64 * 1024
KEPT_VIEWS = 8  # imagens mostradas há pouco: a região vale para a que a pessoa viu, não para a de quando ela salvou
PAGE = Path(__file__).with_name('panel.html')


# situação da região: (no cartão da câmera, na tela da região)
REVALIDATE = 'Se os quadradinhos estiverem sobre o lugar certo, aperte Revalidar região. Caso contrário, marque uma nova região.'
REGION_TEXTS = {
    NONE: ('Nenhuma', 'Nenhuma região marcada neste ambiente.'),
    ON: ('Válida', 'Região válida.'),
    WAITING: ('Conferindo', 'Conferindo se a região salva é válida. Isso leva até 30 segundos.'),
    TURNED: ('Inválida: câmera movida', f'A região salva não é válida: a câmera foi movida. {REVALIDATE}'),
    LOST: ('Inválida', f'A região salva não é válida: a imagem atual não corresponde à da marcação. {REVALIDATE}'),
}
NOT_SAVED = 'Alterado, mas não foi possível gravar: o ajuste vale até o App reiniciar. Verifique o espaço em disco.'


class Refused(Exception):
    """Pedido que não dá para atender: a mensagem vai para a página."""


class Panel:
    def __init__(self, rooms: Sequence[RoomVideo], pub: Publisher, people: Callable[[str], list[dict]],
                 confirm_people: bool = True) -> None:
        self.rooms = {room.camera.slug: room for room in rooms}
        self.pub, self.people, self.confirm_people = pub, people, confirm_people
        self.entities: dict[str, Room] = {room.slug: room for room in pub.rooms}
        self.jobs: queue.SimpleQueue[tuple[Future, Callable[[], dict]]] = queue.SimpleQueue()
        self.views: dict[str, tuple[str, View]] = {}  # imagem mostrada -> (ambiente, pontos dela)
        self.saved = storage.load_regions()
        for slug, room in self.rooms.items():
            if slug in self.saved:
                try:
                    room.engine.exclusion.load(self.saved[slug])
                except (ValueError, KeyError, TypeError):
                    log(f'Região de exclusão {room.camera.of_room} ilegível: marque novamente na página do App')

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
            'columns': COLUMNS, 'rows': ROWS, 'general': {'label': 'Reconhecimento em todas as câmeras', 'on': self.pub.all_on},
            'alerts': [{'room': slug, 'text': f'{self.rooms[slug].camera.room}: a região de exclusão não é válida.'}
                       for slug, entities in self.entities.items() if entities.region_warning],
            'rooms': [self._status(slug, room) for slug, room in self.rooms.items()],
        }

    def _status(self, slug: str, room: RoomVideo) -> dict:
        entities = self.entities[slug]
        who, light = entities.shown
        camera = 'Câmera desligada' if not room.on else 'Câmera conectada' if room.connected else 'Câmera sem imagem'
        return {
            'slug': slug, 'name': room.camera.room, 'who': who or 'Aguardando', 'people': self.people(slug),
            'camera': camera, 'details': [camera, light] if room.on and light else [camera],
            'region': REGION_TEXTS[room.engine.exclusion.state][0],
            'switches': [{'command': s.command, 'label': s.label, 'on': entities.is_on(s),
                          'note': 'Desligado nas opções do App' if s.command == 'confirmar' and not self.confirm_people else ''}
                         for s in entities.switches()],
        }

    def switch(self, request) -> dict:
        """Liga ou desliga um botão de uma câmera (ou o geral, sem ambiente), como o interruptor do HA."""
        if not isinstance(request, dict) or not isinstance(request.get('on'), bool):
            raise Refused('Pedido inválido')
        slug, on = request.get('room'), request['on']
        if slug is None:
            saved = self.pub.turn_all(on)
        else:
            self._room(slug)
            entities = self.entities[slug]
            switch = next((s for s in entities.switches() if s.command == request.get('command')), None)
            if switch is None:
                raise Refused('Esta câmera não tem esse botão')
            saved = entities.turn(switch, on)
        return {**self.status(), 'warning': '' if saved else NOT_SAVED}

    def _room(self, slug) -> RoomVideo:
        room = self.rooms.get(slug) if isinstance(slug, str) else None
        if room is None:
            raise Refused('Ambiente não encontrado')
        return room

    def image(self, slug) -> dict:
        """A imagem de agora, com a região dela."""
        room = self._room(slug)
        if room.engine.seen is None or not room.on or not room.connected:
            raise Refused('Sem imagem agora: o reconhecimento está desligado ou a câmera está indisponível')
        frame, aspect = room.engine.seen
        done, jpeg = cv2.imencode('.jpg', stretch(frame, aspect), [cv2.IMWRITE_JPEG_QUALITY, 85])
        if not done:
            raise Refused('Não foi possível preparar a imagem')
        shown = secrets.token_hex(8)
        self.views[shown] = slug, View.of(frame)
        while len(self.views) > KEPT_VIEWS:
            del self.views[next(iter(self.views))]
        return {'id': shown, 'jpeg': base64.b64encode(jpeg.tobytes()).decode(), **self._region(room)}

    @staticmethod
    def _region(room: RoomVideo) -> dict:
        exclusion = room.engine.exclusion
        return {'cells': sorted(exclusion.cells), 'text': REGION_TEXTS[exclusion.state][1], 'invalid': exclusion.invalid,
                'checking': exclusion.state == WAITING}

    def state(self, slug) -> dict:
        return self._region(self._room(slug))

    def save(self, request) -> dict:
        """Guarda a região marcada (sem quadradinhos: apaga)."""
        if not isinstance(request, dict):
            raise Refused('Pedido inválido')
        slug = request.get('room')
        room = self._room(slug)
        try:
            cells = valid_cells(request.get('cells'))
        except ValueError as e:
            raise Refused(f'Pedido inválido: {e}') from None
        view = None
        if cells:
            shown, view = self.views.get(str(request.get('id')), (None, None))
            if view is None or shown != slug:
                raise Refused('A imagem está desatualizada. Atualize a imagem e marque novamente')
            if not view.usable:
                raise Refused('Imagem escura ou com poucos detalhes: não seria possível detectar o movimento da câmera. Tente com mais luz')
        exclusion = room.engine.exclusion
        old = exclusion.cells, exclusion.view
        again = exclusion.invalid and exclusion.cells == frozenset(cells)  # botão Revalidar: a mesma região, na imagem de agora
        exclusion.set(cells, view)
        saved = {**self.saved, slug: exclusion.to_json()}
        if exclusion.state == NONE:
            del saved[slug]
        if not storage.save_regions(saved):
            exclusion.set(*old)
            raise Refused('Não foi possível gravar. Verifique o espaço em disco. Nenhuma alteração foi feita')
        self.saved = saved
        done = 'apagada' if not cells else f'{"revalidada" if again else "marcada"}: {len(exclusion.cells)} quadradinhos'
        log(f'[{room.camera.room}] Região de exclusão {done}')
        return self._region(room) if cells else {**self._region(room), 'text': 'Região apagada.'}

    # ------------------------------------------------------- servidor ---
    def ask(self, job: Callable[[], dict]) -> dict:
        """Chamado por outra linha de execução: espera o laço principal fazer."""
        answer: Future = Future()
        self.jobs.put((answer, job))
        try:
            return answer.result(ANSWER)
        except TimeoutError:
            answer.cancel()
            raise Refused('O App está ocupado. Tente novamente') from None

    def start(self, address: tuple[str, int] = ('0.0.0.0', PORT), allowed: str = SUPERVISOR_IP) -> ThreadingHTTPServer | None:
        """Começa a atender. Sem a página, o reconhecimento segue normalmente."""
        handler = type('Handler', (_Handler,), {'panel': self, 'allowed': allowed, 'page': PAGE.read_bytes()})
        try:
            server = ThreadingHTTPServer(address, handler)
        except OSError as e:
            log(f'Página do App indisponível: {e}')
            return None
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, name='página', daemon=True).start()
        return server


class _Handler(BaseHTTPRequestHandler):
    panel: Panel
    allowed: str
    page: bytes
    timeout = 15  # s de uma conexão parada

    def log_message(self, *_args) -> None:
        """Os pedidos não vão para o log."""

    def _send(self, code: int, body: bytes, kind: str) -> None:
        self.send_response(code)
        for name, value in (('Content-Type', kind), ('Content-Length', str(len(body))), ('Cache-Control', 'no-store'),
                            ('X-Content-Type-Options', 'nosniff'),
                            ('Content-Security-Policy', "default-src 'self'; img-src data:; style-src 'unsafe-inline'; "
                                                        "script-src 'unsafe-inline'")):
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, content: dict) -> None:
        self._send(code, json.dumps(content).encode(), 'application/json')

    def _answer(self, job: Callable[[], dict]) -> None:
        try:
            self._json(200, self.panel.ask(job))
        except Refused as e:
            self._json(409, {'error': str(e)})
        except Exception as e:  # noqa: BLE001 - um pedido com problema não derruba a página
            if (text := error_text('página do App', e)) is not None:
                log(text)
            self._json(500, {'error': 'Ocorreu um erro. Consulte o log do App'})

    def _blocked(self) -> bool:
        if self.client_address[0] == self.allowed:
            return False
        self._json(403, {'error': 'Abra pelo Home Assistant'})
        return True

    def do_GET(self) -> None:  # noqa: N802 - nome exigido pelo http.server
        if self._blocked():
            return
        url = urlsplit(self.path)
        path, slug = url.path.strip('/'), parse_qs(url.query).get('room', [''])[0]
        if path == '':
            self._send(200, self.page, 'text/html; charset=utf-8')
        elif path == 'api/status':
            self._answer(self.panel.status)
        elif path == 'api/image':
            self._answer(lambda: self.panel.image(slug))
        elif path == 'api/state':
            self._answer(lambda: self.panel.state(slug))
        else:
            self._json(404, {'error': 'Página não encontrada'})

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
            self._json(400, {'error': 'Pedido inválido'})
            return
        try:
            request = json.loads(body)
        except ValueError:
            self._json(400, {'error': 'Pedido inválido'})
            return
        path = urlsplit(self.path).path.strip('/')
        if path == 'api/region':
            self._answer(lambda: self.panel.save(request))
        elif path == 'api/switch':
            self._answer(lambda: self.panel.switch(request))
        else:
            self._json(404, {'error': 'Página não encontrada'})
