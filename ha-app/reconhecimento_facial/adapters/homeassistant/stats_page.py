"""Aba Estatísticas da página do App: monta cada quadro pronto (textos, valores e escalas); a página só desenha."""

from __future__ import annotations

import os
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from facerec.i18n import capital, joined, number, stored, t
from facerec.i18n import moment as written_moment
from facerec import stats as st
from facerec.cpu_parts import LOOP, OTHERS
from facerec.gallery.sample import info_of
from facerec.vision.light import INFRARED, LOW, NORMAL

PERIODS = {'today': (t('Hoje'), 1), 'week': (t('7 dias'), 7), 'month': (t('30 dias'), 30)}
PARTS = {'summary': t('Resumo'), 'rooms': t('Ambientes'), 'recognition': t('Reconhecimento'), 'use': t('Consumo')}
LIGHTS = (NORMAL, LOW, INFRARED)
WEEKDAYS = (t('Seg'), t('Ter'), t('Qua'), t('Qui'), t('Sex'), t('Sáb'), t('Dom'))
SERIES = 8  # cores prontas na página: a 1 é do App (ou "Com nome"); as câmeras usam da 2 em diante, sempre a mesma
NOW = 60.0  # s: visto há menos que isto é "agora"
LISTED = 50  # pessoas em cada quadro: as primeiras da ordem dele
NOTHING = t('Ainda não há dados neste período')
PART_NAMES = {LOOP: t('Coordenação'), OTHERS: t('Outros'), 'página': t('Página'), 'receber imagens': t('Receber imagens'), 'girar câmera': t('Girar câmera'),
              'horários das imagens': t('Horários das imagens'), 'movimento-cameras': t('Movimento das câmeras')}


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
    return number(value, ',.0f')


