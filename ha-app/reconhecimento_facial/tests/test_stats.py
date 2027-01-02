"""Estatísticas: contadores por hora, resumo de cada dia e a aba da página."""

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from adapters.homeassistant import stats_page
from adapters.homeassistant.people import Refused
from adapters.homeassistant.stats_page import Person, StatsPage
from facerec import room as room_module
from facerec import stats as st
from facerec.gallery.sample import SampleInfo, with_info
from facerec.history import LIGHT, PRESENCE, Event, History, Person as Someone
from facerec.vision import card_time
from facerec.vision.light import INFRARED, NORMAL
from facerec.records import CPU, MINUTES, PASSAGES, SAVES, STARTS
from adapters.homeassistant.__main__ import app_version
from tests.helpers import FakeFace, passage
from tests.test_robustness import AppTest

NOW = time.mktime((2026, 12, 31, 12, 30, 0, 0, 0, -1))
HOUR = 3600.0
ANA, SILVA = ('Ana', 'FACE-1', 0.7, 1), ('Ana e Silva', 'FACE-2', 0.7, 1)
PEOPLE = {'FACE-1': 'Ana', 'FACE-2': 'Ana e Silva'}


class StatsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.history = History(Path(folder.name) / 'history.db')
        self.addCleanup(self.history.close)
        self.statistics = st.Statistics(self.history)
        self.people = [Person('Ana', '#111111', NOW - 600, 'Sala', [with_info(np.zeros(3), SampleInfo(at=NOW - 60)), np.zeros(3)], 'FACE-1'),
                       Person('Ana e Silva', '#222222', None, '', [], 'FACE-2')]
        self.page = StatsPage(self.statistics, {'sala': 'Sala', 'quarto': 'Quarto'}, {'sala'}, lambda: self.people, cores=4)
        clock = mock.patch.object(stats_page.time, 'time', lambda: NOW)
        clock.start()
        self.addCleanup(clock.stop)

    def passage(self, at, title, *people, room='sala', **columns):
        self.assertTrue(self.history.record(PASSAGES, [passage(at, room, title, *people, light=NORMAL, **columns)]))

    def state(self, at, title, *people, kind=PRESENCE):
        self.history.add(Event(at, 'sala', kind, title, people=[Someone(name, ident) for name, ident, *_ in people]))

    def show(self, part, period='today', room=''):
        shown = json.loads(json.dumps(self.page.show(part, period, room)))
        return {b.get('title', 'números'): b for b in shown['blocks']}, shown

    def test_counters_are_added_by_hour_and_expire(self):
        self.history.count({('sala', st.FOUND): 2, ('', st.SECONDS): 60, ('sala', st.READ): 0}, NOW)
        self.history.count({('sala', st.FOUND): 3}, NOW + 60)
        self.history.count({('sala', st.FOUND): 9}, NOW - 40 * 86400)
        self.history.count({}, NOW)
        self.assertEqual(sorted(self.history.counts(NOW - HOUR, NOW)), [(NOW - 1800, '', st.SECONDS, 60), (NOW - 1800, 'sala', st.FOUND, 5)])
        self.assertLess(self.history.counting_since(), NOW - 30 * 86400)
        self.history.clean(NOW)
        self.assertEqual(self.history.counting_since(), NOW - 1800)

    def test_time_with_someone_goes_by_hour_and_starts_before_the_day(self):
        midnight = st.day_start(NOW)
        self.state(midnight - HOUR, 'Ana', ANA)  # já estava desde ontem
        self.state(midnight + 1800, 'Ninguém')
        self.state(NOW - HOUR, 'Ana e Silva e Desconhecido', SILVA)
        self.history.add(Event(NOW - 1800, 'sala', PRESENCE, 'Alguém não identificado'))
        self.history.add(Event(NOW - 900, 'sala', PRESENCE, 'Câmera desconectada'))
        self.history.add(Event(NOW - 600, 'sala', LIGHT, INFRARED))
        today, = self.statistics.days(1, PEOPLE, [NORMAL, INFRARED], NOW)
        self.assertEqual(dict(today.occupied), {(0, 'sala'): 1800, (11, 'sala'): 1800, (12, 'sala'): 900})
        self.assertEqual(dict(today.stays), {('sala', 'Ana'): 1800, ('sala', 'Ana e Silva'): 1800})
        self.assertEqual((today.lost['sala'], today.lights['sala', INFRARED]), (900, 600))

    def test_a_finished_day_is_read_once_and_today_always(self):
        with mock.patch.object(self.statistics, '_read', wraps=self.statistics._read) as read:
            for _ in range(2):
                self.assertEqual(len(self.statistics.days(3, {'FACE-1': 'Ana'}, [], NOW)), 3)
            self.assertEqual(read.call_count, 4)  # dois dias prontos e hoje, e depois só hoje
            self.statistics.days(3, {'FACE-1': 'Bia'}, [], NOW)  # quem mudou de nome não aparece nos dias prontos
            self.assertEqual(read.call_count, 5)

    def test_a_change_in_the_people_reads_again_only_the_days_they_are_in(self):
        yesterday, before = NOW - 86400, NOW - 2 * 86400
        self.passage(before, 'Ana', ANA)
        self.passage(yesterday, 'Visitante FACE-3', ('Visitante FACE-3', 'FACE-3', 0.9, 1))
        self.passage(yesterday, 'Desconhecido', ('Caio', None, 0.3, 0))  # saiu do cadastro
        fresh = lambda people: st.Statistics(self.history).days(3, people, [NORMAL], NOW)  # noqa: E731
        people = {'FACE-1': 'Ana'}
        self.statistics.days(3, people, [NORMAL], NOW)
        with mock.patch.object(self.statistics, '_read', wraps=self.statistics._read) as read:
            for reads, changed in ((2, {**people, 'FACE-3': 'Davi'}), (4, {'FACE-1': 'Bia', 'FACE-3': 'Davi'}), (6, {'FACE-1': 'Bia', 'FACE-3': 'Davi', 'FACE-4': 'Caio'}),
                                   (8, {'FACE-3': 'Davi', 'FACE-4': 'Caio'})):
                self.assertEqual(self.statistics.days(3, changed, [NORMAL], NOW), fresh(changed))
                self.assertEqual(read.call_count, reads)  # o dia da pessoa e hoje

    def test_only_the_first_people_are_listed_and_the_rest_is_counted(self):
        total = stats_page.LISTED + 5
        self.people[:] = [Person(f'P{n}', '#111111', NOW - n, 'Sala', [np.zeros(3)] * n, f'FACE-{n}') for n in range(1, total + 1)]
        for n in (3, 4):
            self.passage(NOW - 60, f'P{n}', (f'P{n}', f'FACE-{n}', 0.9, 1))
        self.passage(NOW - 50, 'P4', ('P4', 'FACE-4', 0.9, 1))
        self.passage(NOW - 40, 'Desconhecido')
        blocks, _ = self.show('summary')
        self.assertEqual([row[0]['text'] for row in blocks['Pessoas em cada ambiente']['rows']], ['P4', 'P3', 'Sem nome'])
        self.assertNotIn('Mostra', blocks['Pessoas em cada ambiente']['note'])
        seen = blocks['Visto por último']
        self.assertEqual((len(seen['rows']), seen['rows'][0][0]['text'], seen['note']), (50, 'P1', 'Mostra 50 de 55 pessoas.'))
        samples = self.show('recognition')[0]['Amostras']
        self.assertEqual((len(samples['rows']), samples['rows'][0][0]['text'], samples['note']), (50, 'P55', 'Mostra 50 de 55 pessoas.'))

    def test_a_nameless_passage_has_a_reason_and_goes_to_the_closest_person(self):
        self.passage(NOW - 60, 'Desconhecido', ('Ana', 'FACE-1', 0.1, 0), ('Ana e Silva', 'FACE-2', 0.3, 0), cause='rosto_ruim')
        self.passage(NOW - 50, 'Visitante FACE-3', ('Visitante FACE-3', 'FACE-3', None, 1), cause='não existe mais')
        self.passage(NOW - 40, 'Desconhecido', ('Zeca', None, 0.3, 0), cause='parecido')
        today, = self.statistics.days(1, PEOPLE, [NORMAL], NOW)
        self.assertEqual({r for _room, r in today.reasons}, {'Rosto pequeno, borrado ou de lado', st.OTHER_REASON, 'Semelhança baixa'})
        self.assertEqual(dict(today.guesses), {('sala', 'Ana e Silva'): 1})
        self.assertEqual(dict(today.passages), {(12, 'sala', False, NORMAL): 3})

    def test_who_was_renamed_is_one_person_and_a_visitor_gets_the_name(self):
        self.passage(NOW - 60, 'Ana', ANA)
        self.passage(NOW - 50, 'Visitante FACE-3', ('Visitante FACE-3', 'FACE-3', 0.9, 1))
        self.passage(NOW - 40, 'Caio', ('Caio', None, 0.9, 1))  # saiu do cadastro
        self.state(NOW - HOUR, 'Ana', ANA)
        today, = self.statistics.days(1, {'FACE-1': 'Bia', 'FACE-3': 'Davi'}, [NORMAL], NOW)
        self.assertEqual({who for _room, who in today.people}, {'Bia', 'Davi', 'Caio'})
        self.assertEqual(dict(today.stays), {('sala', 'Bia'): HOUR})

    def test_every_part_opens_without_any_data(self):
        for part in stats_page.PARTS:
            for period in stats_page.PERIODS:
                _blocks, shown = self.show(part, period)
                self.assertEqual((shown['part'], shown['period']), (part, period))
        self.assertEqual(self.show('x', 'x', 'x')[1]['part'], 'summary')
        self.assertIn('desde agora', shown['note'])

    def test_summary(self):
        self.passage(NOW - 60, 'Ana', ANA)
        self.passage(NOW - 2 * HOUR, 'Ana', ANA, room='quarto')
        self.passage(NOW - 60, 'Desconhecido')
        self.history.count({('sala', st.FOUND): 1300, ('sala', st.READ): 10, ('sala', st.REJECTED + 'De lado'): 4}, NOW)
        blocks, _ = self.show('summary')
        self.assertEqual([i['value'] for i in blocks['números']['items']], ['3', '2', '1', '1.300', '4', '0'])
        self.assertEqual(blocks['números']['items'][4]['note'], '40% dos analisados')
        self.assertEqual(blocks['Pessoas em cada ambiente']['rows'], [[{'text': 'Ana', 'color': '#111111'}, '1', '1', '2'], [{'text': 'Sem nome', 'color': ''}, '1', '0', '1']])
        self.assertEqual(blocks['Visto por último']['rows'][0][1:], ['Sala', 'Há 10 min'])
        chart = blocks['Passagens por hora']
        self.assertEqual((chart['selected'], chart['names'][12], chart['series'][0]['texts'][10:14]), (12, '12h às 13h', ['1', '0', '1', 'Sem dados']))
        self.assertEqual((chart['scale'], chart['series'][0]['heights'][12]), (['2', '1', '0'], 50))
        only, _ = self.show('summary', room='quarto')
        self.assertEqual(only['Pessoas em cada ambiente']['head'], ['Pessoa', 'Quarto'])
        week, _ = self.show('summary', 'week')
        self.assertEqual((len(week['Passagens por dia']['names']), week['Passagens por dia']['names'][-1]), (7, 'Qui, 31/12'))

    def test_rooms(self):
        self.state(NOW - 2 * HOUR, 'Ana', ANA)
        self.history.add(Event(NOW - HOUR, 'sala', PRESENCE, 'Ninguém'))
        self.history.add(Event(NOW - HOUR, 'sala', LIGHT, NORMAL))
        self.passage(NOW - 30, 'Ana', ANA)
        blocks, _ = self.show('rooms')
        facts = {row[0]: row[1:] for row in blocks['Comparação dos ambientes']['rows']}
        self.assertEqual(facts['Tempo com alguém'], ['1 h (8%)', '-'])
        self.assertEqual((facts['Quem ficou mais tempo'], facts['Última passagem'], facts['Passagens com nome']), (['Ana', '-'], ['Agora', '-'], ['1 (100%)', '-']))
        self.assertEqual(blocks['Sala: tempo com alguém']['series'][0]['texts'][10:12], ['30 min', '30 min'])
        self.assertEqual((blocks['Quarto: tempo com alguém']['empty'], blocks['Quarto: tempo com alguém']['series'][0]['color']), (stats_page.NOTHING, 3))
        self.assertEqual(blocks['Tempo de cada pessoa']['rows'], [[{'text': 'Ana', 'color': '#111111'}, '1 h', '-', '1 h']])
        self.assertEqual(blocks['Luminosidade']['rows'], [[NORMAL, '1 h', '-']])
        month, _ = self.show('rooms', 'month', 'sala')
        self.assertEqual(month['Sala: tempo com alguém']['scale'], ['1 h', '30 min', '0'])

    def test_recognition(self):
        self.passage(NOW - 60, 'Ana', ANA)
        self.passage(NOW - 60, 'Desconhecido', ('Ana', 'FACE-1', 0.3, 0), cause='incerto')
        self.history.count({('sala', st.REJECTED + 'De lado'): 3, ('quarto', st.REJECTED + 'Pequeno'): 1}, NOW)
        blocks, _ = self.show('recognition')
        self.assertEqual(blocks['Passagens reconhecidas de cada pessoa']['items'], [{'name': 'Ana', 'text': '50% de 2', 'width': 50}])
        self.assertEqual(blocks['Por que a passagem ficou sem nome']['items'][0]['name'], 'Dúvida entre duas pessoas')
        self.assertEqual([i['text'] for i in blocks['Por que o rosto foi rejeitado']['items']], ['3 (75%)', '1 (25%)'])
        self.assertEqual(blocks['Luminosidade nas passagens']['rows'], [[NORMAL, '2', '50%']])
        self.assertEqual(blocks['Amostras']['rows'][0][1:], ['2', '1'])

    def test_use(self):
        self.history.count({('', st.SECONDS): 100, ('', st.APP_CPU): 20, ('sala', st.VIDEO_CPU): 20, ('', st.PART + 'laço'): 5, ('', st.MEMORY): 1e5,
                            ('sala', st.DETAIL): 90, ('sala', st.DETECTIONS): 1000, ('sala', st.DETECTION_MS): 50000, ('', st.SECOND): 2, ('', st.SECOND_MS): 300,
                            ('', st.CARD + 'modelos'): 12}, NOW)
        blocks, _ = self.show('use')
        self.assertEqual([(i['name'], i['value']) for i in blocks['números']['items']],
                         [('Média do processador', '10,0%'), ('Pico', '10,0%'), ('Memória', '1.000 MB'), ('Placa de vídeo: modelos', '12,0%')])
        chart = blocks['Uso do processador']
        self.assertEqual([(s['name'], s['color'], s['texts'][12], s['texts'][11]) for s in chart['series'][:2]],
                         [('App', 1, '20,0%', 'Sem dados'), ('Vídeo Sala', 2, '20,0%', 'Sem dados')])
        self.assertEqual(blocks['O que o App faz']['items'], [{'name': 'Coordenação', 'text': '5,0%', 'width': 100}])
        self.assertEqual(blocks['Vídeo de alta qualidade aberto']['items'], [{'name': 'Sala', 'text': '2 min', 'width': 90}])
        self.assertEqual(blocks['Modelos']['rows'], [['Procurar rostos', '1.000', '50 ms', '50 s'], ['Segundo modelo', '2', '150 ms', '-']])
        room, _ = self.show('use', 'month', 'quarto')  # sem o segundo modelo, que não é de um ambiente só, e sem stream principal
        self.assertEqual(room['Modelos']['rows'], [])
        self.assertNotIn('Vídeo de alta qualidade aberto', room)

    def test_texts(self):
        self.assertEqual([stats_page.lasting(s) for s in (0, 12, 60, 3600, 5400)], ['-', '12 s', '1 min', '1 h', '1 h 30 min'])
        self.assertEqual([stats_page.moment(NOW - s, NOW) for s in (5, 7200, 86400, 3 * 86400)], ['Agora', 'Hoje, 10:30', 'Ontem, 12:30', '28/12, 12:30'])
        self.assertEqual([stats_page.top_of(v) for v in (0, 1, 3, 9, 41, 100)], [1, 1, 4, 10, 60, 100])
        self.history.keep(5)
        self.assertIn('guarda 5 dias', self.show('rooms', 'month')[1]['note'])


