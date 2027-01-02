"""Registros no banco em vez do log: as tabelas, a volta para o log se o banco falhar e a cópia do log antigo."""

import json
import os
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from adapters.homeassistant import __main__ as app_module
from adapters.homeassistant import supervisor
from adapters.homeassistant.panel import _Handler
from adapters.homeassistant.people import Refused
from facerec import log as log_module
from facerec import old_log, records
from facerec.history import PASSAGE, PRESENCE, Event, History, Person
from facerec.old_history import Joiner
from tests.helpers import FakeFace, passage
from tests.test_robustness import AppTest

OLD = """2026-12-31 06:06:42.653-03:00 homeassistant app_x[567]: 06:06:42 [Sala] [1 min] quadros=240 detecções=24 (87 ms cada) rostos=2 (30 ms cada) \
acompanhados=1 esperaram=0 ignorados=0 incertos=0 aprendeu=0 recusou_aprender=3 (qualidade 2, lado 1) movimento_max=0.0120 cor=5.4 brilho=108 \
brilho_claro=171 brilho_rosto=- referencia=179 pouca_luz=0/240 movimento_camera=0 economia=230/240 sem_sincronia=0 recorte_sem_rosto=0 \
sem_principal=0 na_exclusao=4 (válida) segundo_modelo=1 nao_confirmou=(lado 2)
2026-12-31 06:06:42.655-03:00 homeassistant app_x[567]: 06:06:42 [CPU 1 min, % de um núcleo] App 45%, ffmpeg Sala secundário 3%
2026-12-31 06:06:42.655-03:00 homeassistant app_x[567]: 06:06:42 [CPU do App por parte] análise sem modelo 4.0%, laço 0.7%
2026-12-31 06:06:42.655-03:00 homeassistant app_x[567]: 06:06:42 [Atraso do vídeo 1 min] Sala secundário médio 0.1 s, máximo 0.4 s
2027-01-01 00:00:05.000-03:00 homeassistant app_x[567]: 00:00:04 [Sala] Passagem: 23:59:58 Desconhecido: parecido com Ana, sem semelhança \
suficiente para dar o nome [cadastro guiado de Bia] (semelhança: Ana 0.33, Bia 0.10) | rosto: brilho 55, lados 0.71, de frente 3/13, contraste 0.67, \
qualidade -0.07, ambiente: Luminosidade normal, pelo rosto: Luminosidade baixa | ângulo: lateral -40°, vertical +12° (até 25°: 1, 25 a 50°: 2, \
mais de 50°: 3) | posição: de 1135,368 a 326,789, afastou-se 8.8 rostos
2027-01-01 00:00:05.000-03:00 homeassistant app_x[567]: 00:00:04 [Sala] Leituras da passagem 23:59:58: começou: longe do último rosto (2.0 rostos, \
0.2 s depois) | 0.0s 141px nit 0.06 vet 18.7 vel - sem 0.42; 0.3s 148px nit 0.98 vet 19.5 vel 3.7 sem -0.08
2027-01-01 08:56:30.000-03:00 homeassistant app_x[9]: 01/01/2027 08:56:30 [Sala] Ignorado na região de exclusão: 08:56:24, 1 s, 3 leituras, 48 a 51 px, parado em 1619,410
2027-01-01 08:57:00.000-03:00 homeassistant app_x[9]: 01/01/2027 08:57:00 [Sala] Rosto ignorado (foto ou tela, sem sair do lugar, 27 px em 1270,-8)
2027-01-01 08:57:01.000-03:00 homeassistant app_x[9]: 01/01/2027 08:57:01 [Sala] Rosto ignorado voltou a ser analisado (semelhança 0.30, rosto ruim)
2027-01-01 08:57:02.000-03:00 homeassistant app_x[9]: 01/01/2027 08:57:02 [Sala] Rosto ignorado saiu de vista (1 quadros analisados, semelhança máxima 0.37)
2027-01-01 08:57:03.000-03:00 homeassistant app_x[9]: 01/01/2027 08:57:03 [Sala] Objeto confundido com rosto (162 px em 1476,584): não conta como pessoa nem acelera a busca
2027-01-01 08:57:04.000-03:00 homeassistant app_x[9]: 01/01/2027 08:57:04 [Sala] Segundo modelo: Ana (semelhança 0.53)
2027-01-01 08:57:05.000-03:00 homeassistant app_x[9]: 01/01/2027 08:57:05 [Sala] Luz: Luminosidade normal (cor 5.3, parte clara 173, 102% da referência 169)
2027-01-01 08:57:06.000-03:00 homeassistant app_x[9]: 01/01/2027 08:57:06 Sala: Ninguém
2027-01-01 08:57:07.000-03:00 homeassistant app_x[9]: 01/01/2027 08:57:07 ERRO em ler: falhou. O App continua
2027-01-01 08:57:07.000-03:00 homeassistant app_x[9]:   File "x.py", line 1
2027-01-01 09:00:00.000-03:00 homeassistant app_x[9]: 01/01/2027 09:00:00 Depois dos registros
solta""".splitlines()
SINCE = time.mktime((2027, 1, 1, 9, 0, 0, 0, 0, -1))


