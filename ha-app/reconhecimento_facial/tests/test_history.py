"""Histórico em banco próprio e a aba dele na página."""

import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from adapters.homeassistant import history_page, storage
from adapters.homeassistant.people import Refused
from facerec import history
from facerec.config import CameraConfig
from facerec.history import LIGHT, PASSAGE, PRESENCE, Event, History, passage_lines
from facerec.render import hex_color, name_color
from tests.helpers import FakeFace
from tests.test_robustness import AppTest

NOW = time.mktime((2026, 12, 31, 12, 0, 0, 0, 0, -1))


class HistoryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path, self.logged = Path(folder.name) / 'history.db', []
        patch = mock.patch.object(history, 'log', self.logged.append)
        patch.start()
        self.addCleanup(patch.stop)
        self.history = self.open()

    def open(self, days=30):
        opened = History(self.path, days)
        self.addCleanup(opened.close)
        return opened

    def test_a_state_enters_only_when_it_changes_even_after_restarting(self):
        for title in ('Ninguém', 'Ninguém', 'Ana', 'Ana'):
            self.history.changed(PRESENCE, 'sala', title, NOW)
        self.history.changed(PRESENCE, 'quarto', 'Ana', NOW)
        self.history.close()
        again = self.open()
        again.changed(PRESENCE, 'sala', 'Ana', NOW + 1)
        self.assertEqual([(e.room, e.title) for e in again.find()], [('quarto', 'Ana'), ('sala', 'Ana'), ('sala', 'Ninguém')])

    def test_the_old_light_texts_are_updated(self):
        self.history.add(Event(NOW, 'sala', LIGHT, 'Baixa ' + 'luminosidade'))
        self.history.close()
        self.assertEqual(self.open().find()[0].title, 'Luminosidade baixa')

    def test_filters_and_limit(self):
        for n in range(5):
            self.history.add(Event(NOW + n, 'sala' if n % 2 else 'quarto', PASSAGE if n < 3 else LIGHT, str(n), ['x']))
        self.assertEqual([e.title for e in self.history.find(room='sala')], ['3', '1'])
        self.assertEqual([e.title for e in self.history.find(kind=PASSAGE, limit=2)], ['2', '1'])
        self.assertEqual(self.history.find()[0].lines, ['x'])

    def test_what_expired_is_deleted(self):
        for days in (40, 10, 0):
            self.history.add(Event(NOW - days * 86400, 'sala', LIGHT, str(days)))
        self.history.clean(NOW)
        self.assertEqual([e.title for e in self.history.find()], ['0', '10'])
        self.history.keep(5)
        self.history.clean(NOW)
        self.assertEqual([e.title for e in self.history.find()], ['0'])
        self.history.keep(0)
        self.assertEqual(self.history.days, history.MIN_DAYS)

    def test_a_broken_file_is_set_aside_and_errors_never_reach_the_app(self):
        self.history.close()
        self.history.add(Event(NOW, 'sala', LIGHT, 'x'))  # fechado: nada acontece
        self.path.write_bytes(b'isto nao e um banco' * 100)
        again = self.open()
        again.add(Event(NOW, 'sala', LIGHT, 'x'))
        self.assertEqual(len(again.find()), 1)
        self.assertIn('ilegível', self.logged[0])
        again._db.close()
        self.assertIsInstance(again._db, sqlite3.Connection)
        self.assertEqual(again.find(), [])
        self.assertIn('ler o histórico', self.logged[-1])
        with mock.patch.object(history.sqlite3, 'connect', side_effect=sqlite3.DatabaseError('x')):
            self.assertEqual(History(self.path).find(), [])
        self.assertIn('indisponível', self.logged[-1])

    def test_the_page_groups_by_day_and_says_when_there_is_more(self):
        for n in range(3):
            self.history.add(Event(NOW - n * 86400, 'sala', LIGHT, 'Infravermelho ligado'))
        shown = history_page.history_rows(self.history, [CameraConfig('Sala', 'x')], 'sala', LIGHT, '2', {})
        self.assertEqual([(d['day'], len(d['rows'])) for d in shown['days']], [('31/12/2026', 1), ('30/12/2026', 1)])
        self.assertEqual((shown['more'], shown['days'][0]['rows'][0]['room'], shown['days'][0]['rows'][0]['marks'][0]['icon']), (True, 'Sala', 'infrared'))
        self.assertEqual(len(history_page.history_rows(self.history, [], "x' OR 1=1", 'x', '-1', {})['days']), 3)

    def test_each_person_has_the_own_color_and_the_others_the_own_drawing(self):
        def drawn(kind, title, colors=None):
            return [(m['icon'], m['color']) for m in history_page.marks(kind, title, colors or {})]
        ana, bia = (('person', hex_color(name_color(n))) for n in ('Ana', 'Bia'))
        self.assertNotEqual(ana, bia)
        self.assertEqual(drawn(PRESENCE, 'Ana, Bia e Desconhecido'), [ana, bia, ('unknown', '')])
        self.assertEqual(drawn(PASSAGE, 'Ana e Visitante FACE-00000001'), [ana, ('unknown', '')])
        # a cor é a do cadastro, e um nome pode ter " e " no meio
        self.assertEqual(drawn(PRESENCE, 'Ana e Silva e Bia', {'Ana': '#1', 'Ana e Silva': '#2', 'Bia': '#3'}), [('person', '#2'), ('person', '#3')])
        for title, icon in (('Ninguém', 'home'), ('Câmera desconectada', 'camera-lost'), ('Reconhecimento desligado', 'camera-off'),
                            ('Alguém não identificado', 'unknown'), ('Pessoa nova', 'unknown')):
            self.assertEqual(drawn(PRESENCE, title), [(icon, '')])


