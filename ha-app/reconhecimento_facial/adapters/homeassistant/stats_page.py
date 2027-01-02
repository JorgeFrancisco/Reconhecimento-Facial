"""Aba Estatísticas da página do App: monta cada quadro pronto (textos, valores e escalas); a página só desenha."""

from __future__ import annotations

import os
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from facerec import stats as st
from facerec.cpu_parts import LOOP, OTHERS
from facerec.gallery.sample import info_of
from facerec.vision.light import INFRARED, LOW, NORMAL

PERIODS = {'today': ('Hoje', 1), 'week': ('7 dias', 7), 'month': ('30 dias', 30)}
PARTS = {'summary': 'Resumo', 'rooms': 'Ambientes', 'recognition': 'Reconhecimento', 'use': 'Consumo'}
LIGHTS = (NORMAL, LOW, INFRARED)
WEEKDAYS = ('Seg', 'Ter', 'Qua', 'Qui', 'Sex', 'Sáb', 'Dom')
SERIES = 8  # cores prontas na página: a 1 é do App (ou "Com nome"); as câmeras usam da 2 em diante, sempre a mesma
NOW = 60.0  # s: visto há menos que isto é "agora"
LISTED = 50  # pessoas em cada quadro: as primeiras da ordem dele
NOTHING = 'Ainda não há dados neste período'
PART_NAMES = {LOOP: 'Coordenação', OTHERS: 'Outros'}


@dataclass
class Person:
    name: str
    color: str
    last_seen: float | None
    last_room: str
    samples: Sequence
    id: str = ''


# ------------------------------------------------------------ textos ---
def whole(value: float) -> str:
    return f'{value:,.0f}'.replace(',', '.')


def decimal(value: float) -> str:
    return f'{value:,.1f}'.translate(str.maketrans(',.', '.,'))


def share(part: float, total: float) -> str:
    return f'{100 * part / total:.0f}%' if total else '-'


def lasting(seconds: float) -> str:
    if seconds < 60:
        return f'{seconds:.0f} s' if seconds >= 1 else '-'
    hours, minutes = divmod(round(seconds / 60), 60)
    return ' '.join(text for text in (f'{hours} h' if hours else '', f'{minutes} min' if minutes else '') if text)


def moment(at: float, now: float) -> str:
    clock = time.strftime('%H:%M', time.localtime(at))
    if now - at < NOW:
        return 'Agora'
    if now - at < 3600:
        return f'Há {(now - at) / 60:.0f} min'
    if at >= st.day_start(now):
        return f'Hoje, {clock}'
    return f'Ontem, {clock}' if at >= st.day_start(now, 1) else time.strftime('%d/%m, %H:%M', time.localtime(at))


def top_of(value: float) -> float:
    """O fim da escala: um número redondo, igual ou pouco acima do maior valor."""
    size = 1.0
    while size * 10 <= value:
        size *= 10
    return next(size * step for step in (1, 2, 4, 6, 8, 10) if size * step >= value) if value > 1 else 1.0


# ------------------------------------------------------------ quadros ---
def table(title: str, head: list[str], rows: list[list], note: str = '', left: int = 1) -> dict:
    """`left`: colunas de texto, à esquerda; as outras são números."""
    return {'type': 'table', 'title': title, 'head': head, 'rows': rows, 'note': note, 'left': left, 'empty': NOTHING}


def first(block: dict, total: int) -> dict:
    """Um quadro de pessoas com só as primeiras: avisa quantas ficaram de fora."""
    if total > LISTED:
        block['note'] = f'{block["note"]} Mostra {LISTED} de {whole(total)} pessoas.'.strip()
    return block


def bars(title: str, items: list[tuple[str, float, str]], note: str = '', top: float = 0.0) -> dict:
    top = top or max((value for _name, value, _text in items), default=0) or 1
    return {'type': 'bars', 'title': title, 'note': note, 'empty': NOTHING,
            'items': [{'name': name, 'text': text, 'width': round(100 * value / top, 1)} for name, value, text in items]}