def moment(day: int, *hour: int) -> float:
    return time.mktime((2026, 12, day, *hour, 0, 0, -1))


class BaseTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'history.db'
        self.logged = []
        self.addCleanup(mock.patch.stopall)
        self.addCleanup(log_module.keep_records, None)
        mock.patch.object(log_module, 'log', self.logged.append).start()
        mock.patch('facerec.history.log', self.logged.append).start()
        mock.patch.object(old_log, 'PAUSE', 0).start()

    def open(self, people=None) -> History:
        history = History(self.path, people=people)
        self.addCleanup(history.close)
        return history

    def rows(self, history: History, table: str) -> list[dict]:
        cursor = history._db.execute(f'SELECT * FROM {table}')
        names = [column[0] for column in cursor.description]
        return [{k: v for k, v in zip(names, row) if v is not None} for row in cursor]


class RecordTest(BaseTest):
    def test_goes_to_the_table_and_not_to_the_log(self):
        history = self.open()
        log_module.keep_records(history.record)
        log_module.note('Câmera conectada')
        log_module.record(records.SECOND, 'sala', 'Segundo modelo: Ana', [{'name': 'Ana', 'similarity': 0.5}], at=10.0)
        self.assertEqual(self.logged, [])
        self.assertEqual(self.rows(history, records.MESSAGES)[0]['text'], 'Câmera conectada')
        self.assertEqual(self.rows(history, records.SECOND), [{'at': 10, 'room': 'sala', 'name': 'Ana', 'similarity': 0.5}])

    def test_without_a_database_or_with_it_failing_goes_to_the_log(self):
        log_module.note('um')
        history = self.open()
        log_module.keep_records(history.record)
        history._db.execute('DROP TABLE messages')
        log_module.note('dois')
        self.assertIn('ERRO em gravar os registros', self.logged[1])
        history.close()
        log_module.note('três')
        self.assertEqual([self.logged[0], *self.logged[2:]], ['um', 'dois', 'três'])

    def test_a_column_that_does_not_exist_is_an_error(self):
        with self.assertRaisesRegex(ValueError, 'coluna sem lugar em messages: outra'):
            self.open().record(records.MESSAGES, [{'at': 1, 'room': '', 'outra': 1}])
        with self.assertRaisesRegex(ValueError, 'coluna sem lugar em passages: outra'):
            self.open().record(records.PASSAGES, [{'at': 1, 'room': '', 'outra': 1}])

    def test_what_makes_no_sense_is_refused_and_nothing_is_left_half_way(self):
        history = self.open()
        good = passage(10, 'sala', 'Ana', ('Ana', 'FACE-1', 0.5, 1))
        for bad in ({**good, 'ended': 9}, {**good, 'frames': -1}, {**good, 'result': None}, {**good, 'readings': [{'second': None}]}):
            self.assertFalse(history.record(records.PASSAGES, [good, bad]), bad)
        self.assertFalse(history.record(records.CPU, [{'at': 1, 'room': '', 'kind': 'x', 'name': 'x', 'percent': 1}]))
        self.assertEqual([self.rows(history, t) for t in (records.PASSAGES, records.PASSAGE_PEOPLE, records.PEOPLE, records.CPU)], [[], [], [], []])

    def test_what_belongs_to_a_passage_leaves_with_it_but_the_person_stays(self):
        history, now = self.open(), time.time()
        for at in (now - 31 * 86400, now):
            history.record(records.PASSAGES, [{**passage(at, 'sala', 'Ana', ('Ana', 'FACE-1', 0.5, 1)), 'readings': [{'second': 0, 'side': 40}]}])
            history.add(Event(at, 'sala', PRESENCE, 'Ana', people=[Person('Ana', 'FACE-1')]))
            for table in records.EXPIRES:
                if table not in (records.PASSAGES, records.EVENTS, records.COUNTS):
                    row = {'ms': 1.0, 'at': at, 'room': '', **dict.fromkeys(('event', 'name', 'light', 'reason', 'text'), 'x'), 'kind': 'App',
                           **dict.fromkeys(('percent', 'average', 'longest', 'similarity'), 1)}
                    self.assertTrue(history.record(table, [{k: v for k, v in row.items() if k in records.COLUMNS[table]}]), table)
        history.clean(now)
        for table in {*records.SCHEMA} - {records.COUNTS, records.META, records.STARTS}:
            self.assertEqual(len(self.rows(history, table)), 1, table)
        history.clean(now + 31 * 86400)
        self.assertEqual([len(self.rows(history, t)) for t in (records.PASSAGES, records.READINGS, records.EVENT_PEOPLE, records.PEOPLE)], [0, 0, 0, 1])

    def test_people_follow_the_register(self):
        history = self.open()
        history.record(records.PASSAGES, [passage(1, 'sala', 'Ana', ('Ana', 'FACE-1', 0.5, 1), ('Bia', 'FACE-2', 0.1, 0))])
        history.sync_people({'FACE-1': 'Ana Clara', 'FACE-3': 'Caio'})
        history.sync_people({'FACE-1': 'Ana Clara', 'FACE-3': 'Caio'})
        self.assertEqual(self.rows(history, records.PEOPLE), [{'id': 'FACE-1', 'name': 'Ana Clara'}, {'id': 'FACE-3', 'name': 'Caio'}])
        seen = history.find(kind=PASSAGE)[0]  # quem foi apagado do cadastro fica só com o nome da época
        self.assertEqual([(p.name, p.id) for p in seen.people], [('Ana', 'FACE-1'), ('Bia', None)])


