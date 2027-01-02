"""Modo avulso (sem o Home Assistant): partida sem nada, login próprio, sem MQTT e cópia da galeria."""

import http.client
import json
import os
import subprocess
import sys
import threading
import time
import unittest
import zipfile
from unittest import mock

from adapters.homeassistant import __main__ as app_module
from adapters.homeassistant import access as access_module
from adapters.homeassistant import backup as backup_module
from adapters.homeassistant import mode, storage
from adapters.homeassistant.access import FIRST_WAIT, FREE_TRIES, Access
from adapters.homeassistant.backup import KEEP, GalleryBackup, restore
from adapters.homeassistant.people import Refused
from facerec import room as room_module
from facerec.database import Database
from facerec.gallery import Gallery
from tests.helpers import FakeDetector, FakeLiveness, FakeQuality, FakeRecognizer, random_person, sample_of
from tests.test_robustness import FakeCamera, TempDataTest

PASSWORD, OTHER = 'uma senha longa', 'outra senha longa'  # só dos testes


class ModeTest(unittest.TestCase):
    def test_the_variables_count_only_in_the_standalone_mode(self):
        with mock.patch.dict(os.environ, {'FACEREC_MQTT_HOST': 'broker', 'FACEREC_LISTEN': '127.0.0.1:9000', 'FACEREC_BACKUP': '/b'}):
            self.assertEqual((mode.own_broker(), mode.listen(), mode.backup_folder()), (None, ('0.0.0.0', 8099), None))
            with mock.patch.object(mode, 'STANDALONE', True):
                self.assertEqual((mode.own_broker()['host'], mode.own_broker()['port'], mode.listen()), ('broker', 1883, ('127.0.0.1', 9000)))
                self.assertEqual(mode.backup_folder().name, 'b')


    def test_a_real_start_uses_only_its_own_folder_and_nobody_is_known(self):
        code = ('from adapters.homeassistant import guided_video, storage\n'
                'print(storage.INITIAL_GALLERIES, all(p.is_relative_to(storage.DATA) for p in '
                '(storage.GALLERY, storage.SHARE, storage.APP_DB, storage.HISTORY, *(folder for folder, _ in guided_video.FOLDERS.values()))))')
        env = {**os.environ, 'FACEREC_STANDALONE': '1', 'FACEREC_DATA': 'dados'}
        done = subprocess.run([sys.executable, '-c', code], env=env, capture_output=True, text=True, timeout=60, check=True)
        self.assertEqual(done.stdout.strip(), '() True')


