"""Aba Pessoas da página do App: galeria, ficha de cada pessoa, pessoa nova, amostras suspeitas e pares parecidos.

Monta o que a página mostra, com os textos prontos, e faz o que os botões pedem. Os comandos são os mesmos do painel do
HA (hub.py). Tudo roda no laço principal.
"""

from __future__ import annotations

import secrets
import time
from typing import TYPE_CHECKING

from facerec import guided, photo_swap
from facerec.config import clean_name
from facerec.gallery import MIN_PHOTO_SCORE, Identity
from facerec.gallery.sample import rooms_text, sample_rows, sides_count
from facerec.render import row_color
from facerec.vision.light import LOW, NORMAL
from facerec.vision.quality import GOOD_PHOTO_SCORE, photo_label

from . import mode

if TYPE_CHECKING:
    from .__main__ import HomeAssistantApp

SAMPLE_COLUMNS = {'data': 'Data', 'ambiente': 'Ambiente', 'entrada': 'Origem', 'luz': 'Luminosidade', 'rosto_px': 'Rosto (px)',
                  'lateral': 'Lateral (°)', 'vertical': 'Vertical (°)', 'brilho': 'Brilho', 'qualidade': 'Qualidade'}
NEW = 'nova'  # no lugar do ID: a foto da pessoa nova
KNOWN_TEXT = ('Se for alguém da galeria, escolha a pessoa. Aproveite as amostras somente se tiver certeza de quem é e o rosto estiver visível na foto. '
              'As que parecerem de outra pessoa ficam suspensas.')
KNOWN_BUTTONS = [{'label': 'É esta pessoa: aproveitar amostras', 'keep': True}, {'label': 'É esta pessoa: descartar amostras', 'keep': False}]
GONE = 'Este cadastro não existe mais'


class Refused(Exception):
    """Pedido que não dá para atender: a mensagem vai para a página."""


def _when(at: float | None) -> str:
    return time.strftime('%d/%m/%Y %H:%M', time.localtime(at)) if at else 'Nunca'


def _amount(n: int, one: str, many: str) -> str:
    return f'{n} {one if n == 1 else many}'


RECORD_NOTE = f'Fica guardado por 1 hora na pasta {"videos, junto dos dados do App" if mode.STANDALONE else "Mídia do Home Assistant"}'
PHOTO_TIP = (f'A nota vai de 0 a 1000. Boa: {GOOD_PHOTO_SCORE:.0f} ou mais. Aceitável: de {MIN_PHOTO_SCORE:.0f} a {GOOD_PHOTO_SCORE - 1:.0f}. '
             f'Ruim: menos de {MIN_PHOTO_SCORE:.0f}. Contam a nitidez, a luz, o tamanho do rosto, estar de frente e com os olhos abertos.')