class HistoryInTheAppTest(AppTest):
    def test_presence_light_and_passages_are_kept_without_images(self):
        self.detector.faces = [FakeFace(100, 100)]
        self.turns(4)
        kept = History(storage.HISTORY)
        self.addCleanup(kept.close)
        kinds = {(e.kind, e.title) for e in kept.find(room='sala')}
        self.assertIn((LIGHT, 'Luminosidade normal'), kinds)
        self.assertIn((PRESENCE, 'Ana'), {(k, t.split(' (')[0]) for k, t in kinds})
        room = self.app.rooms[0]
        passage = {'resultado': 'Desconhecido', 'motivo': 'rosto ruim em 3 de 4 quadros', 'duracao_s': 4.2, 'maior_rosto_px': 40,
                   'semelhanca': {'Ana': 0.41}, 'cadastro_guiado': 'Ana', 'angulo_rosto': {'lateral': 40}, 'luz_rosto': {'luz': 'Infravermelho ligado'}}
        self.assertEqual(passage_lines(passage), ['Rosto ruim em 3 de 4 quadros', 'Juntar amostras de Ana', 'Semelhança: Ana 0,41',
                                                  'Duração: 4 s · Maior rosto: 40 px · Virado · Infravermelho ligado'])
        self.app.history = self.app.panel.history = kept
        with mock.patch.object(room.engine, 'take_passages', return_value=[passage]):
            self.app.publish_passages(room)
        shown = json.loads(json.dumps(self.app.panel.past('sala', PASSAGE, '')))
        self.assertEqual(shown['days'][0]['rows'][0]['title'], 'Desconhecido')
        self.app.panel.history = None
        with self.assertRaises(Refused):
            self.app.panel.past('', '', '')

    def test_opening_the_camera_is_not_a_drop(self):
        room = self.app.rooms[0]

        def kept(connected):
            with mock.patch.object(type(room), 'connected', connected):
                self.app.publish_presence(room)
            return [e.title for e in reversed(self.app.history.find(room='sala', kind=PRESENCE))]
        room.open()
        self.addCleanup(room.close)
        self.assertEqual(kept(False), [])  # o App acabou de iniciar: a câmera ainda está abrindo
        until = room.connecting_until
        room.open()  # nova tentativa de abrir: o prazo não recomeça
        self.assertEqual(room.connecting_until, until)
        room.connecting_until = time.monotonic() - 1
        self.assertEqual(kept(False), ['Câmera desconectada'])  # não abriu no prazo
        self.assertEqual(kept(True), ['Câmera desconectada', 'Ninguém'])
        room.close()
        room.open()
        self.assertEqual(kept(True)[-1], 'Ninguém')
        self.assertEqual(kept(False)[-1], 'Câmera desconectada')  # já tinha imagem: aí é queda, mesmo logo depois de abrir


if __name__ == '__main__':
    unittest.main()