class AccessTest(TempDataTest):
    def setUp(self):
        super().setUp()
        mock.patch.object(access_module, 'log', self.logged.append).start()
        self.database = storage.database()
        self.access = Access(self.database)

    def create(self) -> str:
        return self.access.enter({'code': self.access.code, 'password': PASSWORD, 'again': PASSWORD}, 'a')

    def test_only_who_reads_the_log_creates_the_password(self):
        self.assertIn(self.access.code, self.logged[-1])
        for request, reason in (({'code': 'x', 'password': PASSWORD, 'again': PASSWORD}, 'Código'), ({'password': PASSWORD}, 'inválido'), (None, 'inválido'),
                                ({'code': self.access.code, 'password': 'curta', 'again': 'curta'}, 'pelo menos'),
                                ({'code': self.access.code, 'password': PASSWORD, 'again': OTHER}, 'iguais')):
            with self.subTest(request), self.assertRaisesRegex(Refused, reason):
                self.access.enter(request, 'a')
        self.assertIsNone(self.database.get('access'))
        token = self.create()
        self.assertTrue(self.access.valid(token))
        self.assertFalse(self.access.valid('') or self.access.valid('outro'))
        kept = self.database.path.read_bytes()
        self.assertNotIn(PASSWORD.encode(), kept)
        self.assertNotIn(token.encode(), kept)

    def test_the_login_survives_a_restart_and_ends_on_leaving_or_in_time(self):
        token = self.create()
        again = Access(self.database)
        self.assertEqual(again.code, '')
        self.assertTrue(again.valid(token))
        self.assertEqual([f['key'] for f in again.form()['fields']], ['password'])
        with mock.patch.object(access_module.time, 'time', return_value=time.time() + access_module.SESSION + 1):
            self.assertFalse(again.valid(token))
        again.leave(token)
        self.assertFalse(again.valid(token) or Access(self.database).valid(token))

    def test_wrong_passwords_wait_longer_and_only_for_that_address(self):
        self.create()
        with mock.patch.object(access_module.time, 'monotonic', return_value=1000.0) as clock:
            for _ in range(FREE_TRIES):
                with self.assertRaisesRegex(Refused, 'incorreta'):
                    self.access.enter({'password': 'errada'}, 'x')
            with self.assertRaisesRegex(Refused, 'Aguarde 30 s'):
                self.access.enter({'password': PASSWORD}, 'x')  # nem a certa entra durante a espera
            self.access.enter({'password': PASSWORD}, 'y')
            clock.return_value += FIRST_WAIT
            with self.assertRaisesRegex(Refused, 'incorreta'):
                self.access.enter({'password': 'errada'}, 'x')
            with self.assertRaisesRegex(Refused, 'Aguarde 60 s'):
                self.access.enter({'password': PASSWORD}, 'x')

    def test_the_memory_of_addresses_is_limited(self):
        self.create()
        with mock.patch.object(access_module, 'MAX_ADDRESSES', 3), mock.patch.object(access_module, '_hashed', return_value='x'):
            for n in range(6):
                with self.assertRaises(Refused):
                    self.access.enter({'password': 'errada'}, str(n))
        self.assertEqual(list(self.access._errors), ['3', '4', '5'])

    def test_changing_the_password_ends_the_other_sessions(self):
        token = self.create()
        with self.assertRaisesRegex(Refused, 'incorreta'):
            self.access.change({'current': 'errada', 'password': OTHER, 'again': OTHER}, 'a')
        new = self.access.change({'current': PASSWORD, 'password': OTHER, 'again': OTHER}, 'a')
        self.assertEqual((self.access.valid(token), self.access.valid(new)), (False, True))
        with self.assertRaisesRegex(Refused, 'incorreta'):
            self.access.enter({'password': PASSWORD}, 'a')

    def test_a_broken_password_opens_nothing_and_a_full_disk_keeps_the_old_password(self):
        token = self.create()
        with mock.patch.object(Database, 'change', side_effect=OSError('cheio')), self.assertRaisesRegex(Refused, 'gravar'):
            self.access.change({'current': PASSWORD, 'password': OTHER, 'again': OTHER}, 'a')
        self.assertTrue(self.access.valid(token))
        self.database.set(access={'salt': 3})
        broken = Access(self.database)
        self.assertTrue(broken.code)
        self.assertFalse(broken.valid(token))


    def test_a_forgotten_password_is_created_again_and_nothing_else_changes(self):
        token = self.create()
        storage.save_prefs({'record_guided': True})
        access_module.forget_password(self.database)
        again = Access(self.database)
        self.assertTrue(again.code)
        self.assertFalse(again.valid(token))
        self.assertEqual(storage.load_prefs(), {'record_guided': True})