class StatsPage:
    def __init__(self, statistics: st.Statistics, rooms: dict[str, str], dual: set[str], people: Callable[[], list[Person]], cores: int | None = None) -> None:
        self.statistics, self.rooms, self.dual, self.people = statistics, rooms, dual, people
        self.cores = cores or os.cpu_count() or 1

    def show(self, part: str, period: str, room: str) -> dict:
        part, period = part if part in PARTS else 'summary', period if period in PERIODS else 'today'
        view = _View(self, period, [room] if room in self.rooms else list(self.rooms))
        blocks = {'summary': view.summary, 'rooms': view.by_room, 'recognition': view.recognition, 'use': view.use}[part]()
        return {
            'blocks': blocks, 'note': view.note(part),
            'parts': [{'value': k, 'name': n} for k, n in PARTS.items()], 'part': part,
            'periods': [{'value': k, 'name': n} for k, (n, _days) in PERIODS.items()], 'period': period,
            'rooms': [{'value': '', 'name': 'Todos os ambientes'}, *({'value': slug, 'name': name} for slug, name in self.rooms.items())],
        }


class _View:
    """Um período e os ambientes escolhidos."""

    def __init__(self, page: StatsPage, period: str, rooms: list[str]) -> None:
        self.page, self.rooms, self.now = page, rooms, time.time()
        self.people = page.people()
        self.history = page.statistics.history
        self.days = page.statistics.days(PERIODS[period][1], {p.id: p.name for p in self.people}, LIGHTS, self.now)
        self.today = len(self.days) == 1

    # -------------------------------------------------------- somas ---
    def note(self, part: str) -> str:
        notes = []
        if PERIODS['month'][1] > self.history.days and len(self.days) > self.history.days:
            notes.append(f'O App guarda {self.history.days:g} dias. Para ver mais, aumente Dias guardados em Ajustes.')
        since = self.history.counting_since()
        if part != 'rooms' and (since is None or since > self.days[0].start):
            notes.append('Rostos e consumo são contados desde ' + (time.strftime('%d/%m/%Y, %H:%M', time.localtime(since)) if since else 'agora') + '.')
        return ' '.join(notes)

    def total(self, name: str, room: str | None = None) -> float:
        """Um contador somado: nos ambientes escolhidos, ou só em `room` ('' é o App)."""
        rooms = self.rooms if room is None else [room]
        return sum(v for day in self.days for (_hour, where, what), v in day.counts.items() if what == name and where in rooms)

    def starting(self, prefix: str, rooms: list[str]) -> Counter:
        found: Counter = Counter()
        for day in self.days:
            for (_hour, where, what), value in day.counts.items():
                if where in rooms and what.startswith(prefix):
                    found[what[len(prefix):]] += value
        return found

    def passages(self, room: str | None = None, known: bool | None = None) -> int:
        """Passagens, com os filtros que forem dados: um ambiente, com ou sem nome."""
        return sum(n for day in self.days for (_hour, where, named, _light), n in day.passages.items()
                   if where in self.rooms and room in (None, where) and known in (None, named))

    def by_person(self, amounts: Counter, text: Callable[[float], str]) -> list[tuple[float, list]]:
        """De (ambiente, nome) -> valor: o total e a linha de cada pessoa do cadastro, da maior à menor."""
        rows = [(sum(values), person, values) for person in self.people if any(values := [amounts[slug, person.name] for slug in self.rooms])]
        rows.sort(key=lambda row: -row[0])
        return [(total, self._per_room({'text': person.name, 'color': person.color}, values, text)) for total, person, values in rows]

    def added(self, field: str) -> Counter:
        """Um dos contadores do dia por ambiente, somado no período."""
        found: Counter = Counter()
        for day in self.days:
            found.update({key: v for key, v in getattr(day, field).items() if (key if isinstance(key, str) else key[0]) in self.rooms})
        return found

    def columns(self, title: str, series: list[tuple[str, int, Callable[[st.Day, int | None], float | None]]], text: Callable[[float], str],
                note: str = '', top: float = 0.0, scale: Callable[[float], str] | None = None) -> dict:
        """Colunas por hora (hoje) ou por dia. Cada série: nome, cor e o valor de um dia (ou de uma hora dele; None: sem dado)."""
        labels, names, last = self._axis()
        if self.today:
            values = [[get(self.days[0], h) if h <= last else None for h in range(24)] for _n, _c, get in series]
        else:
            values = [[get(day, None) for day in self.days] for _n, _c, get in series]
        top = top or top_of(max(sum(v or 0 for v in column) for column in zip(*values)))
        scale = scale or text
        return {
            'type': 'columns', 'title': title, 'note': note, 'empty': '' if any(v for row in values for v in row) else NOTHING,
            'scale': [scale(top), scale(top / 2), scale(0)], 'labels': labels,
            'names': names, 'selected': last,
            'series': [{'name': name, 'color': color, 'heights': [round(100 * (v or 0) / top, 1) for v in row],
                        'texts': ['Sem dados' if v is None else text(v) for v in row]} for (name, color, _get), row in zip(series, values)],
        }

    def _axis(self) -> tuple[list[str], list[str], int]:
        """Textos do eixo (só alguns, para caberem), o nome completo de cada coluna e a mais recente."""
        if self.today:
            return [f'{h}h' if h % 4 == 0 else '' for h in range(24)], [f'{h}h às {h + 1}h' for h in range(24)], time.localtime(self.now).tm_hour
        dates, last = [time.localtime(day.start + 43200) for day in self.days], len(self.days) - 1
        short = [f'{d.tm_mday:02d}/{d.tm_mon:02d}' for d in dates]
        names = [f'{WEEKDAYS[d.tm_wday]}, {text}' for d, text in zip(dates, short)]
        labels = [WEEKDAYS[d.tm_wday] for d in dates] if len(dates) <= 7 else [text if (last - i) % 5 == 0 else '' for i, text in enumerate(short)]
        return labels, names, last

    def _names(self, head: str) -> list[str]:
        return [head, *(self.page.rooms[slug] for slug in self.rooms), *(['Total'] if len(self.rooms) > 1 else [])]

    def _per_room(self, name, values: Sequence[float], text: Callable[[float], str]) -> list:
        return [name, *map(text, values), *([text(sum(values))] if len(self.rooms) > 1 else [])]

    # -------------------------------------------------------- Resumo ---
    def summary(self) -> list[dict]:
        every, known = self.passages(), self.passages(known=True)
        found, read, rejected = self.total(st.FOUND), self.total(st.READ), sum(self.starting(st.REJECTED, self.rooms).values())

        def count(is_known: bool):
            return lambda day, hour: sum(n for (h, room, named, _light), n in day.passages.items()
                                         if room in self.rooms and named == is_known and hour in (None, h))
        rows = self.by_person(self.added('people'), whole)
        nameless = [self.passages(slug, known=False) for slug in self.rooms]
        nameless_row = [self._per_room({'text': 'Sem nome', 'color': ''}, nameless, whole)] if any(nameless) else []
        seen = sorted((p for p in self.people if p.last_seen), key=lambda p: -(p.last_seen or 0))
        return [
            {'type': 'numbers', 'items': [
                {'name': 'Passagens', 'value': whole(every), 'note': 'Cada vez que um rosto aparece'},
                {'name': 'Com nome', 'value': whole(known), 'note': f'{share(known, every)} das passagens'},
                {'name': 'Sem nome', 'value': whole(every - known), 'note': f'{share(every - known, every)} das passagens'},
                {'name': 'Rostos detectados', 'value': whole(found), 'note': 'Um por imagem'},
                {'name': 'Rostos rejeitados', 'value': whole(rejected), 'note': f'{share(rejected, read)} dos analisados'},
                {'name': 'Objetos ignorados', 'value': whole(self.total(st.OBJECTS)), 'note': 'Confundidos com rosto'}]},
            self.columns('Passagens por hora' if self.today else 'Passagens por dia', [('Com nome', 1, count(True)), ('Sem nome', 2, count(False))], whole),
            {**first(table('Pessoas em cada ambiente', self._names('Pessoa'), [row for _n, row in rows[:LISTED]] + nameless_row,
                           'Número de passagens. As sem nome podem ser da mesma pessoa.'), len(rows)), 'half': True},
            {**first(table('Visto por último', ['Pessoa', 'Ambiente', 'Quando'],
                           [[{'text': p.name, 'color': p.color}, p.last_room or '-', moment(p.last_seen or 0, self.now)] for p in seen[:LISTED]], left=2),
                     len(seen)), 'half': True},
        ]

    # ----------------------------------------------------- Ambientes ---
    def by_room(self) -> list[dict]:
        lights, stays = self.added('lights'), self.added('stays')
        names, facts = [self.page.rooms[slug] for slug in self.rooms], [self._facts(slug, stays) for slug in self.rooms]
        stay_rows = self.by_person(stays, lasting)
        return [
            table('Comparação dos ambientes' if len(names) > 1 else 'Dados do ambiente', ['', *names],
                  [[name, *(room[name] for room in facts)] for name in (facts[0] if facts else {})], 'Tempo com alguém inclui quem não foi identificado.'),
            *self._busy_charts(),
            {**first(table('Tempo de cada pessoa', self._names('Pessoa'), [row for _n, row in stay_rows[:LISTED]]), len(stay_rows)), 'half': True},
            {**table('Luminosidade', ['', *names], [[light, *(lasting(lights[slug, light]) for slug in self.rooms)] for light in LIGHTS
                                                   if any(lights[slug, light] for slug in self.rooms)]), 'half': True},
        ]

    def _facts(self, slug: str, stays: Counter) -> dict[str, str]:
        """Os números de um ambiente."""
        hours: Counter = Counter()
        for day in self.days:
            hours.update({h: v for (h, room), v in day.occupied.items() if room == slug})
        every, known, time_in = self.passages(slug), self.passages(slug, known=True), sum(hours.values())
        busy, last = max(hours, key=lambda h: hours[h], default=0), max((day.last.get(slug, 0.0) for day in self.days), default=0.0)
        return {
            'Tempo com alguém': f'{lasting(time_in)} ({share(time_in, self.now - self.days[0].start)})' if time_in else '-',
            'Horário mais ocupado': f'{busy}h às {busy + 1}h' if hours else '-',
            'Quem ficou mais tempo': next((name for (room, name), _v in stays.most_common() if room == slug), '-'),
            'Passagens': whole(every),
            'Passagens com nome': f'{whole(known)} ({share(known, every)})' if every else '-',
            'Última passagem': moment(last, self.now) if last else '-',
            'Rostos detectados': whole(self.total(st.FOUND, slug)),
            'Rostos rejeitados': whole(sum(self.starting(st.REJECTED, [slug]).values())),
            'Objetos ignorados': whole(self.total(st.OBJECTS, slug)),
            'Ignorados na região de exclusão': whole(self.total(st.EXCLUDED, slug)),
            'Câmera desconectada': lasting(self.added('lost')[slug]),
        }

    def _busy_charts(self) -> list[dict]:
        """Um gráfico por ambiente, todos na mesma escala, para comparar."""
        def busy_time(slug: str):
            return lambda day, hour: sum(v for (h, room), v in day.occupied.items() if room == slug and hour in (None, h))
        gets = {slug: busy_time(slug) for slug in self.rooms}
        most = max((get(day, None) for day in self.days for get in gets.values()), default=0.0)
        top = 3600.0 * (1 if self.today else top_of(most / 3600))
        return [{**self.columns(f'{self.page.rooms[slug]}: tempo com alguém', [(self.page.rooms[slug], self.color(slug), get)], lasting, top=top,
                                scale=lambda s: lasting(s) if s else '0'), 'half': True} for slug, get in gets.items()]

    def color(self, slug: str) -> int:
        return 2 + list(self.page.rooms).index(slug) % (SERIES - 1)

    # ------------------------------------------------ Reconhecimento ---
    def recognition(self) -> list[dict]:
        guesses, rejected = self.added('guesses'), self.starting(st.REJECTED, self.rooms)
        reasons: Counter[str] = Counter()
        for (_room, reason), n in self.added('reasons').items():
            reasons[reason] += n
        known, every = Counter[str](), Counter[str]()
        for (_room, name), n in self.added('people').items():
            known[name] += n
            every[name] += n
        for (_room, name), n in guesses.items():
            every[name] += n
        people = sorted((p.name for p in self.people if every[p.name]), key=lambda name: -every[name])
        lights = []
        for light in LIGHTS:
            found: Counter = Counter()
            for day in self.days:
                for (_hour, room, named, seen), n in day.passages.items():
                    if room in self.rooms and seen == light:
                        found[named] += n
            if found:
                lights.append([light, whole(sum(found.values())), share(found[True], sum(found.values()))])
        samples = sorted(((sum(map(self._is_new, p.samples)), len(p.samples), p) for p in self.people), key=lambda row: (-row[0], -row[1]))
        unnamed, refused = sum(reasons.values()), sum(rejected.values())
        return [
            first(bars('Passagens reconhecidas de cada pessoa',
                       [(name, 100 * known[name] / every[name], f'{share(known[name], every[name])} de {whole(every[name])}') for name in people[:LISTED]],
                       'É uma estimativa: cada passagem sem nome é contada para a pessoa mais parecida.', 100), len(people)),
            {**bars('Por que a passagem ficou sem nome', [(name, n, f'{whole(n)} ({share(n, unnamed)})') for name, n in reasons.most_common()]), 'half': True},
            {**bars('Por que o rosto foi rejeitado', [(name, n, f'{whole(n)} ({share(n, refused)})') for name, n in rejected.most_common()],
                    'Cada imagem analisada conta uma vez.'), 'half': True},
            {**table('Luminosidade nas passagens', ['Luminosidade', 'Passagens', 'Com nome'], lights), 'half': True},
            {**first(table('Amostras', ['Pessoa', 'Total', 'Novas no período'],
                           [[{'text': p.name, 'color': p.color}, whole(total), whole(new)] for new, total, p in samples[:LISTED]]), len(samples)), 'half': True},
        ]

    def _is_new(self, sample) -> bool:
        info = info_of(sample)
        return info is not None and info.at is not None and info.at >= self.days[0].start

    # ------------------------------------------------------- Consumo ---
    def use(self) -> list[dict]:
        measured = self.total(st.SECONDS, '')
        if not measured:
            return [{'type': 'numbers', 'items': []}, {'type': 'text', 'title': 'Uso do processador', 'text': NOTHING}]
        cores = self.page.cores

        def used(name: str, room: str):
            """% de um núcleo num dia ou numa hora; sem medida, None."""
            def get(day: st.Day, hour: int | None) -> float | None:
                seconds = sum(v for (h, where, what), v in day.counts.items() if where == '' and what == st.SECONDS and hour in (None, h))
                spent = sum(v for (h, where, what), v in day.counts.items() if where == room and what == name and hour in (None, h))
                return 100 * spent / seconds if seconds else None
            return get
        series = [('App', 1, used(st.APP_CPU, '')), *((f'Vídeo {self.page.rooms[slug]}', self.color(slug), used(st.VIDEO_CPU, slug)) for slug in self.rooms)]
        peak, when = max((sum(get(day, hour) or 0 for _n, _c, get in series), (day.start, hour)) for day in self.days for hour in range(24))
        spent = self.total(st.APP_CPU, '') + self.total(st.VIDEO_CPU)
        what = 'App e vídeos' if len(self.rooms) == len(self.page.rooms) else f'App e vídeo {self.page.rooms[self.rooms[0]]}'
        date = '' if self.today else time.strftime('%d/%m, ', time.localtime(when[0] + 43200))
        numbers = [{'name': 'Média do processador', 'value': f'{decimal(100 * spent / measured / cores)}%', 'note': what},
                   {'name': 'Pico', 'value': f'{decimal(peak / cores)}%', 'note': f'{date}{when[1]}h às {when[1] + 1}h'},
                   {'name': 'Memória', 'value': f'{whole(self.total(st.MEMORY, "") / measured)} MB', 'note': 'Média do App e dos vídeos'}]
        card = self.starting(st.CARD, [''])
        if card:
            numbers += [{'name': f'Placa de vídeo: {name}', 'value': f'{decimal(100 * seconds / measured)}%', 'note': 'Tempo ocupada só pelo App'}
                        for name, seconds in sorted(card.items())]
        parts = [(PART_NAMES.get(name, name[:1].upper() + name[1:]), 100 * v / measured) for name, v in self.starting(st.PART, ['']).most_common()]
        detail = [(self.page.rooms[slug], self.total(st.DETAIL, slug)) for slug in self.rooms if slug in self.page.dual]
        return [
            {'type': 'numbers', 'items': numbers},
            self.columns('Uso do processador', series, lambda v: f'{decimal(v)}%', f'Em % de um núcleo. Este computador tem {cores}: 100% aqui são {decimal(100 / cores)}% dele.',
                         scale=lambda v: f'{v:.0f}%'),
            {**bars('O que o App faz', [(name, v, f'{decimal(v)}%') for name, v in parts if v >= 0.05], 'Em % de um núcleo, sem contar os vídeos.'), 'half': True},
            *([{**bars('Vídeo de alta qualidade aberto', [(name, min(v, measured), lasting(v)) for name, v in detail], 'Só abre com movimento ou alguém no ambiente.', max(1.0, measured)),
                'half': True}] if detail else []),
            table('Modelos', ['Modelo', 'Vezes', 'Cada vez', 'Tempo total'], self._models()),
            self._versions(),
        ]

    def _versions(self) -> dict:
        def ms(value: float | None) -> str:
            return '-' if value is None else f'{whole(value)} ms'

        def percent(value: float | None) -> str:
            return '-' if value is None else f'{decimal(value)}%'
        rows = [[v['version'] or 'Anteriores', lasting(60 * v['minutes']), percent(v['cpu']), percent(v['empty']), *(ms(v[k]) for k in ('detection', 'face', 'open', 'save'))]
                for v in self.history.versions(self.days[0].start, self.now, self.rooms)]
        return table('Versões do App', ['Versão', 'Medida por', 'Processador', 'Sem ninguém', 'Procurar rostos', 'Reconhecer', 'Abrir cadastro', 'Gravar cadastro'], rows,
                     'Médias no período. Processador em % de um núcleo, sem contar os vídeos. Para comparar versões, prefira Sem ninguém: o movimento nos ambientes não interfere.')

    def _models(self) -> list[list[str]]:
        rows = [('Procurar rostos', self.total(st.DETECTIONS), self.total(st.DETECTION_MS)), ('Reconhecer', self.total(st.READ), self.total(st.READ_MS))]
        if len(self.rooms) == len(self.page.rooms):  # ele atende todos os ambientes, sem separar
            rows.append(('Segundo modelo', self.total(st.SECOND, ''), self.total(st.SECOND_MS, '')))
        return [[name, whole(times), f'{ms / times:.0f} ms', lasting(ms / 1000)] for name, times, ms in rows if times]