class VersionsTest(StatsTest):
    def minute(self, at, cpu, faces=0, room='sala', detection=50.0):
        self.history.record(MINUTES, [{'at': at, 'room': room, 'detections': 60, 'detection_ms': detection, 'faces': faces, 'face_ms': 40.0 if faces else 0.0}])
        self.history.record(CPU, [{'at': at + 1, 'room': '', 'kind': 'App', 'name': 'App', 'percent': cpu}])

    def start(self, at, version, opened=100.0):
        self.history.record(STARTS, [{'at': at, 'room': '', 'version': version, 'open_ms': opened, 'people': 2, 'samples': 300}])

    def table(self, period='today', room=''):
        self.history.count({('', st.SECONDS): 60, ('', st.APP_CPU): 6}, NOW)
        return self.show('use', period, room)[0]['Versões do App']['rows']

    def test_each_version_has_its_own_line(self):
        self.minute(NOW - 3 * HOUR, 30.0)
        self.start(NOW - 2 * HOUR, '1.10.0', 300.0)
        self.minute(NOW - 1.9 * HOUR, 10.0)
        self.minute(NOW - 1.8 * HOUR, 50.0, faces=20)
        self.start(NOW - 1.5 * HOUR, '1.10.0', 100.0)  # só reiniciou: é a mesma versão
        self.history.record(SAVES, [{'at': NOW - 1.4 * HOUR, 'room': '', 'ms': ms} for ms in (10.0, 30.0)])
        self.start(NOW - HOUR, '1.11.0', 90.0)
        self.minute(NOW - 0.5 * HOUR, 5.0, detection=40.0)
        self.assertEqual(self.table(), [
            ['1.11.0', '1 min', '5,0%', '5,0%', '40 ms', '-', '90 ms', '-'],
            ['1.10.0', '2 min', '30,0%', '10,0%', '50 ms', '40 ms', '200 ms', '20 ms'],
            ['Anteriores', '1 min', '30,0%', '30,0%', '50 ms', '-', '-', '-']])

    def test_someone_in_another_room_is_not_empty_and_the_room_filters_the_models(self):
        self.start(NOW - HOUR, '1.10.0')
        self.minute(NOW - 0.5 * HOUR, 20.0)
        self.history.record(MINUTES, [{'at': NOW - 0.5 * HOUR, 'room': 'quarto', 'detections': 60, 'detection_ms': 90.0, 'faces': 3, 'face_ms': 70.0}])
        self.assertEqual(self.table(room='sala'), [['1.10.0', '1 min', '20,0%', '-', '50 ms', '-', '100 ms', '-']])

    def test_the_version_outlives_the_records(self):
        self.start(NOW - 90 * 86400, '1.10.0')
        self.minute(NOW - HOUR, 20.0)
        self.history.clean(NOW)
        self.assertEqual([row[0] for row in self.table('month')], ['1.10.0'])