class StandaloneAppTest(TempDataTest):
    def setUp(self):
        super().setUp()
        self.detector = FakeDetector()
        mock.patch.object(mode, 'STANDALONE', True).start()
        mock.patch.object(access_module, 'log', self.logged.append).start()
        for name, value in (('limit_cpu', lambda n: None), ('load_detector', lambda *a, **k: self.detector), ('load_recognizer', FakeRecognizer),
                            ('QualityModels', FakeQuality), ('Liveness', FakeLiveness), ('video_card_report', lambda: [])):
            mock.patch.object(app_module, name, value).start()
        mock.patch.object(room_module, 'Camera', FakeCamera).start()
        self.start()

    def start(self):
        self.app = app_module.HomeAssistantApp()
        self.addCleanup(self.app.history.close)

    def serve(self) -> int:
        server = self.app.panel.start(('127.0.0.1', 0))
        stop = threading.Event()

        def loop():
            while not stop.wait(0.01):
                self.app.panel.tick()

        worker = threading.Thread(target=loop, daemon=True)
        worker.start()
        for cleanup in (server.server_close, server.shutdown, worker.join, stop.set):
            self.addCleanup(cleanup)
        return server.server_address[1]

    def request(self, method, path, body=None, cookie='', **headers):
        link = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        try:
            link.request(method, path, None if body is None else json.dumps(body),
                         {'Cookie': cookie, **({'Content-Type': 'application/json'} if body is not None else {}), **headers})
            answer = link.getresponse()
            return answer.status, answer.read().decode(), answer.headers
        finally:
            link.close()

    def test_it_starts_with_nothing_and_accepts_the_first_camera(self):
        self.assertEqual((self.app.rooms, self.app.settings.cameras), ([], []))
        self.assertTrue(any('Sem MQTT' in line for line in self.logged))
        status = self.app.panel.status()
        self.assertEqual((status['rooms'], status['own_login']), ([], True))
        self.assertIn('Nenhuma câmera', status['empty'])
        self.app.panel.switch({'on': False})
        ident = self.app.gallery.enroll([sample_of(random_person())], 'Ana').id
        self.assertEqual(self.app.panel.gallery.person(ident)['camera']['rooms'], [])
        self.assertEqual(self.app.panel.config.camera('')['motion_label'], '')
        self.app.panel.config.tune({'values': {'threshold': 0.55}})  # ajuste antes da primeira câmera
        self.app.panel.config.save_camera({'name': 'Entrada', 'source': 'rtsp://camera/1'})
        self.start()
        self.assertEqual([r.camera.room for r in self.app.rooms], ['Entrada'])
        self.assertEqual((self.app.settings.threshold, self.app.settings.shared), (0.55, mode.SHARED))

    def test_nothing_answers_without_the_login(self):
        self.port = self.serve()
        for method, path, body in [('GET', f'/api/{p}', None) for p in ('status', 'people', 'person', 'photo', 'live', 'video', 'boxes', 'faces', 'settings',
                                                                       'camera', 'history', 'image', 'state', 'x')] + \
                                  [('POST', f'/api/{p}', {}) for p in ('region', 'person', 'settings', 'camera', 'camera/delete', 'camera/test', 'switch',
                                                                       'step', 'move', 'password', 'logout', 'x')]:
            with self.subTest(path=path, method=method):
                self.assertEqual(self.request(method, path, body, cookie='facerec_session=falsa')[0], 401)
        status, page, headers = self.request('GET', '/')
        self.assertEqual(status, 200)
        self.assertIn('id="entrada"', page)
        self.assertNotIn('id="abas"', page)
        self.assertIn("frame-ancestors 'none'", headers['Content-Security-Policy'])

    def test_entering_leaving_and_changing_the_password_on_the_page(self):
        self.port = self.serve()
        self.assertEqual(json.loads(self.request('GET', '/api/login')[1])['fields'][0]['key'], 'code')
        self.assertEqual(self.request('POST', '/api/login', {'code': 'x', 'password': PASSWORD, 'again': PASSWORD})[0], 409)
        status, _, headers = self.request('POST', '/api/login', {'code': self.app.panel.access.code, 'password': PASSWORD, 'again': PASSWORD})
        self.assertEqual(status, 200)
        for word in ('HttpOnly', 'SameSite=Strict'):
            self.assertIn(word, headers['Set-Cookie'])
        self.assertNotIn('Secure', headers['Set-Cookie'])
        cookie = headers['Set-Cookie'].split(';')[0]
        self.assertIn('id="abas"', self.request('GET', '/', cookie=cookie)[1])
        self.assertEqual(self.request('GET', '/api/status', cookie=cookie)[0], 200)
        self.assertEqual(self.request('POST', '/api/switch', {'on': True}, cookie)[0], 200)
        changed = self.request('POST', '/api/password', {'current': PASSWORD, 'password': OTHER, 'again': OTHER}, cookie)
        new = changed[2]['Set-Cookie'].split(';')[0]
        self.assertEqual([self.request('GET', '/api/status', cookie=c)[0] for c in (cookie, new)], [401, 200])
        left = self.request('POST', '/api/logout', {}, new)
        self.assertIn('Max-Age=0', left[2]['Set-Cookie'])
        self.assertEqual(self.request('GET', '/api/status', cookie=new)[0], 401)
        secure = self.request('POST', '/api/login', {'password': OTHER}, **{'X-Forwarded-Proto': 'https'})
        self.assertIn('Secure', secure[2]['Set-Cookie'])


