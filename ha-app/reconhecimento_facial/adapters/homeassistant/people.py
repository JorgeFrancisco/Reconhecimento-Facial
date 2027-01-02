"""Aba Pessoas da página do App: galeria, ficha de cada pessoa, pessoa nova, amostras suspeitas e pares parecidos.

Monta o que a página mostra, com os textos prontos, e faz o que os botões pedem. Os comandos são os mesmos do painel do
HA (hub.py). Tudo roda no laço principal.
"""

from __future__ import annotations

import secrets
import time
from pathlib import Path
from typing import TYPE_CHECKING

from facerec import guided, photo_swap
from facerec.config import clean_name
from facerec.gallery import MIN_PHOTO_SCORE, Identity
from facerec.gallery.sample import rooms_text, sample_rows, sides_count
from facerec.render import NO_COLOR, hex_color
from facerec.vision.light import LOW, NORMAL
from facerec.vision.quality import GOOD_PHOTO_SCORE, photo_label

from . import who
from .stats_page import Person
from .who import plain

if TYPE_CHECKING:
    from .__main__ import HomeAssistantApp

SAMPLE_COLUMNS = {'data': 'Data', 'ambiente': 'Ambiente', 'entrada': 'Origem', 'luz': 'Luminosidade', 'rosto_px': 'Rosto (px)',
                  'lateral': 'Lateral (°)', 'vertical': 'Vertical (°)', 'brilho': 'Brilho', 'qualidade': 'Qualidade'}
PAGE = 60  # pessoas mostradas de cada vez
NEW = 'nova'  # no lugar do ID: a foto da pessoa nova
IDENTIFY = 'Informar quem é'
GONE = 'Este cadastro não existe mais'


def short_count(number: int) -> str:
    """Contagem abreviada, só para mostrar: 3600 vira "3,6 mil". Sem arredondar para cima: nunca mostra mais do que houve."""
    if number < 1000:
        return str(number)
    size, unit = (1_000_000, 'milhão' if number < 2_000_000 else 'milhões') if number >= 1_000_000 else (1000, 'mil')
    tenths = number * 10 // size
    return f'{tenths // 10}{f",{tenths % 10}" if tenths % 10 else ""} {unit}'


class Refused(Exception):
    """Pedido que não dá para atender: a mensagem vai para a página."""


def _when(at: float | None) -> str:
    return time.strftime('%d/%m/%Y %H:%M', time.localtime(at)) if at else 'Nunca'


def _amount(n: int, one: str, many: str) -> str:
    return f'{n} {one if n == 1 else many}'


PHOTO_TIP = (f'A nota vai de 0 a 1000. Boa: {GOOD_PHOTO_SCORE:.0f} ou mais. Aceitável: de {MIN_PHOTO_SCORE:.0f} a {GOOD_PHOTO_SCORE - 1:.0f}. '
             f'Ruim: menos de {MIN_PHOTO_SCORE:.0f}. Contam a nitidez, a luz, o tamanho do rosto, estar de frente e com os olhos abertos.')


