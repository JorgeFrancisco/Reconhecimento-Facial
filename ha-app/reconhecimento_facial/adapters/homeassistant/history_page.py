"""Aba Histórico da página do App: monta as linhas, com os textos prontos."""

from __future__ import annotations

import time

from facerec.config import CameraConfig
from facerec.history import LIGHT, MAX_ROWS, PASSAGE, PRESENCE, History
from facerec.vision.light import INFRARED, LOW, NORMAL

KINDS = {PRESENCE: 'Quem está no ambiente', PASSAGE: 'Passagens', LIGHT: 'Luminosidade'}
ICONS = {NORMAL: 'sun', LOW: 'moon', INFRARED: 'infrared'}
KIND_ICONS = {PRESENCE: 'home', PASSAGE: 'person', LIGHT: 'sun'}


def history_rows(history: History, cameras: list[CameraConfig], room: str, kind: str, limit: str) -> dict:
    names = {c.slug: c.room for c in cameras}
    wanted = min(int(limit), MAX_ROWS) if limit.isdecimal() else 100
    found = history.find(room if room in names else '', kind if kind in KINDS else '', wanted + 1)
    days: list[dict] = []
    for e in found[:wanted]:
        moment = time.localtime(e.at)
        day = time.strftime('%d/%m/%Y', moment)
        if not days or days[-1]['day'] != day:
            days.append({'day': day, 'rows': []})
        days[-1]['rows'].append({'time': time.strftime('%H:%M:%S', moment), 'room': names.get(e.room, e.room), 'kind': KINDS[e.kind],
                                 'icon': ICONS.get(e.title, KIND_ICONS[e.kind]), 'title': e.title, 'lines': e.lines})
    return {
        'days': days, 'more': len(found) > wanted and wanted < MAX_ROWS, 'empty': 'Nenhum registro ainda',
        'note': f'O App guarda {history.days:g} dias, só com texto e números.',
        'rooms': [{'value': '', 'name': 'Todos os ambientes'}, *({'value': slug, 'name': name} for slug, name in names.items())],
        'kinds': [{'value': '', 'name': 'Tudo'}, *({'value': key, 'name': name} for key, name in KINDS.items())],
    }
