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

SUPERVISOR_LINE = re.compile(r'(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\S* \S+ [^:]*?: (.*)')  # como o HA entrega: quando, máquina, App[processo]: texto
COLORS = re.compile(r'\x1b\[[0-9;]*m')
BATCH = 50  # linhas gravadas de cada vez
PAUSE = 0.01  # s entre as gravações: o reconhecimento divide o banco e o processador com elas

Row = tuple[str, dict]  # tabela e colunas


def bring(lines: Iterable[str], slugs: dict[str, str], before: float, keep: Callable[[str, list[dict]], bool]) -> int:
    """Grava o log antigo nas tabelas, em partes; devolve quantos registros entraram. Dá erro se alguma parte não entrar."""
    dated = ((datetime.fromisoformat(found[1]), COLORS.sub('', found[2])) for line in lines if (found := SUPERVISOR_LINE.fullmatch(line)))
    waiting: dict[tuple, list[dict]] = {}
    total = 0

    def write(key: tuple) -> None:
        nonlocal total
        batch = waiting.pop(key)
        if not keep(key[0], batch):
            raise OSError('o banco não gravou')
        total += len(batch)
        time.sleep(PAUSE)

    for table, row in rows(dated, slugs, before):
        key = table, *row  # só as de mesmas colunas vão juntas
        waiting.setdefault(key, []).append(row)
        if len(waiting[key]) >= BATCH:
            write(key)
    for key in list(waiting):
        write(key)
    return total


def number(text: str | None) -> float | None:
    found = re.match(r'-?\d+(?:\.\d+)?', text or '')
    return float(found[0]) if found else None


def moment_of(outer: datetime, day: str | None, hour: str) -> float:
    """A hora da linha. Sem a data (até a 1.4.10), vale o dia que a deixa mais perto de quando o HA a recebeu."""
    if day:
        return time.mktime(time.strptime(f'{day} {hour}', '%d/%m/%Y %H:%M:%S'))
    inside = datetime.combine(outer.date(), datetime.strptime(hour, '%H:%M:%S').time())
    return min((inside + timedelta(days=d) for d in (-1, 0, 1)), key=lambda t: abs(t - outer)).timestamp()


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
    row: dict = {'at': start, 'ended': at}
    if similar := re.search(r' \(semelhança: (.*)\)$', head):
        head = head[:similar.start()]
        for name, value in re.findall(r'([^,]+?) (-?\d\.\d+)(?:, |$)', similar[1]):
            yield records.SIMILARITIES, {'at': start, 'name': name.strip(), 'value': float(value)}
    if guided := re.search(r' \[cadastro guiado de (.*)\]$', head):
        head, row['guided'] = head[:guided.start()], guided[1]
    row['result'], _, reason = head.partition(': ')
    row['reason'] = reason or None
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
    return {name: None if value is None else float(value) for name, value in zip(('yaw', 'pitch', 'front', 'turned', 'profile'), found.groups())} if found else {}


def _place(text: str) -> dict:
    if found := re.match(r'(?:de|parado em) (\d+),(\d+)(?: a (\d+),(\d+))?(?:, afastou-se ([\d.]+))?', text):
        x, y, x_end, y_end, moved = (None if value is None else float(value) for value in found.groups())
        return {'x': x, 'y': y, 'x_end': x if x_end is None else x_end, 'y_end': y if y_end is None else y_end, 'moved': moved}
    return {}


def _readings(found: re.Match, at: float) -> Iterator[Row]:
    start = _started(at, found[1])
    yield records.PASSAGES, {'at': start, 'started': found[2]}  # se junta à passagem da mesma hora (ver `rows`)
    for second, side, sharp, norm, speed, sim in re.findall(r'([\d.]+)s (\d+)px nit ([\d.]+) vet ([\d.]+) vel (\S+) sem (-?[\d.]+)', found[3]):
        yield records.READINGS, {'at': start, 'second': float(second), 'side': float(side), 'sharpness': float(sharp), 'norm': float(norm),
                                 'speed': number(speed), 'similarity': float(sim)}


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


def rows(lines: Iterable[tuple[datetime, str]], slugs: dict[str, str], before: float) -> Iterator[Row]:
    """As linhas (quando o HA recebeu, texto) em registros. `slugs`: nome do ambiente -> slug. Só o que é de antes de `before`."""
    passages: dict[tuple[str, float], dict] = {}
    for outer, line in lines:
        found = WHEN.fullmatch(line)
        if found is None or PROBLEM.search(found[3]):
            continue
        at, text, room = moment_of(outer, found[1], found[2]), found[3], ''
        if at >= before:
            continue
        inside = ROOM.fullmatch(text)
        if inside and inside[1] in slugs:
            room, body = slugs[inside[1]], inside[2]
        else:
            body = text
        for pattern, read in FORMATS:
            if match := pattern.fullmatch(body):
                for table, row in read(match, at):
                    row = {'at': at, 'room': room, **row}
                    if table == records.PASSAGES:  # a linha das leituras completa a da passagem, que veio antes
                        passages.setdefault((room, row['at']), {}).update(row)
                    else:
                        yield table, row
                break
        else:
            yield records.MESSAGES, {'at': at, 'room': room, 'text': text}
    for row in passages.values():
        yield records.PASSAGES, row