class PeoplePage:
    def __init__(self, app: HomeAssistantApp) -> None:
        self.app, self.hub, self.gallery, self.tasks = app, app.hub, app.gallery, app.tasks
        self._order: tuple[int, list[tuple[str, Identity]]] = -1, []
        self._offer: tuple[object, str] = None, ''  # pessoa nova mostrada e o código dela
        self.actions = {
            'rename': lambda r: self.hub.rename(self._id(r), self._text(r, 'name')),
            'delete': lambda r: self.app.delete_person(self.hub.delete, self._text(r, 'name'), self._id(r)),
            'was_person': lambda r: self.app.delete_person(
                lambda ident, person: self.hub.was_person(ident, person, r.get('keep') is True), self._text(r, 'person'), self._id(r)),
            'restore': lambda r: self.hub.restore_suspended(self._text(r, 'choice')),
            'different': lambda r: self.hub.set_different(self._text(r, 'choice'), True),
            'undo_different': lambda r: self.hub.set_different(self._text(r, 'choice'), False),
            'identify': self._identify,
            'name_visitor': self._name_visitor,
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
        request.pop('open', None)
        message = action(request)
        ident = request.get('id')
        return {'message': message, 'gone': isinstance(ident, str) and self.gallery.get(ident) is None, 'open': request.get('open', '')}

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
            raise Refused('A pessoa nova mudou. Confira a foto e tente novamente')  # o nome iria para outra pessoa

    def _identify(self, request: dict) -> str:
        """Pessoa nova da oferta: guarda como visitante e abre a ficha dela."""
        self._same_offer(request)
        ident, refusal = self.hub.identify_new()
        if refusal:
            raise Refused(refusal)
        request['open'] = ident
        return ''

    def who(self, ident: str, search: str) -> dict:
        """A aba "Quem é?" de um visitante, com a lista filtrada pela busca."""
        visitor = self._identity(ident)
        if self.gallery.has_name(visitor):
            raise Refused('Este cadastro já tem nome')
        return who.question(self.hub, visitor, search)

    def join(self, ident: str, query: dict[str, list[str]]) -> dict:
        """Com `person`, o que mudaria no cadastro dela; sem, a lista de pessoas, filtrada por `search`."""
        return self.join_preview(ident, query['person'][0]) if 'person' in query else self.who(ident, query.get('search', [''])[0])

    def _name_visitor(self, request: dict) -> str:
        """O visitante é uma pessoa que ainda não está na galeria."""
        identity, name = self._identity(self._text(request, 'id')), clean_name(self._text(request, 'name'))
        if self.gallery.has_name(identity):
            raise Refused('Este cadastro já tem nome')
        taken = next((n for n in map(self.gallery.display_name, self.gallery.identities) if n.casefold() == name.casefold()), None)
        if taken:
            raise Refused(f'{taken} já está na galeria. Escolha essa pessoa na lista para ver o que muda no cadastro')
        candidate = self.hub.enrollment.candidate
        if candidate is None or candidate.identity is not identity:
            return self.hub.rename(identity.id, name)
        self.tasks.enroll_name = name  # a oferta é dele: as amostras juntadas agora também entram
        self.app.enroll()
        return self.hub.enrollment.status

    def join_preview(self, ident: str, person: str) -> dict:
        """O que muda no cadastro da pessoa se o visitante for juntado a ela."""
        visitor, chosen = self._identity(ident), self._identity(person)
        if self.gallery.has_name(visitor) or not self.gallery.has_name(chosen):
            raise Refused('Escolha a pessoa certa na lista')
        return who.consequences(self.hub.preview_join(visitor, chosen), self.gallery.display_name(chosen))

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
    def _sorted(self) -> list[tuple[str, Identity]]:
        """(texto em que a busca procura, pessoa), por nome e com os visitantes no fim. Só é refeito quando o cadastro muda."""
        stamp, people = self._order
        if stamp != (now := self.gallery.index.stamp):
            people = [(f'{plain(self.gallery.display_name(i))} {i.id.casefold()}', i) for i in sorted(self.gallery.identities, key=lambda i: (
                not self.gallery.has_name(i), self.gallery.display_name(i).casefold(), i.created_at))]
            self._order = now, people
        return people

    def overview(self, search: str = '', limit: str = '') -> dict:
        """`search`: parte do nome ou do ID; `limit`: quantas mostrar."""
        everyone, wanted = self._sorted(), plain(search.strip()[:100])
        found = [i for text, i in everyone if wanted in text] if wanted else [i for _, i in everyone]
        shown = found[:int(limit) if limit.isdecimal() and len(limit) < 7 else PAGE]
        total = _amount(len(found), 'pessoa', 'pessoas')
        return {'people': [self._card(i) for i in shown], 'empty': 'Nenhuma pessoa encontrada' if wanted else 'Nenhuma pessoa cadastrada',
                'search': 'Buscar por nome ou ID' if len(everyone) > PAGE else '',
                'total': '' if len(everyone) <= PAGE or not found else f'Mostrando {len(shown)} de {total}' if len(shown) < len(found) else total,
                'more': {'button': 'Mostrar mais', 'limit': len(shown) + PAGE} if len(shown) < len(found) else None, 'offer': self._new_person(),
                'offer_status': self.hub.enrollment.status, 'suspects': self._suspects(), 'suspended': self._suspended(), 'pairs': self._pairs()}

    def colors(self) -> dict[str, str]:
        """Nome e cor de quem está cadastrado."""
        return {self.gallery.display_name(i): hex_color(self.gallery.color(i)) for i in list(self.gallery.identities) if self.gallery.has_name(i)}

    def for_stats(self) -> list[Person]:
        """Quem tem nome, para a aba Estatísticas. Cópia das listas: a página lê fora do laço principal."""
        return [Person(self.gallery.display_name(i), hex_color(self.gallery.color(i)), i.last_seen, i.last_room or '', list(i.prototypes), i.id)
                for i in list(self.gallery.identities) if self.gallery.has_name(i)]

    def _card(self, identity: Identity) -> dict:
        named = self.gallery.has_name(identity)
        return {
            'id': identity.id, 'name': self.gallery.display_name(identity) if named else 'Visitante',
            'color': hex_color(self.gallery.color(identity) if named else NO_COLOR),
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
        return {'key': self._offer[1], 'photo': str(hash(jpeg)) if jpeg else '', 'button': IDENTIFY, 'open': candidate.identity.id if candidate.identity else ''}

    def waiting(self) -> dict | None:
        """Cartão da aba Agora: quem espera um nome. Fica até alguém resolver, mesmo depois que a oferta de cadastro encerra."""
        candidate, offer = self.hub.enrollment.candidate, self._new_person()
        shown = candidate.identity if offer and candidate else None
        others = sorted((i for i in self.gallery.identities if not self.gallery.has_name(i) and i is not shown),
                        key=lambda i: -(i.last_seen or i.created_at or 0))
        if offer:
            card = {'title': 'Pessoa nova para cadastrar', 'text': self.hub.enrollment.status, 'photo_id': NEW, 'photo': offer['photo'],
                    'open': offer['open'], 'offer': offer['key']}
        elif others:
            first = others.pop(0)
            card = {'title': 'Visitante sem nome', 'text': f'Último reconhecimento: {self._last(first)}', 'photo_id': first.id,
                    'photo': self._card(first)['photo'], 'open': first.id}
        else:
            return None
        more = f'Mais {_amount(len(others), "visitante", "visitantes")} sem nome na aba Pessoas' if others else ''
        return {**card, 'more': more, 'button': IDENTIFY}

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
                {'label': 'Reconhecimentos', 'value': short_count(identity.recognitions)},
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
            'who': None if named else who.question(self.hub, identity),  # só um visitante tem a aba "Quem é?", no lugar de Renomear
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
        kept = self.app.video.kept(identity.id) if not capture else None
        if kept:
            task['buttons'].append({'action': 'video_delete', 'label': 'Apagar vídeo'})
        return {**task, 'seconds': self.tasks.guided_seconds,
                'min': guided.MIN_DURATION, 'max': guided.MAX_DURATION, 'left': self.hub.guided.remaining(time.time()) if capture else '',
                'status': self.tasks.guided_text if self.app.task_of['guided'] == identity.id else '',
                'record': {'label': 'Gravar vídeo', 'note': f'Fica guardado por 1 hora {self.app.video.place}', 'on': self.tasks.record_guided},
                'video': {'label': 'Ver vídeo', 'close': 'Fechar vídeo', 'note': f'Disponível até {time.strftime("%H:%M", time.localtime(kept[1]))}', 'name': kept[0].name,
                          'version': int(kept[1])} if kept else None}

    def video(self, ident: str) -> Path:
        """O arquivo do último Juntar amostras da pessoa."""
        kept = self.app.video.kept(ident) if self.gallery.get(ident) is not None else None
        if kept is None:
            raise Refused('O vídeo não está mais disponível')
        return kept[0]

    def _photo_task(self, identity: Identity) -> dict:
        swap = self.hub.photo_swap.swap
        task = self._task('photo', 'Trocar foto', 'Durante o tempo escolhido, a primeira foto aceitável substitui a atual.',
                          swap.identity if swap else None, identity, 'Trocar foto',
                          [{'action': 'photo_stop', 'label': 'Parar', 'main': True}, {'action': 'photo_cancel', 'label': 'Cancelar e voltar foto'}])
        return {**task, 'seconds': self.tasks.photo_seconds,
                'min': photo_swap.MIN_DURATION, 'max': photo_swap.MAX_DURATION,
                'left': self.hub.photo_swap.remaining(time.time()) if swap else '',
                'status': self.tasks.photo_text if self.app.task_of['photo'] == identity.id else '', 'record': None, 'video': None}