class CardTimeTest(unittest.TestCase):
    def test_only_what_was_spent_since_the_last_time(self):
        with tempfile.TemporaryDirectory() as folder:
            files = Path(folder)
            shown = 'pos: 0\ndrm-driver: i915\ndrm-client-id: 7\ndrm-engine-render: {} ns\ndrm-engine-video: 0 ns\n'
            listed, opened = card_time.os.listdir, open
            with mock.patch.object(card_time.os, 'listdir', lambda _folder: listed(files)), \
                    mock.patch.object(card_time, 'open', lambda path: opened(files / Path(path).name), create=True):
                card = card_time.CardTime()
                for name in ('3', '4'):  # o mesmo uso em dois arquivos conta uma vez
                    (files / name).write_text(shown.format(10 ** 9))
                self.assertEqual(card.take(['self']), {})
                for name in ('3', '4'):
                    (files / name).write_text(shown.format(3 * 10 ** 9))
                (files / '5').write_text('drm-engine-render: x')
                self.assertEqual(card.take(['self']), {card_time.MODELS: 2, card_time.VIDEO: 0})

    def test_without_the_information_there_is_no_measure(self):
        card = card_time.CardTime()
        with mock.patch.object(card_time.os, 'listdir', side_effect=OSError):
            self.assertEqual((card.take([1]), card.take([1])), ({}, {}))
        with mock.patch.object(card_time, 'open', side_effect=OSError, create=True):
            self.assertEqual(card_time.memory_mb(), 0)
        with mock.patch.object(card_time, 'open', mock.mock_open(read_data='Name: x\nVmRSS:\t 2048 kB\n'), create=True):
            self.assertEqual(card_time.memory_mb(), 2)


