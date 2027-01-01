"""As linhas do log das versões antigas, lidas de volta para as tabelas (ver records.py), uma vez só.

Cada tipo de linha tem aqui o seu formato; a que não tem vira mensagem, inteira. Erros e avisos não entram: o lugar deles
continua sendo o log.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable, Iterator
from datetime import datetime, timedelta

from . import records
from .old_history import people_of
from .passages import angle_label, cause_of
from .tracking import TRACK_FORGET

WHEN = re.compile(r'(?:(\d\d/\d\d/\d{4}) )?(\d\d:\d\d:\d\d) (.*)')
ROOM = re.compile(r'\[([^\]]+)\] (.*)')
PROBLEM = re.compile(r'ERRO|ATENÇÃO|Traceback|^ |ilegível|indisponível|não foi possível', re.IGNORECASE)
KNOWN = re.compile(r'(\w+)=(\([^)]*\)|\S+)(?: \(([^)]*)\))?')
MINUTE_NAMES = {
    'quadros': 'frames', 'detecções': 'detections', 'rostos': 'faces', 'acompanhados': 'followed', 'esperaram': 'waited', 'ignorados': 'ignored',
    'incertos': 'uncertain', 'aprendeu': 'learned', 'recusou_aprender': 'learn_refused', 'movimento_max': 'motion', 'cor': 'color',
    'brilho': 'brightness', 'brilho_claro': 'bright_part', 'brilho_rosto': 'face_brightness', 'referencia': 'day_reference', 'pouca_luz': 'low_light',
    'movimento_camera': 'camera_motion', 'economia': 'saved', 'sem_sincronia': 'unsynced', 'recorte_sem_rosto': 'crop_missed',
    'sem_principal': 'no_main', 'na_exclusao': 'excluded', 'segundo_modelo': 'second_named',
}
MINUTE_NOTES = {'detecções': 'detection_ms', 'rostos': 'face_ms', 'recusou_aprender': 'learn_reasons', 'na_exclusao': 'region'}
MINUTE_TEXTS = {'nao_confirmou': 'not_confirmed', 'nao_acompanhou': 'not_followed'}

SUPERVISOR_LINE = re.compile(r'(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:\.\d+)?)\S* \S+ [^:]*?: (.*)')  # como o HA entrega: quando, máquina, App[processo]: texto
COLORS = re.compile(r'\x1b\[[0-9;]*m')
REST = 100  # linhas lidas entre uma pausa e outra
PAUSE = 0.01  # s de pausa: o reconhecimento divide o processador com a leitura

Row = tuple[str, dict]  # tabela e colunas


def read(lines: Iterable[str], slugs: dict[str, str], before: float, names: list[str]) -> dict[str, list[dict]]:
    """O log antigo em registros, por tabela. Não grava nada."""
    found: dict[str, list[dict]] = {}
    for table, row in rows(_dated(lines), slugs, before, names):
        found.setdefault(table, []).append(row)
    return found


def _dated(lines: Iterable[str]) -> Iterator[tuple[datetime, str]]:
    for n, line in enumerate(lines, 1):
        if found := SUPERVISOR_LINE.fullmatch(line):
            yield datetime.fromisoformat(found[1]), COLORS.sub('', found[2])
        if n % REST == 0:
            time.sleep(PAUSE)


def number(text: str | None) -> float | None:
    found = re.match(r'-?\d+(?:\.\d+)?', text or '')
    return float(found[0]) if found else None


def moment_of(outer: datetime, day: str | None, hour: str) -> float:
    """A hora da linha. Sem a data (até a 1.4.10), vale o dia que a deixa mais perto de quando o HA a recebeu.

    Os milésimos são os do HA: duas medidas no mesmo segundo continuam separadas.
    """
    part = outer.microsecond / 1e6
    if day:
        return time.mktime(time.strptime(f'{day} {hour}', '%d/%m/%Y %H:%M:%S')) + part
    inside = datetime.combine(outer.date(), datetime.strptime(hour, '%H:%M:%S').time())
    return min((inside + timedelta(days=d) for d in (-1, 0, 1)), key=lambda t: abs(t - outer)).timestamp() + part


def _started(at: float, hour: str) -> float:
    """O começo da passagem, que termina na hora da linha."""
    day = time.strftime('%d/%m/%Y', time.localtime(at))
    start = time.mktime(time.strptime(f'{day} {hour}', '%d/%m/%Y %H:%M:%S'))
    return start if start <= at + 1 else start - 86400


def _minute(found: re.Match, at: float) -> Iterator[Row]:
    row: dict = {}
    for name, value, extra in KNOWN.findall(found[1]):
        if name in MINUTE_TEXTS:
            row[MINUTE_TEXTS[name]] = value.strip('()')
        elif name in MINUTE_NAMES:
            row[MINUTE_NAMES[name]] = number(value)
            if extra and name in MINUTE_NOTES:
                row[MINUTE_NOTES[name]] = number(extra) if MINUTE_NOTES[name].endswith('_ms') else extra
    yield records.MINUTES, row


def _cpu(found: re.Match, at: float) -> Iterator[Row]:
    for name, percent in re.findall(r'([^,%]+?) (\d+(?:\.\d+)?)%', found[1]):
        video = name.strip().removeprefix('ffmpeg ')
        yield records.CPU, {'kind': 'Vídeo' if video != name.strip() else 'App', 'name': video, 'percent': float(percent)}


def _parts(found: re.Match, at: float) -> Iterator[Row]:
    for name, percent in re.findall(r'([^,%]+?) (\d+(?:\.\d+)?)%', found[1]):
        yield records.CPU, {'kind': 'Parte do App', 'name': name.strip(), 'percent': float(percent)}


def _delays(found: re.Match, at: float) -> Iterator[Row]:
    for name, average, longest in re.findall(r'([^;]+?) médio (\S+) s, máximo (\S+) s', found[1]):
        yield records.DELAYS, {'name': name.strip(), 'average': float(average), 'longest': float(longest)}


def _passage(found: re.Match, at: float) -> Iterator[Row]:
    start, text = _started(at, found[1]), found[2]
    head, *details = text.split(' | ')
    row: dict = {'at': start, 'ended': max(start, at - TRACK_FORGET), 'similar': {}}  # a linha só saía depois de o rosto ser esquecido
    if similar := re.search(r' \(semelhança: (.*)\)$', head):
        head = head[:similar.start()]
        for name, value in re.findall(r'([^,]+?) (-?\d\.\d+)(?:, |$)', similar[1]):
            row['similar'][name.strip()] = float(value)
    if guided := re.search(r' \[cadastro guiado de (.*)\]$', head):
        head, row['guided'] = head[:guided.start()], guided[1]
    row['result'], _, reason = head.partition(': ')
    row |= {'reason': reason or None, 'cause': cause_of(reason)}
    for detail in details:
        kind, _, rest = detail.partition(': ')
        row |= {'rosto': _face, 'ângulo': _angle, 'posição': _place}.get(kind, lambda _rest: {})(rest)
    yield records.PASSAGES, row


def _face(text: str) -> dict:
    values = dict(re.findall(r'(brilho|lados|de frente|contraste|qualidade) ([\d./-]+)', text))
    frontal, _, frames = values.get('de frente', '').partition('/')
    light, by_face = re.search(r'ambiente: ([^,]+)', text), re.search(r'pelo rosto: (.+)', text)
    return {'brightness': number(values.get('brilho')), 'sides': number(values.get('lados')), 'contrast': number(values.get('contraste')),
            'quality': number(values.get('qualidade')), 'frontal': number(frontal), 'light_frames': number(frames),
            'light': light[1] if light else None, 'by_face': by_face[1] if by_face else None}


def _angle(text: str) -> dict:
    found = re.match(r'lateral ([+-]?\d+)°, vertical ([+-]?\d+)°(?: \([^:]*: (\d+), [^:]*: (\d+), [^:]*: (\d+)\))?', text)
    if not found:
        return {}
    row = {name: None if value is None else float(value) for name, value in zip(('yaw', 'pitch', 'front', 'turned', 'profile'), found.groups())}
    return {**row, 'facing': angle_label(float(found[1]))}


def _place(text: str) -> dict:
    if found := re.match(r'(?:de|parado em) (\d+),(\d+)(?: a (\d+),(\d+))?(?:, afastou-se ([\d.]+))?', text):
        x, y, x_end, y_end, moved = (None if value is None else float(value) for value in found.groups())
        return {'x': x, 'y': y, 'x_end': x if x_end is None else x_end, 'y_end': y if y_end is None else y_end, 'moved': moved}
    return {}


def _readings(found: re.Match, at: float) -> Iterator[Row]:
    readings = [{'second': float(second), 'side': float(side), 'sharpness': float(sharp), 'norm': float(norm), 'speed': number(speed), 'similarity': float(sim)}
                for second, side, sharp, norm, speed, sim in
                re.findall(r'([\d.]+)s (\d+)px nit ([\d.]+) vet ([\d.]+) vel (\S+) sem (-?[\d.]+)', found[3])]
    yield records.READINGS, {'at': _started(at, found[1]), 'started': found[2], 'readings': readings}


def _region(found: re.Match, at: float) -> Iterator[Row]:
    yield records.IGNORED, {'at': _started(at, found[1]), 'event': 'Região de exclusão', 'seconds': float(found[2]), 'frames': float(found[3]),
                            'side': float(found[4]), 'side_max': float(found[5]), **_place(found[6])}


def _ignored(found: re.Match, at: float) -> Iterator[Row]:
    yield records.IGNORED, {'event': 'Ignorado', 'reason': found[1], 'side': float(found[2]), 'x': float(found[3]), 'y': float(found[4])}


def _object(found: re.Match, at: float) -> Iterator[Row]:
    yield records.IGNORED, {'event': 'Objeto', 'side': float(found[1]), 'x': float(found[2]), 'y': float(found[3])}


def _gone(found: re.Match, at: float) -> Iterator[Row]:
    yield records.IGNORED, {'event': 'Saiu de vista', 'frames': float(found[1]), 'similarity': float(found[2])}


def _back(found: re.Match, at: float) -> Iterator[Row]:
    yield records.IGNORED, {'event': 'Voltou a ser analisado', 'similarity': float(found[1]), 'reason': found[2]}


def _second(found: re.Match, at: float) -> Iterator[Row]:
    yield records.SECOND, {'name': found[1], 'similarity': float(found[2])}


def _light(found: re.Match, at: float) -> Iterator[Row]:
    bright, reference = re.search(r'parte clara (\d+)', found[3]), re.search(r'referência (\d+)', found[3])
    yield records.LIGHTS, {'light': found[1], 'color': float(found[2]), 'bright_part': float(bright[1]) if bright else None,
                           'day_reference': float(reference[1]) if reference else None}


FORMATS: list[tuple[re.Pattern, Callable[[re.Match, float], Iterator[Row]]]] = [(re.compile(pattern), read) for pattern, read in (
    (r'\[1 min\] (.*)', _minute),
    (r'\[CPU 1 min, % de um núcleo\] (.*)', _cpu),
    (r'\[CPU do App por parte\] (.*)', _parts),
    (r'\[Atraso do vídeo 1 min\] (.*)', _delays),
    (r'Passagem: (\d\d:\d\d:\d\d) (.*)', _passage),
    (r'Leituras da passagem (\d\d:\d\d:\d\d): começou: (.*?) \| (.*)', _readings),
    (r'Ignorado na região de exclusão: (\d\d:\d\d:\d\d), (\d+) s, (\d+) leituras, (\d+) a (\d+) px, (.*)', _region),
    (r'Rosto ignorado \((.*), (\d+) px em (-?\d+),(-?\d+)\)', _ignored),
    (r'Objeto confundido com rosto \((\d+) px em (-?\d+),(-?\d+)\).*', _object),
    (r'Rosto ignorado saiu de vista \((\d+) quadros analisados, semelhança máxima (-?[\d.]+)\)', _gone),
    (r'Rosto ignorado voltou a ser analisado \(semelhança (-?[\d.]+), (.*)\)', _back),
    (r'Segundo modelo: (.*) \(semelhança (-?[\d.]+)\)', _second),
    (r'Luz: (.*?) \(cor ([\d.]+), (.*)\)', _light),
)]


def rows(lines: Iterable[tuple[datetime, str]], slugs: dict[str, str], before: float, names: list[str]) -> Iterator[Row]:
    """As linhas (quando o HA recebeu, texto) em registros. `slugs`: nome do ambiente -> slug. Só o que é de antes de `before`."""
    last: dict[str, dict] = {}  # ambiente -> a passagem à espera das leituras, que vêm na linha seguinte
    for outer, line in lines:
        found = WHEN.fullmatch(line)
        if found is None or PROBLEM.search(found[3]):
            continue
        at, text = moment_of(outer, found[1], found[2]), found[3]
        if at >= before:
            continue
        for table, row in _parse(text, at, slugs):
            room = row['room']
            if table == records.PASSAGES:
                if room in last:
                    yield records.PASSAGES, last[room]
                similar = row.pop('similar')
                last[room] = {**row, 'people': people_of(row['result'], similar, names)}
            elif table != records.READINGS:
                yield table, row
            elif (passage := last.get(room)) and passage['at'] == row['at'] and 'started' not in passage:
                passage |= {'started': row['started'], 'readings': row['readings']}
            else:  # a linha da passagem já tinha saído do log
                yield records.MESSAGES, {'at': at, 'room': room, 'text': text}
    for row in last.values():
        yield records.PASSAGES, row


def _parse(text: str, at: float, slugs: dict[str, str]) -> list[Row]:
    """Os registros de uma linha; sem formato próprio, ela inteira."""
    inside, room, body = ROOM.fullmatch(text), '', text
    if inside and inside[1] in slugs:
        room, body = slugs[inside[1]], inside[2]
    for pattern, read_it in FORMATS:
        if (match := pattern.fullmatch(body)) and (found := [(table, {'at': at, 'room': room, **row}) for table, row in read_it(match, at)]):
            return found
    return [(records.MESSAGES, {'at': at, 'room': room, 'text': text})]
