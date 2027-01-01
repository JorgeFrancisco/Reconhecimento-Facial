"""Aba Histórico da página do App: monta as linhas, com os textos prontos."""

from __future__ import annotations

import re
import time

from facerec.config import CameraConfig
from facerec.history import LIGHT, MAX_ROWS, PASSAGE, PRESENCE, History
from facerec.render import hex_color, name_color
from facerec.vision.light import INFRARED, LOW, NORMAL

KINDS = {PRESENCE: 'Quem está no ambiente', PASSAGE: 'Passagens', LIGHT: 'Luminosidade'}
ICONS = {NORMAL: 'sun', LOW: 'moon', INFRARED: 'infrared', 'Ninguém': 'home', 'Câmera desconectada': 'camera-lost', 'Reconhecimento desligado': 'camera-off'}
NAMELESS = ('Desconhecido', 'Visitante', 'Pessoa nova', 'Alguém não identificado')  # começo do texto de quem não tem nome


def marks(kind: str, title: str, colors: dict[str, str]) -> list[dict]:
    """Os desenhos de um registro: um por pessoa, com a mesma cor da aba Agora (a dos demais é a do próprio desenho)."""
    if kind == LIGHT or title in ICONS:
        return [{'icon': ICONS.get(title, 'sun'), 'color': ''}]
    known = ''.join(re.escape(name) + '|' for name in sorted(colors, key=len, reverse=True))  # um nome pode ter " e " no meio
    return [{'icon': 'unknown', 'color': ''} if who.startswith(NAMELESS) else {'icon': 'person', 'color': colors.get(who) or hex_color(name_color(who))}
            for who in re.findall(rf'({known}.+?)(?:, | e |$)', title)]


def history_rows(history: History, cameras: list[CameraConfig], room: str, kind: str, limit: str, colors: dict[str, str]) -> dict:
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
                                 'marks': marks(e.kind, e.title, colors), 'title': e.title, 'lines': e.lines})
    return {
        'days': days, 'more': len(found) > wanted and wanted < MAX_ROWS, 'empty': 'Nenhum registro ainda',
        'note': f'O App guarda {history.days:g} dias, só com texto e números.',
        'rooms': [{'value': '', 'name': 'Todos os ambientes'}, *({'value': slug, 'name': name} for slug, name in names.items())],
        'kinds': [{'value': '', 'name': 'Tudo'}, *({'value': key, 'name': name} for key, name in KINDS.items())],
    }