class OldDatabaseTest(BaseTest):
    """Um banco da 1.6.0, a última com a estrutura 1."""

    def setUp(self):
        super().setUp()
        db = sqlite3.connect(self.path)
        db.executescript("""
            CREATE TABLE events (id INTEGER PRIMARY KEY, at REAL NOT NULL, room TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL, lines TEXT NOT NULL);
            CREATE INDEX events_at ON events (at);
            CREATE TABLE counts (at INTEGER NOT NULL, room TEXT NOT NULL, name TEXT NOT NULL, value REAL NOT NULL, PRIMARY KEY (at, room, name)) WITHOUT ROWID;
            CREATE TABLE meta (name TEXT PRIMARY KEY, value REAL);
            CREATE TABLE passages (at REAL NOT NULL, room TEXT NOT NULL, result TEXT, reason TEXT, started TEXT, ended REAL, frames REAL, yaw REAL);
            CREATE TABLE similarities (at REAL NOT NULL, room TEXT NOT NULL, name TEXT, value REAL);
            CREATE TABLE readings (at REAL NOT NULL, room TEXT NOT NULL, second REAL, side REAL, sharpness REAL, norm REAL, speed REAL, similarity REAL);
            CREATE TABLE cpu (at REAL NOT NULL, room TEXT NOT NULL, kind TEXT, name TEXT, percent REAL);
            CREATE INDEX cpu_at ON cpu (at);
            CREATE TABLE messages (at REAL NOT NULL, room TEXT NOT NULL, text TEXT);
            INSERT INTO counts VALUES (3600, 'sala', 'rostos', 5);
            INSERT INTO meta VALUES ('records_since', NULL);
            INSERT INTO cpu VALUES (60, '', 'App', 'App', 20), (60, '', 'App', 'App', 38);
            INSERT INTO messages VALUES (5, '', 'FACE-1 renomeado: Aninha -> Ana');
            INSERT INTO passages VALUES (100, 'sala', 'Aninha', NULL, 'a', 104, 9, 3), (200, 'sala', 'Desconhecido', 'incerto entre Ana ou Bia', 'b', 201, 3, NULL);
            INSERT INTO similarities VALUES (100, 'sala', 'Aninha', 0.712), (100, 'sala', 'Visitante FACE-3', 0.1), (200, 'sala', 'Ana', 0.3);
            INSERT INTO readings (at, room, second, side) VALUES (100, 'sala', 0, 40), (100, 'sala', 0.3, 50);
        """)
        ending = 'Duração: 4 s · Maior rosto: 77 px · Virado · Baixa luminosidade'
        for at, kind, title, lines in (
                (90, 'presence', 'Ana, Visitante FACE-3 e Desconhecido', []), (91, 'light', 'Infravermelho', []), (92, 'presence', 'Ninguém', []),
                (105.2, 'passage', 'Aninha', ['Semelhança: Aninha 0,71, Visitante FACE-3 0,10', ending]),
                (150, 'passage', 'Desconhecido', ['Rosto pequeno, borrado ou de lado em 3 de 3 quadros', 'Juntar amostras de Bia', 'Semelhança: Ana 0,20', ending]),
                (203, 'passage', 'Desconhecido', ['Incerto entre Ana ou Bia', 'Semelhança: Ana 0,30', ending])):
            db.execute('INSERT INTO events (at, room, kind, title, lines) VALUES (?, ?, ?, ?, ?)', (at, 'sala', kind, title, json.dumps(lines)))
        db.commit()
        db.close()

    def test_everything_is_converted_and_linked(self):
        history = self.open({'FACE-1': 'Ana'})
        self.assertIn('convertido', self.logged[-1])
        self.assertEqual([(e.at, e.title, [(p.name, p.id) for p in e.people]) for e in history.find(kind=PRESENCE)],
                         [(92, 'Ninguém', []), (90, 'Ana, Visitante FACE-3 e Desconhecido', [('Ana', 'FACE-1'), ('Visitante FACE-3', 'FACE-3')])])
        self.assertEqual(history.find(kind='light')[0].title, 'Infravermelho ligado')
        doubt, bad, named = history.find(kind=PASSAGE)  # as duas que estavam nas duas tabelas viram uma só
        self.assertEqual((named.at, [(p.name, p.id, p.recognized) for p in named.people]), (100, [('Aninha', 'FACE-1', True), ('Visitante FACE-3', 'FACE-3', False)]))
        self.assertEqual(named.lines, ['Semelhança: Aninha 0,71, Visitante FACE-3 0,10', 'Duração: 4 s · Maior rosto: 77 px · Virado · Luminosidade baixa'])
        self.assertEqual((bad.cause, bad.lines[1], doubt.cause, doubt.at), ('rosto_ruim', 'Juntar amostras de Bia', 'incerto', 200))
        first = self.rows(history, records.PASSAGES)
        self.assertEqual({(r['result'], r.get('frames')) for r in first}, {('Aninha', 9), ('Desconhecido', None), ('Desconhecido', 3)})
        self.assertEqual([(r['number'], r['side']) for r in self.rows(history, records.READINGS)], [(1, 40), (2, 50)])
        self.assertEqual([r['percent'] for r in self.rows(history, records.CPU)], [20, 38])
        self.assertEqual((history.counts(0, 9999), history.records_since()), ([(3600, 'sala', 'rostos', 5)], None))
        self.assertEqual(history._db.execute("SELECT count(*) FROM sqlite_master WHERE name LIKE 'old%'").fetchone(), (0,))
        history.close()
        self.assertEqual(len(self.open().find()), 6)  # só converte uma vez

    def test_the_copy_of_the_old_one_is_kept_for_some_days(self):
        self.open().close()
        copy = self.path.with_name('history.db.antes')
        self.assertTrue(copy.exists())
        self.open().close()
        self.assertTrue(copy.exists())
        os.utime(copy, (1, 1))
        self.open()
        self.assertFalse(copy.exists())

    def test_a_conversion_that_fails_changes_nothing(self):
        with mock.patch('facerec.old_history.records.identify', side_effect=KeyError('x')):
            self.assertEqual(self.open().find(), [])
        self.assertIn('sem alteração', self.logged[-1])
        self.assertEqual(len(self.open().find()), 6)

    def test_the_database_of_1_9_gains_only_the_new_tables(self):
        history = self.open()
        history.record(records.MESSAGES, [{'at': SINCE, 'room': '', 'text': 'antes'}])
        for table in (records.STARTS, records.SAVES):
            history._db.execute(f'DROP TABLE {table}')
        history._db.execute('PRAGMA user_version = 3')
        history.close()
        again = self.open()
        self.assertTrue(again.record(records.SAVES, [{'at': SINCE, 'room': '', 'ms': 5.0}]))
        self.assertIn((SINCE, '', 'antes'), again.records(records.MESSAGES)['rows'])
        self.assertEqual(again._db.execute('PRAGMA user_version').fetchone(), (records.VERSION,))

    def test_the_database_of_1_12_gains_the_index_of_the_states(self):
        history = self.open()
        before = [(e.at, e.title) for e in history.find()]
        history._db.execute('DROP INDEX events_state')
        history._db.execute('PRAGMA user_version = 4')
        history.close()
        again = self.open()
        self.assertEqual([(e.at, e.title) for e in again.find()], before)
        plan = again._db.execute("EXPLAIN QUERY PLAN SELECT id FROM events WHERE kind = 'light' AND room = 'sala' AND at < 9 ORDER BY at DESC, id DESC LIMIT 1").fetchall()
        self.assertIn('events_state', str(plan))

    def test_a_newer_database_is_left_alone(self):
        self.open().close()
        db = sqlite3.connect(self.path)
        db.execute('PRAGMA user_version = 99')
        db.close()
        self.assertEqual(self.open().find(), [])
        self.assertIn('versão mais nova', self.logged[-1])