def decimal(value: float) -> str:
    return number(value, ',.1f')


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
        return t('Agora')
    if now - at < 3600:
        return t('Há {minutes:.0f} min', minutes=(now - at) / 60)
    if at >= st.day_start(now):
        return t('Hoje, {clock}', clock=clock)
    return t('Ontem, {clock}', clock=clock) if at >= st.day_start(now, 1) else written_moment(at, '%d/%m, %H:%M')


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
        block['note'] = (block['note'] + ' ' if block['note'] else '') + t('Mostra {listed} de {total} pessoas.', listed=LISTED, total=whole(total))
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
            'rooms': [{'value': '', 'name': t('Todos os ambientes')}, *({'value': slug, 'name': name} for slug, name in self.rooms.items())],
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
            notes.append(t('O App guarda {days:g} dias. Para ver mais, aumente Dias guardados em Ajustes.', days=self.history.days))
        since = self.history.counting_since()
        if part != 'rooms' and (since is None or since > self.days[0].start):
            notes.append(t('Rostos e consumo são contados desde {since}.', since=written_moment(since, '%d/%m/%Y, %H:%M') if since else t('agora')))
        return joined(' ', notes)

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
                        'texts': [t('Sem dados') if v is None else text(v) for v in row]} for (name, color, _get), row in zip(series, values)],
        }

    def _axis(self) -> tuple[list[str], list[str], int]:
        """Textos do eixo (só alguns, para caberem), o nome completo de cada coluna e a mais recente."""
        if self.today:
            return [f'{h}h' if h % 4 == 0 else '' for h in range(24)], [t('{start}h às {end}h', start=h,
                                                                          end=h + 1) for h in range(24)], time.localtime(self.now).tm_hour
        dates, last = [time.localtime(day.start + 43200) for day in self.days], len(self.days) - 1
        short = [written_moment(day.start + 43200, '%d/%m') for day in self.days]
        names = [WEEKDAYS[d.tm_wday] + ', ' + text for d, text in zip(dates, short)]
        labels = [WEEKDAYS[d.tm_wday] for d in dates] if len(dates) <= 7 else [text if (last - i) % 5 == 0 else '' for i, text in enumerate(short)]
        return labels, names, last

    def _names(self, head: str) -> list[str]:
        return [head, *(self.page.rooms[slug] for slug in self.rooms), *([t('Total')] if len(self.rooms) > 1 else [])]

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
        nameless_row = [self._per_room({'text': t('Sem nome'), 'color': ''}, nameless, whole)] if any(nameless) else []
        seen = sorted((p for p in self.people if p.last_seen), key=lambda p: -(p.last_seen or 0))
        return [
            {'type': 'numbers', 'items': [
                {'name': t('Passagens'), 'value': whole(every), 'note': t('Cada vez que um rosto aparece')},
                {'name': t('Com nome'), 'value': whole(known), 'note': t('{share} das passagens', share=share(known, every))},
                {'name': t('Sem nome'), 'value': whole(every - known), 'note': t('{share} das passagens', share=share(every - known, every))},
                {'name': t('Rostos detectados'), 'value': whole(found), 'note': t('Um por imagem')},
                {'name': t('Rostos rejeitados'), 'value': whole(rejected), 'note': t('{share} dos analisados', share=share(rejected, read))},
                {'name': t('Objetos ignorados'), 'value': whole(self.total(st.OBJECTS)), 'note': t('Confundidos com rosto')}]},
            self.columns(t('Passagens por hora') if self.today else t('Passagens por dia'), [(t('Com nome'), 1, count(True)), (t('Sem nome'), 2, count(False))],
                         whole),
            {**first(table(t('Pessoas em cada ambiente'), self._names(t('Pessoa')), [row for _n, row in rows[:LISTED]] + nameless_row,
                           t('Número de passagens. As sem nome podem ser da mesma pessoa.')), len(rows)), 'half': True},
            {**first(table(t('Visto por último'), [t('Pessoa'), t('Ambiente'), t('Quando')],
                           [[{'text': p.name, 'color': p.color}, p.last_room or '-', moment(p.last_seen or 0, self.now)] for p in seen[:LISTED]], left=2),
                     len(seen)), 'half': True},
        ]

    # ----------------------------------------------------- Ambientes ---
    def by_room(self) -> list[dict]:
        lights, stays = self.added('lights'), self.added('stays')
        names, facts = [self.page.rooms[slug] for slug in self.rooms], [self._facts(slug, stays) for slug in self.rooms]
        stay_rows = self.by_person(stays, lasting)
        return [
            table(t('Comparação dos ambientes') if len(names) > 1 else t('Dados do ambiente'), ['', *names],
                  [[name, *(room[name] for room in facts)] for name in (facts[0] if facts else {})], t('Tempo com alguém inclui quem não foi identificado.')),
            *self._busy_charts(),
            {**first(table(t('Tempo de cada pessoa'), self._names(t('Pessoa')), [row for _n, row in stay_rows[:LISTED]]), len(stay_rows)), 'half': True},
            {**table(t('Luminosidade'), ['', *names], [[light, *(lasting(lights[slug, light]) for slug in self.rooms)] for light in LIGHTS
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
            t('Tempo com alguém'): f'{lasting(time_in)} ({share(time_in, self.now - self.days[0].start)})' if time_in else '-',
            t('Horário mais ocupado'): t('{start}h às {end}h', start=busy, end=busy + 1) if hours else '-',
            t('Quem ficou mais tempo'): next((name for (room, name), _v in stays.most_common() if room == slug), '-'),
            t('Passagens'): whole(every),
            t('Passagens com nome'): whole(known) + f' ({share(known, every)})' if every else '-',
            t('Última passagem'): moment(last, self.now) if last else '-',
            t('Rostos detectados'): whole(self.total(st.FOUND, slug)),
            t('Rostos rejeitados'): whole(sum(self.starting(st.REJECTED, [slug]).values())),
            t('Objetos ignorados'): whole(self.total(st.OBJECTS, slug)),
            t('Ignorados na região de exclusão'): whole(self.total(st.EXCLUDED, slug)),
            t('Câmera desconectada'): lasting(self.added('lost')[slug]),
        }

    def _busy_charts(self) -> list[dict]:
        """Um gráfico por ambiente, todos na mesma escala, para comparar."""
        def busy_time(slug: str):
            return lambda day, hour: sum(v for (h, room), v in day.occupied.items() if room == slug and hour in (None, h))
        gets = {slug: busy_time(slug) for slug in self.rooms}
        most = max((get(day, None) for day in self.days for get in gets.values()), default=0.0)
        top = 3600.0 * (1 if self.today else top_of(most / 3600))
        return [{**self.columns(t('{room}: tempo com alguém', room=self.page.rooms[slug]), [(self.page.rooms[slug], self.color(slug), get)], lasting, top=top,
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
            first(bars(t('Passagens reconhecidas de cada pessoa'),
                       [(name, 100 * known[name] / every[name],
                         t('{share} de {total}', share=share(known[name], every[name]), total=whole(every[name]))) for name in people[:LISTED]],
                       t('É uma estimativa: cada passagem sem nome é contada para a pessoa mais parecida.'), 100), len(people)),
            {**bars(t('Por que a passagem ficou sem nome'), [(name, n, whole(n) + f' ({share(n, unnamed)})') for name, n in reasons.most_common()]), 'half': True},
            {**bars(t('Por que o rosto foi rejeitado'), [(stored(name), n, whole(n) + f' ({share(n, refused)})') for name, n in rejected.most_common()],
                    t('Cada imagem analisada conta uma vez.')), 'half': True},
            {**table(t('Luminosidade nas passagens'), [t('Luminosidade'), t('Passagens'), t('Com nome')], lights), 'half': True},
            {**first(table(t('Amostras'), [t('Pessoa'), t('Total'), t('Novas no período')],
                           [[{'text': p.name, 'color': p.color}, whole(total), whole(new)] for new, total, p in samples[:LISTED]]), len(samples)), 'half': True},
        ]

    def _is_new(self, sample) -> bool:
        info = info_of(sample)
        return info is not None and info.at is not None and info.at >= self.days[0].start

    # ------------------------------------------------------- Consumo ---
    def use(self) -> list[dict]:
        measured = self.total(st.SECONDS, '')
        if not measured:
            return [{'type': 'numbers', 'items': []}, {'type': 'text', 'title': t('Uso do processador'), 'text': NOTHING}]
        cores = self.page.cores

        def used(name: str, room: str):
            """% de um núcleo num dia ou numa hora; sem medida, None."""
            def get(day: st.Day, hour: int | None) -> float | None:
                seconds = sum(v for (h, where, what), v in day.counts.items() if where == '' and what == st.SECONDS and hour in (None, h))
                spent = sum(v for (h, where, what), v in day.counts.items() if where == room and what == name and hour in (None, h))
                return 100 * spent / seconds if seconds else None
            return get
        series = [('App', 1, used(st.APP_CPU, '')),
                  *((t('Vídeo {room}', room=self.page.rooms[slug]), self.color(slug), used(st.VIDEO_CPU, slug)) for slug in self.rooms)]
        peak, when = max((sum(get(day, hour) or 0 for _n, _c, get in series), (day.start, hour)) for day in self.days for hour in range(24))
        spent = self.total(st.APP_CPU, '') + self.total(st.VIDEO_CPU)
        what = t('App e vídeos') if len(self.rooms) == len(self.page.rooms) else t('App e vídeo {room}', room=self.page.rooms[self.rooms[0]])
        date = '' if self.today else written_moment(when[0] + 43200, '%d/%m, ')
        numbers = [{'name': t('Média do processador'), 'value': decimal(100 * spent / measured / cores) + '%', 'note': what},
                   {'name': t('Pico'), 'value': decimal(peak / cores) + '%', 'note': date + t('{start}h às {end}h', start=when[1], end=when[1] + 1)},
                   {'name': t('Memória'), 'value': whole(self.total(st.MEMORY, '') / measured) + ' MB', 'note': t('Média do App e dos vídeos')}]
        card = self.starting(st.CARD, [''])
        if card:
            numbers += [{'name': t('Placa de vídeo: {name}', name=name), 'value': decimal(100 * seconds / measured) + '%', 'note': t('Tempo ocupada só pelo App')}
                        for name, seconds in sorted(card.items())]
        parts = [(PART_NAMES.get(name) or capital(stored(name)), 100 * v / measured) for name, v in self.starting(st.PART, ['']).most_common()]
        detail = [(self.page.rooms[slug], self.total(st.DETAIL, slug)) for slug in self.rooms if slug in self.page.dual]
        return [
            {'type': 'numbers', 'items': numbers},
            self.columns(t('Uso do processador'), series, lambda v: decimal(v) + '%',
                         t('Em % de um núcleo. Este computador tem {cores}: 100% aqui são {share}% dele.', cores=cores, share=decimal(100 / cores)),
                         scale=lambda v: f'{v:.0f}%'),
            {**bars(t('O que o App faz'), [(name, v, decimal(v) + '%') for name, v in parts if v >= 0.05], t('Em % de um núcleo, sem contar os vídeos.')),
             'half': True},
            *([{**bars(t('Vídeo de alta qualidade aberto'), [(name, min(v, measured), lasting(v)) for name, v in detail],
                       t('Só abre com movimento ou alguém no ambiente.'), max(1.0, measured)),
                'half': True}] if detail else []),
            table(t('Modelos'), [t('Modelo'), t('Vezes'), t('Cada vez'), t('Tempo total')], self._models()),
            self._versions(),
        ]

    def _versions(self) -> dict:
        def ms(value: float | None) -> str:
            return '-' if value is None else whole(value) + ' ms'

        def percent(value: float | None) -> str:
            return '-' if value is None else decimal(value) + '%'
        rows = [[v['version'] or t('Anteriores'), lasting(60 * v['minutes']), percent(v['cpu']), percent(v['empty']),
                 *(ms(v[k]) for k in ('detection', 'face', 'open', 'save'))]
                for v in self.history.versions(self.days[0].start, self.now, self.rooms)]
        return table(t('Versões do App'), [t('Versão'), t('Medida por'), t('Processador'), t('Sem ninguém'), t('Procurar rostos'), t('Reconhecer'),
                                           t('Abrir cadastro'), t('Gravar cadastro')], rows,
                     t('Médias no período. Processador em % de um núcleo, sem contar os vídeos. Para comparar versões, prefira Sem ninguém: o movimento nos '
                       'ambientes não interfere.'))

    def _models(self) -> list[list[str]]:
        rows = [(t('Procurar rostos'), self.total(st.DETECTIONS), self.total(st.DETECTION_MS)), (t('Reconhecer'), self.total(st.READ), self.total(st.READ_MS))]
        if len(self.rooms) == len(self.page.rooms):  # ele atende todos os ambientes, sem separar
            rows.append((t('Segundo modelo'), self.total(st.SECOND, ''), self.total(st.SECOND_MS, '')))
        return [[name, whole(times), f'{ms / times:.0f} ms', lasting(ms / 1000)] for name, times, ms in rows if times]
