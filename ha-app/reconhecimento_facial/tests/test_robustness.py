"""Falhas de fora (disco, broker, câmera, arquivo estragado) não podem parar o App."""

import io
import json
import signal
import socket
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import requests

from adapters.homeassistant import __main__ as app_module
from adapters.homeassistant import mqtt as mqtt_module
from adapters.homeassistant import storage, supervisor
from facerec import log as log_module
from facerec import room as room_module
from facerec.config import CameraConfig, Settings
from facerec.history import History
from facerec.gallery import GalleryStore
from facerec.vision import camera as camera_module

from tests.helpers import open_gallery, FakeDetector, FakeFace, FakeLiveness, FakeQuality, FakeRecognizer, random_person, sample_of, on_disk

ITEM = {'id': 'FACE-AAAA0001', 'name': 'Ana', 'prototypes': [[1.0, 0.0]], 'recognitions': 3, 'created_at': 1.0,
        'photo_score': 200.0, 'photo_score_version': 6}


def wait_for(condition, seconds: float) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        if condition():
            return True
        time.sleep(0.02)
    return bool(condition())


class TempDataTest(unittest.TestCase):
    """Pasta de dados temporária no lugar de /data e /share, sem escrever no log."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(mock.patch.stopall)
        for name in ('APP_DB', 'GALLERY', 'LEGACY_GALLERY', 'SUSPENDED', 'SECOND', 'PHOTOS', 'LEGACY_PHOTOS', 'HISTORY'):
            mock.patch.object(storage, name, self.dir / getattr(storage, name).name).start()
        mock.patch.object(storage, 'SHARE', self.dir / 'share').start()
        mock.patch.object(storage, 'RESTORE', self.dir / 'share' / 'juntar_amostras.json').start()
        mock.patch.object(storage, 'INITIAL_GALLERIES', ()).start()  # nunca a galeria local de verdade
        self.logged = []
        for module in (app_module, mqtt_module, storage, supervisor, camera_module, log_module):
            mock.patch.object(module, 'log', self.logged.append).start()
        mock.patch.object(app_module, 'keep_records').start()  # os registros saem por extenso, em self.logged


# ------------------------------------------------------------- galeria ---
class GalleryFileTest(TempDataTest):
    def test_invalid_utf8_uses_the_backup(self):
        store = GalleryStore(self.dir / 'gallery.json')
        text = json.dumps({'version': 4, 'items': [{**ITEM, 'prototypes': [{'v': [1.0, 0.0]}]}]}).encode()
        store.backup.write_bytes(text)
        store.path.write_bytes(b'\xff\xfe' + text)
        self.assertEqual([d['id'] for d in store.load()], ['FACE-AAAA0001'])
        self.assertTrue(any('.broken-' in p.name for p in self.dir.iterdir()))  # guardada, não apagada

    def test_bad_restore_file_does_not_stop_the_app(self):
        gallery = open_gallery(self.dir)
        storage.SHARE.mkdir()
        for items in (['x'], [{'id': 'FACE-AAAA0001', 'prototypes': [[1.0, 0.0]]}]):
            with self.subTest(items=items):
                gallery.identities.clear()
                gallery.enroll([sample_of(random_person())], 'Ana').id = 'FACE-AAAA0001'  # 512 números
                storage.RESTORE.write_text(json.dumps({'items': items}), encoding='utf-8')
                storage.restore_samples_from_share(gallery)
                self.assertTrue(gallery.identities[0].prototypes)


# ---------------------------------------------------------------- laço ---
class Stop(BaseException):
    """Encerra o laço do App depois de algumas voltas."""


class FakeCamera:
    def __init__(self, source, max_fps=5.0, compact=False):
        self.source, self.connected, self.seq, self.frame_time = source, True, 0, 0.0
        self.pid = None

    def read(self):
        self.seq += 1
        return np.full((480, 640, 3), (90, 140, 200), np.uint8), self.seq

    def wait(self, last_seq, timeout=2.0):
        return self.read()

    def stop(self):
        pass

    def ffmpeg_cpu(self):
        return None

    take_delay = ffmpeg_cpu


class AppTest(TempDataTest):
    """O App montado com câmera, modelos e broker falsos."""

    def setUp(self):
        super().setUp()
        self.ana, self.detector, self.recognizer = random_person(), FakeDetector(), FakeRecognizer()
        self.recognizer.embeddings = {100 + 120 * 0.3: self.ana}
        settings = Settings(cameras=[CameraConfig('Sala', 'a'), CameraConfig('Quarto', 'b')], steady_interval=0.0)
        storage.save_settings({'cameras': [{'room': c.room, 'source': c.source} for c in settings.cameras]})
        for name, value in (('load_settings', lambda: settings), ('limit_cpu', lambda n: None),
                            ('load_detector', lambda *a, **k: self.detector), ('load_recognizer', lambda: self.recognizer),
                            ('QualityModels', FakeQuality), ('Liveness', FakeLiveness), ('video_card_report', lambda: [])):
            mock.patch.object(app_module, name, value).start()
        mock.patch.object(room_module, 'Camera', FakeCamera).start()
        mock.patch.object(mqtt_module, 'mqtt_service', lambda: {'host': 'x', 'port': 1}).start()
        self.client = mock.patch.object(mqtt_module.mqtt, 'Client').start().return_value
        self.app = app_module.HomeAssistantApp()
        self.addCleanup(self.app.history.close)
        self.app.gallery.enroll([sample_of(self.ana) for _ in range(8)], 'Ana')

    def turns(self, n: int, each=lambda turn: None) -> int:
        """Roda o laço de verdade por `n` voltas; devolve quantas terminaram."""
        done = [0]

        def sleep(_seconds):
            done[0] += 1
            each(done[0])
            if done[0] >= n:
                raise Stop

        clock = types.SimpleNamespace(time=time.time, monotonic=time.monotonic, sleep=sleep, strftime=time.strftime, localtime=time.localtime)
        with mock.patch.object(app_module, 'time', clock), self.assertRaises(Stop):
            self.app.run()
        return done[0]


class LoopTest(AppTest):
    def test_the_loop_works_without_failures(self):  # controle: o arranjo do teste funciona
        self.detector.faces = [FakeFace(100, 100)]
        self.assertEqual(self.turns(4), 4)
        self.assertIn('Ana', self.app.rooms[0].engine.presence.seen)

    def test_one_camera_failing_does_not_stop_the_other(self):
        self.detector.faces = [FakeFace(100, 100)]
        broken = mock.patch.object(self.app.rooms[0].engine, 'process', side_effect=RuntimeError('quadro ruim'))
        with broken:
            self.assertEqual(self.turns(4), 4)
        self.assertIn('Ana', self.app.rooms[1].engine.presence.seen)
        self.assertTrue(any('quadro ruim' in line and 'Sala' in line for line in self.logged))
        self.assertLess(sum('quadro ruim' in line for line in self.logged), 3)  # não repete a cada volta

    def test_full_disk_does_not_stop_the_app(self):
        self.detector.faces = [FakeFace(100, 100)]
        self.app.gallery._saved_at, self.app.gallery._dirty = 0.0, True  # ex.: uma amostra aprendida
        with mock.patch.object(self.app.gallery.store, 'save', side_effect=OSError(28, 'No space left')) as save:
            self.assertEqual(self.turns(4), 4)
        self.assertEqual(save.call_count, 2)  # uma no laço (não a cada volta) e a última ao parar
        self.app.gallery.save(force=True)
        self.assertEqual([d['name'] for d in on_disk(storage.GALLERY)], ['Ana'])  # nada se perdeu

    def test_stopping_saves_what_was_not_saved_yet(self):
        self.detector.faces = [FakeFace(100, 100)]
        self.app.gallery.store.save_activity(None)  # o histórico já tem os contadores
        self.app.gallery.save(force=True)  # acabou de gravar: a próxima automática seria daqui a 60 s
        ana = self.app.gallery.by_name('Ana')
        file = self.dir / 'app.db'
        before = file.read_bytes()
        self.turns(2)
        self.assertIsNotNone(ana.last_seen)
        self.assertEqual(file.read_bytes(), before)  # ser reconhecida não regrava o cadastro: fica no histórico
        kept = History(storage.HISTORY)
        self.addCleanup(kept.close)
        self.assertEqual(kept.activity(), self.app.gallery.activity())

    def test_clock_going_back_does_not_put_the_loop_to_sleep(self):
        # o relógio volta 1 h no meio de uma volta: a pausa até a próxima seria de 1 h
        wall, sleeps = iter([10_000.0]), []

        def sleep(seconds):
            sleeps.append(seconds)
            raise Stop

        clock = types.SimpleNamespace(time=lambda: next(wall, 6400.0), monotonic=time.monotonic, sleep=sleep,
                                      strftime=time.strftime, localtime=time.localtime)
        with mock.patch.object(app_module, 'time', clock), self.assertRaises(Stop):
            self.app.run()
        self.assertLess(sleeps[0], 1.0)

    def test_stop_signal_ends_the_app(self):
        # como processo 1 do contêiner, sem tratar o SIGTERM ele é ignorado e o Docker mata o App após 10 s
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        with mock.patch.object(app_module, 'HomeAssistantApp'), mock.patch.object(app_module.os, 'execv'):
            app_module.main()
        with self.assertRaises(SystemExit):
            signal.raise_signal(signal.SIGTERM)

    def test_mesh_model_unavailable_does_not_stop_the_app(self):
        # a malha é baixada da internet na primeira vez que o interruptor é ligado
        self.detector.faces = [FakeFace(100, 100)]
        self.app.pub.rooms[0].mesh_on = True
        with mock.patch.object(app_module, 'load_mesher', side_effect=ConnectionError('sem internet')):
            self.assertEqual(self.turns(4), 4)


# ---------------------------------------------------------------- MQTT ---
class Broker:
    """Broker MQTT mínimo: aceita a conexão, guarda o que chega e envia comandos ao App."""

    def __init__(self, port: int = 0, refuse: bool = False):
        self.server = socket.create_server(('127.0.0.1', port))
        self.port, self.refuse = self.server.getsockname()[1], refuse
        self.received, self.conn = [], None
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.server.accept()
                stream = conn.makefile('rb')
                self._packet(stream)  # CONNECT
                conn.sendall(bytes([0x20, 2, 0, 5 if self.refuse else 0]))
                if self.refuse:
                    conn.close()
                    continue
                self.conn = conn
                while (packet := self._packet(stream)) is not None:
                    kind, body = packet
                    if kind & 0xF0 == 0x30:
                        size = int.from_bytes(body[:2], 'big')
                        self.received.append((body[2:2 + size].decode(), body[2 + size:]))
                    elif kind & 0xF0 == 0x80:
                        conn.sendall(bytes([0x90, 3]) + body[:2] + b'\x00')
            except OSError:
                if self.server.fileno() == -1:
                    return

    @staticmethod
    def _packet(stream):
        first = stream.read(1)
        if not first:
            return None
        size = shift = 0
        while True:
            byte = stream.read(1)[0]
            size |= (byte & 0x7F) << shift
            shift += 7
            if byte < 0x80:
                return first[0], stream.read(size)

    def send(self, topic: str, text: str):
        body = len(topic).to_bytes(2, 'big') + topic.encode() + text.encode()
        self.conn.sendall(bytes([0x30, len(body)]) + body)

    def close(self):
        self.server.close()
        if self.conn is not None:
            self.conn.close()


class BrokerTest(TempDataTest):
    BASE = f'{mqtt_module.PREFIX}/sala'

    def publisher(self, port: int):
        mock.patch.object(mqtt_module, 'mqtt_service', lambda: {'host': '127.0.0.1', 'port': port}).start()
        pub = mqtt_module.Publisher([CameraConfig('Sala', 'x')])

        def stop():
            pub.cli.disconnect()
            pub.cli.loop_stop()
        self.addCleanup(stop)
        return pub

    def broker(self, **kwargs) -> Broker:
        broker = Broker(**kwargs)
        self.addCleanup(broker.close)
        return broker

    def test_broker_down_at_start_connects_when_it_comes_back(self):
        with socket.create_server(('127.0.0.1', 0)) as free:
            port = free.getsockname()[1]
        self.publisher(port)  # ninguém ouvindo: não pode encerrar o App
        time.sleep(0.3)
        broker = self.broker(port=port)
        self.assertTrue(wait_for(lambda: (f'{self.BASE}/status', b'online') in broker.received, 15))

    def test_failure_in_a_command_keeps_mqtt_alive(self):
        broker = self.broker()
        self.publisher(broker.port)
        self.assertTrue(wait_for(lambda: (f'{self.BASE}/status', b'online') in broker.received, 10))
        mock.patch.object(threading, 'excepthook', lambda args: None).start()
        with mock.patch.object(storage, 'save_switches', side_effect=RuntimeError('erro inesperado')):
            broker.send(f'{self.BASE}/confirmar/set', 'OFF')
            time.sleep(0.5)
        broker.received.clear()
        broker.send(f'{self.BASE}/ligado/set', 'OFF')
        self.assertTrue(wait_for(lambda: (f'{self.BASE}/ligado/estado', b'OFF') in broker.received, 5))

    def test_switch_works_with_a_full_disk(self):
        broker = self.broker()
        self.publisher(broker.port)
        self.assertTrue(wait_for(lambda: (f'{self.BASE}/status', b'online') in broker.received, 10))
        mock.patch.object(threading, 'excepthook', lambda args: None).start()
        broker.received.clear()
        with mock.patch.object(storage.os, 'replace', side_effect=OSError(28, 'No space left')):
            broker.send(f'{self.BASE}/confirmar/set', 'OFF')
            self.assertTrue(wait_for(lambda: (f'{self.BASE}/confirmar/estado', b'OFF') in broker.received, 3))

    def test_refused_connection_is_not_logged_as_connected(self):
        self.publisher(self.broker(refuse=True).port)
        self.assertTrue(wait_for(lambda: any('MQTT' in line for line in self.logged), 5))
        self.assertFalse(any('MQTT conectado' in line for line in self.logged))

    def test_waits_for_the_supervisor_to_have_the_broker(self):
        good = mock.Mock(**{'json.return_value': {'result': 'ok', 'data': {'host': 'h', 'port': 1883}}})
        missing = mock.Mock(**{'json.return_value': {'result': 'error', 'message': 'Service not enabled'}})
        answers = [requests.ConnectionError('fora do ar'), missing, good]
        with mock.patch.object(supervisor.requests, 'get', side_effect=answers), \
                mock.patch.dict('os.environ', SUPERVISOR_TOKEN='x'), mock.patch.object(time, 'sleep'):
            self.assertEqual(supervisor.mqtt_service()['host'], 'h')


# -------------------------------------------------------------- câmera ---
class CameraClockTest(TempDataTest):
    def drained(self, lines: list[str]):
        messages = camera_module._FfmpegMessages()
        messages.drain(io.BytesIO('\n'.join(lines).encode()))
        return messages.pts

    def test_image_time_keeps_its_precision_after_days(self):
        # o ffmpeg do Debian escreve pts_time com 6 algarismos: passa a segundos inteiros aos 100 mil s
        # (27,8 h) e a "1e+06" aos 11,6 dias. O pts, inteiro, não perde nada
        for start in (100_000, 1_000_000):
            lines = ['[Parsed_showinfo_4 @ 0x55] config in time_base: 1/90000, frame_rate: 25/1']
            for n in range(5):
                t = start + 0.2 * n
                lines.append(f'[Parsed_showinfo_4 @ 0x55] n:{n:4d} pts:{round(t * 90000):7d} pts_time:{t:<7.6g} pos: -1')
            pts = self.drained(lines)
            with self.subTest(start=start):
                for n in range(5):
                    self.assertAlmostEqual(pts[n], start + 0.2 * n, places=3)

    def test_failure_to_start_ffmpeg_is_retried(self):
        with mock.patch.object(camera_module.threading.Thread, 'start'):
            cam = camera_module.Camera('rtsp://cam/x')
        attempts = []

        def popen(*_args, **_kwargs):
            attempts.append(1)
            if len(attempts) == 2:
                cam.running = False
            raise OSError(12, 'Cannot allocate memory')

        with mock.patch.object(camera_module.subprocess, 'Popen', popen), mock.patch.object(camera_module.time, 'sleep'):
            cam._ffmpeg_loop()
        self.assertEqual(len(attempts), 2)


if __name__ == '__main__':
    unittest.main()