class OldLogTest(BaseTest):
    def bring(self) -> History:
        history = self.open({'FACE-1': 'Ana'})
        history._db.execute('UPDATE meta SET value = ?', (SINCE,))
        history.record(records.MESSAGES, [{'at': SINCE + 1, 'room': '', 'text': 'nova'}])
        self.total = history.bring_old_log(OLD, {'Sala': 'sala'})
        return history

    def test_every_kind_of_line_has_its_place(self):
        history = self.bring()
        minute, = self.rows(history, records.MINUTES)
        for name, value in {'at': moment(31, 6, 6, 42) + 0.653, 'room': 'sala', 'frames': 240, 'detection_ms': 87, 'faces': 2, 'face_ms': 30, 'learn_refused': 3,
                            'learn_reasons': 'qualidade 2, lado 1', 'motion': 0.012, 'saved': 230, 'excluded': 4, 'region': 'válida',
                            'second_named': 1, 'not_confirmed': 'lado 2'}.items():
            self.assertEqual(minute[name], value, name)
        self.assertNotIn('face_brightness', minute)
        self.assertEqual([(r['kind'], r['name'], r['percent']) for r in sorted(self.rows(history, records.CPU), key=lambda r: -r['percent'])],
                         [('App', 'App', 45), ('Parte do App', 'análise sem modelo', 4), ('Vídeo', 'Sala secundário', 3), ('Parte do App', 'laço', 0.7)])
        self.assertEqual(self.rows(history, records.DELAYS)[0]['longest'], 0.4)
        passage, = self.rows(history, records.PASSAGES)
        start = moment(31, 23, 59, 58)  # começou ontem e terminou hoje
        for name, value in {'at': start, 'ended': start + 1, 'result': 'Desconhecido', 'cause': 'parecido', 'facing': 'virado', 'guided': 'Bia', 'light': 'Luminosidade normal',
                            'by_face': 'Luminosidade baixa', 'quality': -0.07, 'frontal': 3, 'light_frames': 13, 'yaw': -40, 'pitch': 12, 'profile': 3,
                            'x': 1135, 'y_end': 789, 'moved': 8.8, 'started': 'longe do último rosto (2.0 rostos, 0.2 s depois)',
                            'reason': 'parecido com Ana, sem semelhança suficiente para dar o nome'}.items():
            self.assertEqual(passage[name], value, name)
        self.assertEqual([(r['passage_id'], r['name'], r.get('person_id'), r['similarity']) for r in self.rows(history, records.PASSAGE_PEOPLE)],
                         [(passage['id'], 'Ana', 'FACE-1', 0.33), (passage['id'], 'Bia', None, 0.1)])
        self.assertEqual([(r['number'], r['second'], r.get('speed'), r['similarity']) for r in self.rows(history, records.READINGS)],
                         [(1, 0, None, 0.42), (2, 0.3, 3.7, -0.08)])
        ignored = {r['event']: r for r in self.rows(history, records.IGNORED)}
        self.assertEqual(set(ignored), {'Região de exclusão', 'Ignorado', 'Voltou a ser analisado', 'Saiu de vista', 'Objeto'})
        self.assertEqual((ignored['Região de exclusão']['x_end'], ignored['Ignorado']['y'], ignored['Objeto']['side']), (1619, -8, 162))
        self.assertEqual(self.rows(history, records.SECOND)[0]['name'], 'Ana')
        self.assertEqual(self.rows(history, records.LIGHTS)[0]['day_reference'], 169)
        # sem formato próprio: inteira em mensagens; erro não entra, nem o que é de depois
        self.assertEqual([r['text'] for r in self.rows(history, records.MESSAGES)], ['nova', 'Sala: Ninguém'])

    def test_happens_only_once(self):
        history = self.bring()
        self.assertEqual(self.total, 15)  # a passagem conta uma vez, com as pessoas e as leituras dela
        self.assertEqual((history.records_since(), history.bring_old_log(OLD, {})), (None, 0))
        history.close()
        self.assertIsNone(self.open().records_since())

    def test_a_copy_that_fails_leaves_nothing_and_is_tried_again(self):
        history = self.open()
        history._db.execute('UPDATE meta SET value = ?', (SINCE,))
        with mock.patch('facerec.old_history.records.identify', side_effect=sqlite3.OperationalError('x')), self.assertRaises(OSError):
            history.bring_old_log(OLD, {'Sala': 'sala'})
        self.assertEqual([self.rows(history, t) for t in (records.CPU, records.PASSAGES, records.MESSAGES)], [[], [], []])
        history.bring_old_log(OLD, {'Sala': 'sala'})
        self.assertEqual(len(self.rows(history, records.CPU)), 4)

    def test_a_passage_already_in_the_history_is_completed_and_two_at_the_same_second_stay_apart(self):
        def line(text):
            return f'2026-12-31 10:00:09.000-03:00 homeassistant app_x[5]: 10:00:09 [Sala] {text}'
        lines = [line('Passagem: 10:00:02 Ana (semelhança: Ana 0.70)'), line('Leituras da passagem 10:00:02: começou: a | 0.0s 40px nit 0.50 vet 18.0 vel - sem 0.70'),
                 line('Passagem: 10:00:02 Desconhecido (semelhança: Ana 0.10)'), line('Leituras da passagem 10:00:02: começou: b | 0.0s 50px nit 0.50 vet 18.0 vel - sem 0.10'),
                 line('Leituras da passagem 09:00:00: começou: c | 0.0s 50px nit 0.50 vet 18.0 vel - sem 0.10')]
        history, start = self.open(), moment(31, 10, 0, 2)
        history._db.execute('UPDATE meta SET value = ?', (SINCE,))
        history.record(records.PASSAGES, [passage(start + 5, 'sala', 'Ana', ('Ana', None, 0.7, 1), seconds=3)])
        history.bring_old_log(lines, {'Sala': 'sala'})
        found = self.rows(history, records.PASSAGES)
        self.assertEqual([(r['at'] - start, r['ended'] - start, r['result'], r['started'], r.get('side')) for r in found],
                         [(0, 3, 'Ana', 'a', 40), (0, 2, 'Desconhecido', 'b', None)])
        self.assertEqual([r['side'] for r in self.rows(history, records.READINGS)], [40, 50])
        self.assertIn('começou: c', self.rows(history, records.MESSAGES)[0]['text'])  # sem a passagem dela: fica por extenso

    def test_a_passage_of_no_duration_is_joined_whatever_the_fraction_of_the_second(self):
        history = self.open()
        for n in range(200):
            start = SINCE + 100 * n
            history.record(records.PASSAGES, [passage(start + 5 + n / 7, 'sala', 'Ana', ('Ana', None, 0.7, 1), seconds=0)])
        joiner = Joiner(history._db)
        for n in range(200):
            joiner.add(passage(SINCE + 100 * n + n / 13, 'sala', 'Ana', ('Ana', None, 0.7, 1), frames=3))
        self.assertEqual([r['frames'] for r in self.rows(history, records.PASSAGES)], [3] * 200)

    def test_a_line_without_the_date_takes_the_closest_day(self):
        for received, hour, day in ((datetime(2027, 1, 1, 0, 0, 1), '23:59:59', 31), (datetime(2026, 12, 31, 23, 59, 59), '00:00:01', 32)):
            self.assertEqual(old_log.moment_of(received, None, hour), moment(day, *map(int, hour.split(':'))))


