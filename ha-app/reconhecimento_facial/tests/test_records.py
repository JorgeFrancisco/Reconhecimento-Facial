"""Registros no banco em vez do log: as tabelas, a volta para o log se o banco falhar e a cópia do log antigo."""

import sqlite3
import tempfile
import time
import unittest
from collections import Counter
from datetime import datetime
from pathlib import Path
from unittest import mock

from adapters.homeassistant import __main__ as app_module
from adapters.homeassistant import supervisor
from adapters.homeassistant.panel import _Handler
from adapters.homeassistant.people import Refused
from facerec import log as log_module
from facerec import old_log, records
from facerec.history import History
from tests.helpers import FakeFace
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

    def open(self) -> History:
        history = History(self.path)
        self.addCleanup(history.close)
        return history

    def rows(self, history: History, table: str) -> list[dict]:
        cursor = history._db.execute(f'SELECT * FROM {table} ORDER BY rowid')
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
        log_module.record(records.SIMILARITIES, 'sala', '', [{'name': 'Ana', 'value': 1}])  # sem texto: nada a escrever
        self.assertEqual([self.logged[0], *self.logged[2:]], ['um', 'dois', 'três'])

    def test_a_column_that_does_not_exist_is_an_error(self):
        with self.assertRaisesRegex(ValueError, 'coluna sem lugar em messages: outra'):
            records.insert(records.MESSAGES, [{'at': 1, 'room': '', 'outra': 1}])

    def test_a_new_column_is_added_to_an_existing_database(self):
        db = sqlite3.connect(self.path)
        db.execute('CREATE TABLE lights (at REAL NOT NULL, room TEXT NOT NULL, light TEXT)')
        db.execute("INSERT INTO lights VALUES (1, 'sala', 'x')")
        db.commit()
        db.close()
        history = self.open()
        self.assertTrue(history.record(records.LIGHTS, [{'at': 2, 'room': 'sala', 'light': 'y', 'color': 3.0}]))
        self.assertEqual(self.rows(history, records.LIGHTS), [{'at': 1, 'room': 'sala', 'light': 'x'}, {'at': 2, 'room': 'sala', 'light': 'y', 'color': 3}])

    def test_expires_with_the_history(self):
        history = self.open()
        for table in records.TABLES:
            history.record(table, [{'at': at, 'room': ''} for at in (time.time() - 31 * 86400, time.time())])
        history.clean(time.time())
        self.assertEqual({len(self.rows(history, table)) for table in records.TABLES}, {1})


