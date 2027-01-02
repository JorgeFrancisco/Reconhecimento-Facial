"""Câmeras e ajustes: dos arquivos de até a 1.8.0 para o banco do App, sem perder nada nem espalhar senhas."""

import json
from unittest import mock

from adapters.homeassistant import storage
from facerec.database import Database
from tests.test_robustness import TempDataTest

CAMERAS = [{'room': 'Sala', 'source': 'rtsp://u:segredo@h/1', 'key': 'sala', 'motion_entity': 'binary_sensor.x', 'detect_source': ''},
           {'room': 'Quarto', 'source': 'rtsp://h/2', 'key': 'dormitorio', 'motion_entity': '', 'detect_source': 'rtsp://h/3'}]
FILES = {
    'settings.json': {'cameras': CAMERAS, 'threshold': 0.45, 'shared': 'sala'},
    'switches.json': {'all_on': False, 'rooms_off': ['sala'], 'photos_off': ['sala', 'dormitorio'], 'angle_on': []},
    'exclusion.json': {'dormitorio': {'cells': [[1, 2]]}},
    'prefs.json': {'record_guided': True},
    'terms.json': {'version': 1, 'at': 5},
    'access.json': {'salt': '00ff', 'hash': 'resultado', 'sessions': {'marca': 9e9}},
    'exported.json': {'at': 1.0, 'files': {}, 'option_off': True},
}


class FilesTest(TempDataTest):
    def write(self, **changes):
        for name, content in FILES.items():
            (self.dir / name).write_text(json.dumps(content), encoding='utf-8')
        (self.dir / 'testando_placa').touch()

    def check(self):
        found = storage.load_settings()
        self.assertEqual(found, FILES['settings.json'])
        self.assertEqual(storage.load_switches(), (False, {'rooms_off': {'sala'}, 'photos_off': {'sala', 'dormitorio'}}))
        self.assertEqual((storage.load_regions(), storage.load_prefs()), (FILES['exclusion.json'], FILES['prefs.json']))
        db = storage.database()
        self.assertEqual((db.get('terms'), db.get('exported'), db.get('testing_card')), (FILES['terms.json'], FILES['exported.json'], True))
        self.assertEqual((db.get('access'), db.rows('SELECT * FROM sessions')), ({'salt': '00ff', 'hash': 'resultado'}, [('marca', 9e9)]))

    def test_everything_goes_to_the_database_once(self):
        self.write()
        self.check()
        self.assertEqual({p.name for p in self.dir.iterdir()}, {'app.db'})
        storage._open.clear()
        (self.dir / 'prefs.json').write_text('{"record_guided": false}', encoding='utf-8')  # já convertido: não volta atrás
        self.check()

    def test_a_full_disk_leaves_the_files_and_tries_again(self):
        self.write()
        before = {p.name: p.read_bytes() for p in self.dir.iterdir()}
        with mock.patch.object(storage, '_write_regions', side_effect=OSError(28, 'cheio')), self.assertRaises(OSError):
            storage.database()
        self.assertEqual({p.name: p.read_bytes() for p in self.dir.iterdir() if p.name != 'app.db'}, before)
        self.check()

    def test_the_models_folder_gets_the_new_name(self):
        old, new = self.dir / 'modelos', self.dir / 'models'
        with mock.patch.multiple(storage, LEGACY_MODELS=old, MODELS=new):
            self.assertEqual((storage.models_folder(), new.exists()), (new, False))
            old.mkdir()
            (old / 'a.onnx').write_bytes(b'a')
            for _ in range(2):
                self.assertEqual((storage.models_folder(), (new / 'a.onnx').read_bytes(), old.exists()), (new, b'a', False))

    def test_a_stop_before_the_files_are_removed(self):
        self.write()
        with mock.patch.object(storage, '_remove_files', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            storage.database()
        self.check()
        self.assertFalse((self.dir / 'settings.json').exists())

    def test_a_broken_file_uses_its_copy_and_does_not_hold_the_others(self):
        self.write()
        (self.dir / 'settings.json').replace(self.dir / 'settings.json.bak')
        for content in (b'{', b'[]', b'\xff\xfe'):
            (self.dir / 'settings.json').write_bytes(content)
        self.check()
        self.assertTrue(any('settings.json ilegível' in line for line in self.logged))

    def test_a_removed_camera_takes_its_region_and_switches(self):
        self.write()
        kept = storage.load_settings()
        self.assertTrue(storage.save_settings({**kept, 'cameras': kept['cameras'][:1]}))
        self.assertEqual((storage.load_regions(), storage.load_switches()[1]), ({}, {'rooms_off': {'sala'}, 'photos_off': {'sala'}}))

    def test_changing_an_address_keeps_the_region_and_the_switches(self):
        self.write()
        kept = storage.load_settings()
        kept['cameras'][1] |= {'source': 'rtsp://h/novo', 'room': 'Dormitório'}
        kept['cameras'].reverse()
        self.assertTrue(storage.save_settings(kept))
        self.assertEqual(storage.load_settings(), kept)
        self.assertEqual((storage.load_regions(), storage.load_switches()[1]['photos_off']), (FILES['exclusion.json'], {'sala', 'dormitorio'}))

    def test_what_cannot_be_saved_is_told_and_changes_nothing(self):
        self.write()
        self.check()
        with mock.patch.object(Database, 'change', side_effect=OSError(28, 'cheio')):
            self.assertEqual([storage.save_settings({'cameras': []}), storage.save_switches(True, {}), storage.save_regions({}), storage.save_prefs({})],
                             [False] * 4)
        self.assertFalse(storage.save_switches(True, {'rooms_off': {'não existe'}}))
        self.check()