class InTheAppTest(AppTest):
    def setUp(self):
        super().setUp()
        self.addCleanup(log_module.keep_records, None)
        mock.patch.object(old_log, 'PAUSE', 0).start()

    def test_the_app_writes_in_the_tables(self):
        self.detector.faces = [FakeFace(100, 100)]
        self.turns(4)  # ao terminar, o App fecha o banco
        history = self.app.history = History(self.app.history.path)
        self.addCleanup(history.close)
        log_module.keep_records(history.record)
        self.logged.clear()
        for room in self.app.rooms:
            room.engine.pause()
            room.on = True
            room.engine._stats_since -= 61
        self.app.minute_report()
        found = {table: history._db.execute(f'SELECT count(*) FROM {table}').fetchone()[0] for table in records.TABLES}
        for table in (records.MINUTES, records.PASSAGES, records.PASSAGE_PEOPLE, records.READINGS):
            self.assertGreater(found[table], 0, table)
        self.assertEqual(self.logged, [])

    def test_the_records_can_be_read_by_the_page(self):
        history, handler = self.app.history, _Handler.__new__(_Handler)
        handler.panel = self.app.panel
        for at in (1, 2, 3):
            history.record(records.SECOND, [{'at': at, 'room': 'sala' if at > 1 else 'quarto', 'name': 'Ana', 'similarity': 0.5}])
        found = handler._records({'table': ['second_model'], 'room': ['sala'], 'limit': ['5']})
        self.assertEqual(found, {'columns': ['at', 'room', 'name', 'person_id', 'similarity'], 'rows': [(3, 'sala', 'Ana', None, 0.5), (2, 'sala', 'Ana', None, 0.5)]})
        self.assertEqual(len(handler._records({'table': ['second_model'], 'start': ['1'], 'end': ['3']})['rows']), 2)
        history.record(records.PASSAGES, [passage(5, 'sala', 'Ana', ('Ana', None, 0.5, 1))])
        found = handler._records({'table': ['passage_people'], 'room': ['sala']})
        self.assertEqual((found['columns'][:2], found['rows'][0][:2]), (['at', 'room'], (5, 'sala')))
        for query in ({}, {'table': ['events; DROP TABLE events']}, {'table': ['cpu'], 'start': ['x']}):
            with self.assertRaises(Refused):
                handler._records(query)

    def test_the_old_log_is_brought_at_the_start(self):
        self.app.history._db.execute('UPDATE meta SET value = ?', (SINCE,))
        with mock.patch.object(app_module, 'own_log', side_effect=requests_failed):
            self.app.bring_old_log()
        self.assertIn('Nova tentativa na próxima partida', self.logged[-1])
        with mock.patch.object(app_module, 'own_log', return_value=OLD) as asked:
            self.app.bring_old_log()
            self.app.bring_old_log()
        asked.assert_called_once()
        self.assertIn('copiado para o banco', self.logged[-1])

    def test_the_log_is_asked_to_the_supervisor(self):
        answer = mock.Mock(content='é\nb'.encode())
        with mock.patch.dict('os.environ', SUPERVISOR_TOKEN='x'), mock.patch.object(supervisor.requests, 'get', return_value=answer) as get:
            self.assertEqual(supervisor.own_log(), ['é', 'b'])
        self.assertTrue(get.call_args.args[0].endswith('/addons/self/logs'))


def requests_failed():
    raise OSError('sem resposta')


if __name__ == '__main__':
    unittest.main()