class OldLogTest(BaseTest):
    def bring(self) -> History:
        history = self.open()
        history._db.execute('UPDATE meta SET value = ?', (SINCE,))
        history.record(records.MESSAGES, [{'at': SINCE + 1, 'room': '', 'text': 'nova'}])
        self.total = history.bring_old_log(OLD, {'Sala': 'sala'})
        return history

    def test_every_kind_of_line_has_its_place(self):
        history = self.bring()
        minute, = self.rows(history, records.MINUTES)
        for name, value in {'at': moment(31, 6, 6, 42), 'room': 'sala', 'frames': 240, 'detection_ms': 87, 'faces': 2, 'face_ms': 30, 'learn_refused': 3,
                            'learn_reasons': 'qualidade 2, lado 1', 'motion': 0.012, 'saved': 230, 'excluded': 4, 'region': 'válida',
                            'second_named': 1, 'not_confirmed': 'lado 2'}.items():
            self.assertEqual(minute[name], value, name)
        self.assertNotIn('face_brightness', minute)
        self.assertEqual([(r['kind'], r['name'], r['percent']) for r in self.rows(history, records.CPU)],
                         [('App', 'App', 45), ('Vídeo', 'Sala secundário', 3), ('Parte do App', 'análise sem modelo', 4), ('Parte do App', 'laço', 0.7)])
        self.assertEqual(self.rows(history, records.DELAYS)[0]['longest'], 0.4)
        passage, = self.rows(history, records.PASSAGES)
        start = moment(31, 23, 59, 58)  # começou ontem e terminou hoje
        for name, value in {'at': start, 'ended': start + 6, 'result': 'Desconhecido', 'guided': 'Bia', 'light': 'Luminosidade normal',
                            'by_face': 'Luminosidade baixa', 'quality': -0.07, 'frontal': 3, 'light_frames': 13, 'yaw': -40, 'pitch': 12, 'profile': 3,
                            'x': 1135, 'y_end': 789, 'moved': 8.8, 'started': 'longe do último rosto (2.0 rostos, 0.2 s depois)',
                            'reason': 'parecido com Ana, sem semelhança suficiente para dar o nome'}.items():
            self.assertEqual(passage[name], value, name)
        self.assertEqual([(r['at'], r['name'], r['value']) for r in self.rows(history, records.SIMILARITIES)], [(start, 'Ana', 0.33), (start, 'Bia', 0.1)])
        self.assertEqual([(r['at'], r['second'], r.get('speed'), r['similarity']) for r in self.rows(history, records.READINGS)],
                         [(start, 0, None, 0.42), (start, 0.3, 3.7, -0.08)])
        ignored = {r['event']: r for r in self.rows(history, records.IGNORED)}
        self.assertEqual(set(ignored), {'Região de exclusão', 'Ignorado', 'Voltou a ser analisado', 'Saiu de vista', 'Objeto'})
        self.assertEqual((ignored['Região de exclusão']['x_end'], ignored['Ignorado']['y'], ignored['Objeto']['side']), (1619, -8, 162))
        self.assertEqual(self.rows(history, records.SECOND)[0]['name'], 'Ana')
        self.assertEqual(self.rows(history, records.LIGHTS)[0]['day_reference'], 169)
        # sem formato próprio: inteira em mensagens; erro não entra, nem o que é de depois
        self.assertEqual([r['text'] for r in self.rows(history, records.MESSAGES)], ['nova', 'Sala: Ninguém'])

    def test_happens_only_once(self):
        history = self.bring()
        self.assertGreater(self.total, 15)
        self.assertEqual((history.records_since(), history.bring_old_log(OLD, {})), (None, 0))
        history.close()
        self.assertIsNone(self.open().records_since())

    def test_a_copy_that_stopped_starts_again_without_repeating(self):
        history = self.open()
        history._db.execute('UPDATE meta SET value = ?', (SINCE,))
        history.record(records.MESSAGES, [{'at': SINCE + 1, 'room': '', 'text': 'nova'}])
        kept = Counter()

        def fails(table, rows):
            kept[table] += len(rows)
            return len(kept) < 4 and history.record(table, rows)

        with self.assertRaises(OSError):
            old_log.bring(OLD, {'Sala': 'sala'}, SINCE, fails)
        history.bring_old_log(OLD, {'Sala': 'sala'})
        self.assertEqual(len(self.rows(history, records.CPU)), 4)
        self.assertEqual(len(self.rows(history, records.MESSAGES)), 2)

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
        for table in (records.MINUTES, records.PASSAGES, records.SIMILARITIES, records.READINGS):
            self.assertGreater(found[table], 0, table)
        self.assertEqual(self.logged, [])

    def test_the_records_can_be_read_by_the_page(self):
        history, handler = self.app.history, _Handler.__new__(_Handler)
        handler.panel = self.app.panel
        for at in (1, 2, 3):
            history.record(records.SECOND, [{'at': at, 'room': 'sala' if at > 1 else 'quarto', 'name': 'Ana', 'similarity': 0.5}])
        found = handler._records({'table': ['second_model'], 'room': ['sala'], 'limit': ['5']})
        self.assertEqual(found, {'columns': ['at', 'room', 'name', 'similarity'], 'rows': [(3, 'sala', 'Ana', 0.5), (2, 'sala', 'Ana', 0.5)]})
        self.assertEqual(len(handler._records({'table': ['second_model'], 'start': ['1'], 'end': ['3']})['rows']), 2)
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
