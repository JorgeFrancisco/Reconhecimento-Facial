"""Histórico em banco próprio e a aba dele na página."""

import json
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from adapters.homeassistant import history_page, storage
from adapters.homeassistant.people import Refused
from facerec import history, records
from facerec.config import CameraConfig
from facerec.history import LIGHT, PASSAGE, PRESENCE, Event, History, Person, passage_lines
from facerec.log import keep_records
from facerec.presence import who_is_in
from facerec.records import PASSAGES
from facerec.render import hex_color, name_color
from tests.helpers import FakeFace, passage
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

    def test_filters_and_limit(self):
        for n in range(5):
            room = 'sala' if n % 2 else 'quarto'
            if n < 3:
                self.history.record(PASSAGES, [passage(NOW + n, room, str(n), ('Ana', None, 0.4, 0), reason='x')])
            else:
                self.history.add(Event(NOW + n, room, LIGHT, str(n)))
        self.assertEqual([e.title for e in self.history.find(room='sala')], ['3', '1'])
        self.assertEqual([e.title for e in self.history.find(kind=PASSAGE, limit=2)], ['2', '1'])
        self.assertEqual([e.title for e in self.history.find(limit=3)], ['4', '3', '2'])
        self.assertEqual(self.history.find(kind=PASSAGE)[0].lines, ['X', 'Semelhança: Ana 0,40', 'Duração: 4 s · Maior rosto: 40 px'])
        self.assertEqual([e.title for e in self.history.between(NOW + 1, NOW + 4)], ['1', '2', '3'])

    def test_the_cleaning_goes_in_slices_and_then_waits(self):
        old = NOW - 40 * 86400
        with mock.patch.object(history.time, 'time', lambda: NOW), mock.patch.object(history.time, 'monotonic', lambda: clock):
            for at in (old, old + 1, old + 5000, NOW - 60):
                self.history.add(Event(at, 'sala', LIGHT, str(at)))
            left, clock = [], 100.0
            for _ in range(4):
                self.history.clean()
                left.append(len(self.history.find()))
            self.assertEqual(left, [2, 1, 1, 1])  # os dois primeiros, o de mais de dez minutos depois, e nada mais
            self.history.add(Event(old, 'sala', LIGHT, 'x'))
            self.history.clean()
            self.assertEqual(len(self.history.find()), 2)  # só na próxima hora
            clock += history.CLEAN_INTERVAL
            self.history.clean()
            self.assertEqual(len(self.history.find()), 1)

    def test_a_cleaning_that_fails_does_not_repeat_forever(self):
        self.history.add(Event(NOW - 40 * 86400, 'sala', LIGHT, 'x'))
        with mock.patch.object(self.history, '_write', return_value=False):
            self.history.clean(NOW)
        self.assertEqual(len(self.history.find()), 1)

    def test_the_last_state_of_each_room_before_a_moment(self):
        for at, room, kind, title in ((1, 'sala', PRESENCE, 'Ana'), (2, 'quarto', PRESENCE, 'Bia'), (3, 'sala', LIGHT, 'Normal'), (4, 'sala', PRESENCE, 'Caio'), (9, 'quarto', PRESENCE, 'Davi')):
            self.history.add(Event(NOW + at, room, kind, title, people=[Person(title)] if kind == PRESENCE else []))
        found = {(e.room, e.kind): (e.title, [p.name for p in e.people]) for e in self.history.states_before(NOW + 9)}
        self.assertEqual(found, {('sala', PRESENCE): ('Caio', ['Caio']), ('quarto', PRESENCE): ('Bia', ['Bia']), ('sala', LIGHT): ('Normal', [])})
        self.assertEqual(self.history.states_before(NOW), [])

    def test_who_is_in_a_text_with_the_names_of_the_people(self):
        names = {'Ana', 'Ana e Silva', 'Silva, o Neto'}
        for title, expected in (('Ana e Silva e Ana', ['Ana e Silva', 'Ana']), ('Ana, Bia e Desconhecido', ['Ana', 'Bia', 'Desconhecido']),
                                ('Ana e Silva, o Neto', ['Ana e Silva', 'o Neto']), ('Bia e Silva, o Neto', ['Bia', 'Silva, o Neto']), ('', []), ('Zeca', ['Zeca'])):
            self.assertEqual(who_is_in(title, names), expected)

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

    def spoil(self, table: str) -> None:
        """Estraga a página do meio da tabela: a que tem o registro 450."""
        size, = self.history._db.execute('PRAGMA page_size').fetchone()
        self.history.close()
        content = bytearray(self.path.read_bytes())
        start = content.index(f'{table}-450 '.encode()) // size * size
        content[start:start + size] = b'\xff' * size
        self.path.write_bytes(content)
        self.history = self.open()

    def fill(self) -> None:
        self.history.sync_people({'FACE-1': 'Ana'})
        self.history.record(records.MESSAGES, [{'at': NOW + n, 'room': 'sala', 'text': f'messages-{n} ' + 'x' * 90} for n in range(900)])
        self.history.record(records.MINUTES, [{'at': NOW + n, 'room': 'sala', 'faces': n, 'learn_reasons': f'minutes-{n} '} for n in range(900)])

    def count(self, table: str) -> int:
        return len(self.history.records(table, limit=5000)['rows'])

    def test_a_damaged_page_costs_only_what_was_in_it(self):
        self.fill()
        for table, other in ((records.MESSAGES, records.MINUTES), (records.MINUTES, records.MESSAGES)):
            with self.subTest(table=table):
                before = self.count(other)
                self.spoil(table)
                found = self.count(table)  # a leitura acha o estrago, recomeça e responde
                self.assertTrue(700 < found < 900, found)
                self.assertEqual(self.count(other), before)
                self.assertIn('aproveitados de history.db.broken-', self.logged[-1])
                self.assertEqual(self.history._db.execute('PRAGMA integrity_check').fetchall(), [('ok',)])
                self.assertEqual(self.history._db.execute('SELECT name FROM people').fetchall(), [('Ana',)])

    def test_damage_found_while_writing_does_not_lose_the_new_record(self):
        self.fill()
        self.spoil(records.MINUTES)
        with mock.patch.object(history, 'RESCUE_EVERY', 0.0):
            self.assertTrue(self.history.record(records.MINUTES, [{'at': NOW + n + .5, 'room': 'sala', 'faces': 1} for n in range(900)]))
        self.assertGreater(self.count(records.MINUTES), 1600)

    def test_a_disk_that_keeps_damaging_is_not_restarted_all_the_time(self):
        self.fill()
        self.spoil(records.MESSAGES)
        self.history._rescued_at = time.monotonic()
        self.assertEqual(self.count(records.MESSAGES), 0)
        self.assertEqual(list(self.path.parent.glob('*.broken-*')), [])

    def test_a_process_killed_while_writing_keeps_what_was_confirmed(self):
        self.fill()
        self.history.close()
        code = ('import os, sys\nfrom pathlib import Path\nfrom facerec import records\nfrom facerec.history import History\n'
                'h = History(Path(sys.argv[1]))\nh._db.execute("PRAGMA cache_size = 1")\n'
                "h.record(records.MESSAGES, [{'at': 1.0, 'room': '', 'text': 'confirmada'}])\nh._db.execute('BEGIN')\n"
                "h._db.executemany('INSERT INTO messages VALUES (?, ?, ?)', ((2.0, '', 'z' * 900) for _ in range(3000)))\nos._exit(9)")
        done = subprocess.run([sys.executable, '-c', code, str(self.path)], capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(done.returncode, 9, done.stderr)
        wal = self.path.with_name('history.db-wal')
        self.assertGreater(wal.stat().st_size, 1_000_000)  # parou mesmo no meio da gravação
        self.history = self.open()
        self.assertEqual(self.count(records.MESSAGES), 901)

    def test_unavailable_at_the_start_it_comes_back_by_itself(self):
        self.fill()
        self.history.close()
        with mock.patch.object(history.sqlite3, 'connect', side_effect=sqlite3.OperationalError('disk I/O error')):
            self.history = self.open()
            self.assertFalse(self.history.record(records.MESSAGES, [{'at': 1.0, 'room': '', 'text': 'x'}]))
            self.assertFalse(self.history.reopen())  # ainda não é hora
            self.history._tried_at -= history.REOPEN_EVERY
            self.assertFalse(self.history.reopen())
        self.history._tried_at -= history.REOPEN_EVERY
        self.assertEqual((self.history.reopen(), self.history.reopen()), (True, False))
        self.assertEqual((self.count(records.MESSAGES), self.logged[-1]), (900, 'Histórico disponível novamente'))
        self.history.close()
        self.history._tried_at -= history.REOPEN_EVERY
        self.assertFalse(self.history.reopen())  # o App está parando

    def test_a_full_disk_refuses_the_record_and_goes_on_later(self):
        self.fill()
        db = self.history._db
        pages, = db.execute('PRAGMA page_count').fetchone()
        db.execute(f'PRAGMA max_page_count = {pages}')
        rows = [{'at': 1.0, 'room': '', 'text': 'y' * 500} for _ in range(2000)]
        self.assertFalse(self.history.record(records.MESSAGES, rows))
        self.assertEqual(self.count(records.MESSAGES), 900)
        self.assertFalse(db.in_transaction)
        db.execute('PRAGMA max_page_count = 100000')
        self.assertTrue(self.history.record(records.MESSAGES, rows))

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
        kept = History(storage.HISTORY)  # o do App foi fechado ao encerrar
        self.addCleanup(kept.close)
        self.addCleanup(keep_records, None)
        keep_records(kept.record)
        engine = self.app.rooms[0].engine
        for track in engine.tracker.tracks:  # saiu de vista
            engine._finish_passage(track)
        kinds = {(e.kind, e.title) for e in kept.find(room='sala')}
        self.assertIn((LIGHT, 'Luminosidade normal'), kinds)
        self.assertIn((PRESENCE, 'Ana'), {(k, t.split(' (')[0]) for k, t in kinds})
        seen = next(e for e in kept.find(room='sala', kind=PASSAGE))
        ident = self.app.gallery.by_name('Ana').id
        self.assertEqual([(p.name, p.id, p.recognized) for p in seen.people][0], ('Ana', ident, True))
        self.assertEqual({p.id for e in kept.find(room='sala', kind=PRESENCE) for p in e.people}, {ident})
        row = {'reason': 'rosto ruim em 3 de 4 quadros', 'at': 0, 'ended': 4.2, 'side': 40, 'guided': 'Ana', 'facing': 'virado', 'light': 'Infravermelho ligado'}
        self.assertEqual(passage_lines(row, [Person('Ana', None, 0.41)]), ['Rosto ruim em 3 de 4 quadros', 'Juntar amostras de Ana', 'Semelhança: Ana 0,41',
                                                                          'Duração: 4 s · Maior rosto: 40 px · Virado · Infravermelho ligado'])
        self.app.history = self.app.panel.history = kept
        shown = json.loads(json.dumps(self.app.panel.past('sala', PASSAGE, '')))
        self.assertEqual(shown['days'][0]['rows'][0]['title'], 'Ana')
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
