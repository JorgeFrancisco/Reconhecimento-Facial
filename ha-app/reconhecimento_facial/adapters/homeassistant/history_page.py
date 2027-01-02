"""Aba Histórico da página do App: monta as linhas, com os textos prontos."""

from __future__ import annotations

import time

from facerec.i18n import moment as written_moment
from facerec.i18n import stored, t
from facerec.config import CameraConfig
from facerec.history import LIGHT, MAX_ROWS, PASSAGE, PRESENCE, History
from facerec.render import hex_color, name_color
from facerec.presence import NAMELESS, shown, who_is_in
from facerec.vision.light import INFRARED, LOW, NORMAL

KINDS = {PRESENCE: t('Quem está no ambiente'), PASSAGE: t('Passagens'), LIGHT: t('Luminosidade')}
ICONS = {NORMAL: 'sun', LOW: 'moon', INFRARED: 'infrared', t('Ninguém'): 'home', t('Câmera desconectada'): 'camera-lost',
         t('Reconhecimento desligado'): 'camera-off'}


def marks(kind: str, title: str, colors: dict[str, str]) -> list[dict]:
    """Os desenhos de um registro: um por pessoa, com a mesma cor da aba Agora (a dos demais é a do próprio desenho)."""
    if kind == LIGHT or title in ICONS:
        return [{'icon': ICONS.get(title, 'sun'), 'color': ''}]
    return [{'icon': 'unknown', 'color': ''} if who.startswith(NAMELESS) else {'icon': 'person', 'color': colors.get(who) or hex_color(name_color(who))}
            for who in who_is_in(title, colors)]


def history_rows(history: History, cameras: list[CameraConfig], room: str, kind: str, limit: str, colors: dict[str, str]) -> dict:
    names = {c.slug: c.room for c in cameras}
    wanted = min(int(limit), MAX_ROWS) if limit.isdecimal() else 100
    found = history.find(room if room in names else '', kind if kind in KINDS else '', wanted + 1)
    days: list[dict] = []
    for e in found[:wanted]:
        moment = time.localtime(e.at)
        day = written_moment(e.at, '%d/%m/%Y')
        if not days or days[-1]['day'] != day:
            days.append({'day': day, 'rows': []})
        days[-1]['rows'].append({'time': time.strftime('%H:%M:%S', moment), 'room': names.get(e.room, e.room), 'kind': KINDS[e.kind],
                                 'marks': marks(e.kind, e.title, colors), 'title': stored(e.title) if e.kind == LIGHT else shown(e.title, colors), 'lines': e.lines})
    return {
        'days': days, 'more': len(found) > wanted and wanted < MAX_ROWS, 'empty': t('Nenhum registro ainda'),
        'note': t('O App guarda {days:g} dias, só com texto e números.', days=history.days),
        'rooms': [{'value': '', 'name': t('Todos os ambientes')}, *({'value': slug, 'name': name} for slug, name in names.items())],
        'kinds': [{'value': '', 'name': t('Tudo')}, *({'value': key, 'name': name} for key, name in KINDS.items())],
    }