class PeoplePage:
    def __init__(self, app: HomeAssistantApp) -> None:
        self.app, self.hub, self.gallery, self.tasks = app, app.hub, app.gallery, app.tasks
        self._offer: tuple[object, str] = None, ''  # pessoa nova mostrada e o código dela
        self.actions = {
            'rename': lambda r: self.hub.rename(self._id(r), self._text(r, 'name')),
            'delete': lambda r: self.app.delete_person(self.hub.delete, self._text(r, 'name'), self._id(r)),
            'was_person': lambda r: self.app.delete_person(
                lambda ident, person: self.hub.was_person(ident, person, r.get('keep') is True), self._text(r, 'person'), self._id(r)),
            'restore': lambda r: self.hub.restore_suspended(self._text(r, 'choice')),
            'different': lambda r: self.hub.set_different(self._text(r, 'choice'), True),
            'undo_different': lambda r: self.hub.set_different(self._text(r, 'choice'), False),
            'enroll': self._enroll,
            'new_was_person': self._new_was_person,
            'room': self._choose_room,
            'guided_start': self._guided_start,
            'guided_stop': lambda r: self._told('guided', self.hub.stop_guided()),
            'guided_cancel': lambda r: self._told('guided', self.app.cancel_guided()),
            'video_delete': lambda r: self.app.delete_video(self._id(r)),
            'photo_start': self._photo_start,
            'photo_stop': lambda r: self._told('photo', self.hub.photo_swap.stop()),
            'photo_cancel': lambda r: self._told('photo', self.hub.cancel_photo_swap()),
        }

    # ------------------------------------------------------------ pedidos ---
    def command(self, request) -> dict:
        """Um botão da página. Devolve a mensagem e se a pessoa continua cadastrada."""
        action = self.actions.get(str(request.get('action'))) if isinstance(request, dict) else None
        if action is None:
            raise Refused('Pedido inválido')
        message = action(request)
        ident = request.get('id')
        return {'message': message, 'gone': isinstance(ident, str) and self.gallery.get(ident) is None}

    @staticmethod
    def _text(request: dict, key: str) -> str:
        value = request.get(key)
        return value[:300] if isinstance(value, str) else ''

    def _identity(self, ident: str) -> Identity:
        identity = self.gallery.get(ident) if ident else None
        if identity is None:
            raise Refused(GONE)
        return identity

    def _id(self, request: dict) -> str:
        return self._identity(self._text(request, 'id')).id

    def _told(self, what: str, message: str) -> str:
        setattr(self.tasks, f'{what}_text', message)  # a ficha da pessoa continua mostrando
        return message

    def _same_offer(self, request: dict) -> None:
        candidate, key = self._offer
        if candidate is None or candidate is not self.hub.enrollment.candidate or key != request.get('offer'):
            raise Refused('A pessoa nova mudou. Confira a foto antes de cadastrar')  # o nome iria para outra pessoa

    def _new_was_person(self, request: dict) -> str:
        self._same_offer(request)
        candidate = self.hub.enrollment.candidate
        keep, person = request.get('keep') is True, self._text(request, 'person')
        if candidate is not None and candidate.identity is not None:  # já guardado como visitante: sai da galeria
            return self.app.delete_person(lambda ident, who: self.hub.was_person(ident, who, keep), person, candidate.identity.id)
        return self.hub.new_was_person(person, keep)

    def _enroll(self, request: dict) -> str:
        self._same_offer(request)
        self.tasks.enroll_name = clean_name(self._text(request, 'name'))
        self.app.enroll()
        return self.hub.enrollment.status

    def _room(self, request: dict) -> str:
        slug = self._text(request, 'room')
        for camera in self.app.settings.cameras:
            if camera.slug == slug:
                return camera.room
        raise Refused('Ambiente não encontrado')

    def _busy(self) -> bool:
        return self.hub.guided.capture is not None or self.hub.photo_swap.swap is not None

    def _choose_room(self, request: dict) -> str:
        room = self._room(request)
        if room != self.tasks.room:
            if self._busy():
                raise Refused('A câmera não pode ser trocada com uma tarefa em andamento')
            self.tasks.choose_room(room)
        return ''

    def _guided_start(self, request: dict) -> str:
        ident = self._id(request)
        self._choose_room(request)
        self.tasks.choose_guided(request.get('seconds'), request.get('record') is True)
        return self._told('guided', self.app.start_guided(ident))

    def _photo_start(self, request: dict) -> str:
        ident = self._id(request)
        self._choose_room(request)
        self.tasks.choose_photo(request.get('seconds'))
        return self._told('photo', self.app.swap_photo(ident))

    def photo(self, ident: str) -> bytes:
        candidate = self.hub.enrollment.candidate
        jpeg = (candidate.photo if candidate else None) if ident == NEW else self.gallery.photo(self._identity(ident))
        if not jpeg:
            raise Refused('Sem foto')
        return jpeg

    # ------------------------------------------------------------- galeria ---
    def overview(self) -> dict:
        people = sorted(self.gallery.identities, key=lambda i: (not self.gallery.has_name(i), self.gallery.display_name(i).casefold(), i.created_at))
        return {'people': [self._card(i) for i in people], 'empty': 'Nenhuma pessoa cadastrada', 'offer': self._new_person(),
                'offer_status': self.hub.enrollment.status, 'suspects': self._suspects(), 'suspended': self._suspended(), 'pairs': self._pairs()}

    def _card(self, identity: Identity) -> dict:
        row = self.app.person_row(self.gallery.display_name(identity), '')
        blue, green, red = row_color(row)
        return {
            'id': identity.id, 'name': row.name, 'color': f'#{red:02x}{green:02x}{blue:02x}',
            # muda quando a foto muda: a página só a busca de novo nesse caso
            'photo': f'{identity.photo_score:.2f}' if self.gallery.has_photo(identity) else '',
            'lines': [_amount(len(identity.all_prototypes), 'amostra', 'amostras'), f'Último reconhecimento: {self._last(identity)}'],
        }

    @staticmethod
    def _last(identity: Identity) -> str:
        return _when(identity.last_seen) + (f' ({identity.last_room})' if identity.last_seen and identity.last_room else '')

    def _new_person(self) -> dict | None:
        candidate = self.hub.enrollment.candidate if self.hub.enrollment.active else None  # antes da oferta, ainda está juntando
        if candidate is None:
            self._offer = None, ''
            return None
        if candidate is not self._offer[0]:
            self._offer = candidate, secrets.token_hex(8)
        jpeg = candidate.photo
        return {'key': self._offer[1], 'name': self.tasks.enroll_name, 'photo': str(hash(jpeg)) if jpeg else '', 'known': self._known()}

    def _known(self) -> dict | None:
        """As opções de "já é cadastrada"; None se não houver ninguém com nome."""
        named = [{'id': i.id, 'name': f'{self.gallery.display_name(i)} ({i.id})'} for i in self.gallery.identities if self.gallery.has_name(i)]
        return {'title': 'Já é cadastrada', 'text': KNOWN_TEXT, 'people': named, 'buttons': KNOWN_BUTTONS} if named else None

    def waiting(self) -> dict | None:
        """Cartão da aba Agora: quem espera um nome. Fica até alguém resolver, mesmo depois que a oferta de cadastro encerra."""
        candidate, offer = self.hub.enrollment.candidate, self._new_person()
        shown = candidate.identity if offer and candidate else None
        others = sorted((i for i in self.gallery.identities if not self.gallery.has_name(i) and i is not shown),
                        key=lambda i: -(i.last_seen or i.created_at or 0))
        if offer:
            card = {'title': 'Pessoa nova para cadastrar', 'text': self.hub.enrollment.status, 'photo_id': NEW, 'photo': offer['photo'], 'open': ''}
        elif others:
            first = others.pop(0)
            card = {'title': 'Visitante sem nome', 'text': f'Último reconhecimento: {self._last(first)}', 'photo_id': first.id,
                    'photo': self._card(first)['photo'], 'open': first.id}
        else:
            return None
        more = f'Mais {_amount(len(others), "visitante", "visitantes")} sem nome na aba Pessoas' if others else ''
        return {**card, 'more': more, 'button': 'Informar quem é'}

    def _suspects(self) -> list[dict]:
        found = sorted(self.hub.suspects.alerts.values(), key=lambda a: -a['desde'])
        return [{'title': f'{a["pessoa"]} ({a["id"]})', 'lines': [
            ': '.join(filter(None, (a['tipo'], a['parece']))), *a['evidencias'], *(a[k] for k in ('atencao', 'nao_suspensa') if k in a),
            f'{_amount(len(a["amostras"]), "amostra", "amostras")}, desde {_when(a["desde"])}. Apenas aviso: permanece em uso']} for a in found]

    def _suspended(self) -> list[dict]:
        return [{'title': choice, 'choice': choice, 'lines': [
            f'{records[0].person}: parece {records[0].resembles}', *records[0].evidence, f'Suspensa em {_when(records[0].since)}',
        ] if len(records) == 1 else [_amount(len(records), 'amostra', 'amostras')]}
            for choice, records in self.hub.suspects.suspended_options().items()]

    def _pairs(self) -> list[dict]:
        return [{'title': choice, 'choice': choice, 'action': 'undo_different' if known else 'different',
                 'button': 'Desfazer confirmação' if known else 'São pessoas diferentes',
                 'lines': ['Confirmado: são pessoas diferentes' if known else 'Podem ser a mesma pessoa com dois nomes, ou parentes']}
                for choice, (_, known) in self.hub.suspects.pair_options().items()]

    # --------------------------------------------------------------- ficha ---
    def person(self, ident: str) -> dict:
        identity = self._identity(ident)
        normal, low = identity.prototypes, identity.night_prototypes
        name, named = self.gallery.display_name(identity), self.gallery.has_name(identity)
        day, night, rows = sides_count(normal), sides_count(low), sample_rows(normal, low)
        unknown = len(normal) + len(low) - len(rows)
        return {
            **self._card(identity),
            'facts': [
                {'label': 'Cadastro', 'value': _when(identity.created_at)},
                {'label': 'Último reconhecimento', 'value': self._last(identity)},
                {'label': 'Reconhecimentos', 'value': str(identity.recognitions)},
                {'label': 'Amostras', 'value': str(len(normal) + len(low))},
                {'label': 'Qualidade da foto', 'value': f'{photo_label(identity.photo_score).capitalize()}, nota {int(identity.photo_score)}'
                 if self.gallery.has_photo(identity) else 'Sem foto', 'tip': PHOTO_TIP},
            ],
            'angles': {'head': ['Ângulo', NORMAL, LOW], 'rows': [[side.capitalize(), str(day.get(side, 0)), str(night.get(side, 0))] for side in dict.fromkeys([*day, *night])]},
            'rooms': {'head': ['Ambiente', 'Amostras'], 'rows': [[room[:1].upper() + room[1:], str(n)] for room, n in rooms_text(identity.all_prototypes).items()]},
            'samples': {
                'head': list(SAMPLE_COLUMNS.values()),
                'rows': [['' if v is None else str(v) for v in ({**row, 'luz': NORMAL if row['luz'] == 'normal' else LOW}[k] for k in SAMPLE_COLUMNS)] for row in rows],
                'note': f'{_amount(unknown, "amostra", "amostras")} sem origem registrada' if unknown else '',
            },
            'rename': name if named else '',
            'delete': {'typed': named, 'text': 'O cadastro, as amostras e a foto serão apagados. Não é possível desfazer.'
                       + (f' Para confirmar, digite {name}.' if named else '')},
            'known': None if named else self._known(),
            'first': '' if named else 'nome',  # parte que abre primeiro: em um visitante, dizer quem é
            'camera': {'room': next((c.slug for c in self.app.settings.cameras if c.room == self.tasks.room), ''), 'locked': self._busy(),
                       'rooms': [{'slug': c.slug, 'name': c.room} for c in self.app.settings.cameras]},
            'tasks': [self._guided_task(identity), self._photo_task(identity)],
        }

    def _task(self, key: str, title: str, text: str, owner: Identity | None, identity: Identity, start: str, running: list[dict]) -> dict:
        mine = owner is identity
        buttons = running if mine else [] if owner else [{'action': f'{key}_start', 'label': start, 'main': True}]
        busy = f'Em andamento para {self.gallery.display_name(owner)}' if owner and not mine else ''
        return {'key': key, 'title': title, 'text': text, 'running': mine, 'busy': busy, 'buttons': buttons}

    def _guided_task(self, identity: Identity) -> dict:
        capture = self.hub.guided.capture
        task = self._task('guided', 'Juntar amostras', 'Só esta pessoa deve estar diante da câmera. Mova a cabeça devagar para os lados.',
                          capture.identity if capture else None, identity, 'Juntar amostras',
                          [{'action': 'guided_stop', 'label': 'Parar e guardar', 'main': True}, {'action': 'guided_cancel', 'label': 'Cancelar e descartar'}])
        kept = any(ident == identity.id for ident, _ in self.app.video.kept())
        if kept and not capture:
            task['buttons'].append({'action': 'video_delete', 'label': 'Apagar vídeo'})
        return {**task, 'seconds': self.tasks.guided_seconds,
                'min': guided.MIN_DURATION, 'max': guided.MAX_DURATION, 'left': self.hub.guided.remaining(time.time()) if capture else '',
                'status': self.tasks.guided_text if self.app.task_of['guided'] == identity.id else '',
                'record': {'label': 'Gravar vídeo', 'note': RECORD_NOTE, 'on': self.tasks.record_guided}}

    def _photo_task(self, identity: Identity) -> dict:
        swap = self.hub.photo_swap.swap
        task = self._task('photo', 'Trocar foto', 'Durante o tempo escolhido, a primeira foto aceitável substitui a atual.',
                          swap.identity if swap else None, identity, 'Trocar foto',
                          [{'action': 'photo_stop', 'label': 'Parar', 'main': True}, {'action': 'photo_cancel', 'label': 'Cancelar e voltar foto'}])
        return {**task, 'seconds': self.tasks.photo_seconds,
                'min': photo_swap.MIN_DURATION, 'max': photo_swap.MAX_DURATION,
                'left': self.hub.photo_swap.remaining(time.time()) if swap else '',
                'status': self.tasks.photo_text if self.app.task_of['photo'] == identity.id else '', 'record': None}