class StatsInTheAppTest(AppTest):
    def test_the_minute_is_kept_and_the_page_shows_it(self):
        self.detector.faces = [FakeFace(100, 100)]
        self.turns(3)
        app = self.app
        app.history = app.panel.history = app.panel.stats.statistics.history = History(app.history.path)
        self.addCleanup(app.history.close)
        for room in app.rooms:
            room.engine._stats_since -= 61
            room.on = True
        app.rooms[0].engine.stats['rejected']['De lado'] += 2
        app.report._cpu_mark = 1.0, time.time() - 60
        app.hub.second = mock.Mock(worker=mock.Mock(calls=3, ms=450.0))
        with mock.patch.object(room_module, 'process_cpu_seconds', return_value=13.0):
            app.minute_report()
        kept = {(room, name): value for _at, room, name, value in app.history.counts(0, time.time() + 1)}
        self.assertGreater(kept['sala', st.FOUND], 0)
        self.assertEqual((kept['sala', st.REJECTED + 'De lado'] >= 2, kept['', st.SECOND], kept['', st.APP_CPU]), (True, 3, 12))
        self.assertAlmostEqual(kept['', st.SECONDS], 60, delta=5)
        shown = app.panel.stats.show('summary', 'today', '')
        self.assertEqual(shown['rooms'][1], {'value': 'sala', 'name': 'Sala'})
        self.assertIn('Ana', [row[0]['text'] for row in shown['blocks'][3]['rows']])
        app.report._cpu_mark = 1.0, time.time() - 9000  # horas com tudo desligado não entram na média
        app.rooms[0].engine._stats_since -= 61
        with mock.patch.object(room_module, 'process_cpu_seconds', return_value=99.0):
            app.minute_report()
        self.assertEqual({(r, n): v for _at, r, n, v in app.history.counts(0, time.time() + 1)}['', st.APP_CPU], 12)

    def test_why_a_face_was_rejected(self):
        engine = self.app.rooms[0].engine
        small, front = FakeFace(100, 100), FakeFace(100, 100)
        with mock.patch('facerec.engine.face_side', side_effect=[10, 200, 200]), mock.patch('facerec.engine.is_frontal', side_effect=[False, True]):
            self.assertEqual([engine._why_rejected(f, st.BAD_FACE) for f in (small, front, front)], ['Pequeno', 'De lado', 'Borrado ou coberto'])
        self.assertEqual([engine._why_rejected(front, o) for o in (st.NOT_LIVE, st.TOO_CLOSE)], ['Foto, tela ou sem detalhe', 'Perto demais'])

    def test_time_with_the_main_stream_open(self):
        room = self.app.rooms[0]
        with mock.patch.object(room_module.time, 'monotonic', side_effect=[0.0, 5.0, 8.0, 20.0]):
            room._detail_open(True)
            self.assertEqual(room.take_detail_time(), 5)
            room._detail_open(False)
            self.assertEqual(room.take_detail_time(), 3)

    def test_the_page_says_when_it_is_not_available(self):
        from adapters.homeassistant.panel import _Handler
        handler = _Handler.__new__(_Handler)
        handler.panel = self.app.panel
        self.assertEqual(handler._stats({'part': ['use']})['part'], 'use')
        self.app.panel.stats = None
        with self.assertRaises(Refused):
            handler._stats({})

    def test_the_start_and_the_savings_are_kept(self):
        app = self.app
        app.history = History(self.dir / 'history.db')
        self.addCleanup(app.history.close)
        expected = len(app.gallery.identities), sum(len(i.all_prototypes) for i in app.gallery.identities)
        app.record_start(123.44)
        before = len(app.history.records(SAVES)['rows'])
        app.gallery.mark_dirty()
        app.gallery.save(force=True)
        _at, _room, version, opened, people, samples = app.history.records(STARTS)['rows'][0]  # a mais nova; a outra é a do próprio App
        self.assertEqual((version, opened, people, samples), (app_version(), 123.4, *expected))
        self.assertRegex(version, r'^\d+\.\d+\.\d+$')
        self.assertEqual(len(app.history.records(SAVES)['rows']), before + 1)


if __name__ == '__main__':
    unittest.main()