class BackupTest(TempDataTest):
    def setUp(self):
        super().setUp()
        mock.patch.object(backup_module, 'log', self.logged.append).start()
        self.folder = self.dir / 'copias'
        store = storage.people()
        self.gallery = Gallery(store, store.photos)
        self.ident = self.gallery.enroll([sample_of(random_person())], 'Ana').id
        self.gallery.photos.write(self.ident, b'foto')
        self.gallery.save(True)

    def test_one_copy_a_day_without_passwords_and_only_the_last_ones(self):
        storage.save_settings({'cameras': [{'room': 'Sala', 'source': 'rtsp://u:segredo@h'}]})
        self.folder.mkdir()
        for day in range(1, KEEP + 3):
            (self.folder / f'galeria-2020-01-{day:02}.zip').touch()
        (self.folder / 'de outra pessoa.zip').touch()
        backup = GalleryBackup(self.folder)
        backup.tick()
        backup.tick()
        names = sorted(p.name for p in self.folder.iterdir())
        self.assertEqual(len(names), KEEP + 1)  # e o arquivo que não é do App
        with zipfile.ZipFile(self.folder / names[-1]) as pack:
            self.assertEqual({n.split('/')[0] for n in pack.namelist()}, {'gallery.json', 'photos'})
            self.assertFalse([n for n in pack.namelist() if b'segredo' in pack.read(n)])
        GalleryBackup(None).tick()

    def test_an_empty_gallery_makes_no_copy(self):
        self.gallery.delete([self.ident])
        self.gallery.save(True)
        GalleryBackup(self.folder).tick()
        storage.people().folder.rmdir()
        GalleryBackup(self.folder).tick()
        self.assertFalse(self.folder.exists())

    def test_a_copy_brings_the_people_back(self):
        GalleryBackup(self.folder).tick()
        copy = next(self.folder.iterdir())
        self.gallery.delete([self.ident])
        self.gallery.save(True)
        self.assertEqual(restore(copy), 2)
        store = storage.people()
        back = Gallery(store, store.photos)
        self.assertEqual([i.id for i in back.identities], [self.ident])
        self.assertEqual(back.photos.read(self.ident), b'foto')
        back.rename(back.identities[0], 'Ana Clara')
        restore(copy)  # por cima de quem está cadastrado: o de agora vira antes uma cópia
        store = storage.people()
        self.assertEqual([i.name for i in Gallery(store, store.photos).identities], ['Ana'])
        before = sorted(self.dir.glob('antes-de-restaurar-*.zip'))[-1]
        with zipfile.ZipFile(before) as pack:
            self.assertIn('Ana Clara', pack.read('gallery.json').decode())

    def test_a_strange_file_is_refused_or_ignored(self):
        strange = self.dir / 'x.zip'
        with zipfile.ZipFile(strange, 'w') as pack:
            pack.writestr('../fora.txt', 'x')
        with self.assertRaisesRegex(ValueError, 'incompleta'):
            restore(strange)
        with zipfile.ZipFile(strange, 'w') as pack:
            pack.writestr('gallery.json', '{}')
            pack.writestr('photos/../../fora.txt', 'x')
        self.assertEqual(restore(strange), 1)
        strange.write_bytes(strange.read_bytes()[:40])  # cortado
        with self.assertRaisesRegex(ValueError, 'incompleta'):
            restore(strange)


if __name__ == '__main__':
    unittest.main()
