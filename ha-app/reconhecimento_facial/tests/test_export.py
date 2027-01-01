"""Cópia da galeria no /share: feita uma vez, apagada em 24 h, e nunca o que não é do App."""

import json
import types
from unittest import mock

from adapters.homeassistant import export, storage
from facerec.database import Database
from facerec.gallery import Gallery, PeopleStore

from tests import test_robustness as base
from tests.helpers import random_person, sample_of

HOUR = 3600


class ExportTest(base.TempDataTest):
    def setUp(self):
        super().setUp()
        self.now = 1_790_000_000.0
        clock = types.SimpleNamespace(time=lambda: self.now, monotonic=lambda: self.now)
        mock.patch.object(export, 'time', clock).start()
        mock.patch.object(export, 'log', self.logged.append).start()
        mock.patch.object(export, 'error_text', lambda what, e: f'{what}: {e}').start()
        store = storage.people()
        self.gallery = Gallery(store, store.photos)
        self.ana = self.gallery.enroll([sample_of(random_person())], 'Ana')
        self.gallery.save_photo(self.ana, b'jpeg', 300.0)
        self.gallery.save(force=True)
        self.person = store.folder / self.ana.id

    def start(self, wanted=True) -> export.ExportedCopy:
        """O App abrindo (o que foi anotado vem do disco)."""
        copy = export.ExportedCopy()
        copy.start(wanted)
        return copy

    def shared(self) -> set[str]:
        return {p.relative_to(storage.SHARE).as_posix() for p in storage.SHARE.rglob('*') if p.is_file()}

    def said(self, text: str) -> bool:
        return any(text in line for line in self.logged)

    def test_copy_is_deleted_after_a_day(self):
        copy = self.start()
        self.assertEqual(self.shared(), {'gallery.json', f'photos/{self.ana.id}.jpg'})
        self.now += 24 * HOUR - 60
        copy.tick()
        self.assertEqual(len(self.shared()), 2)
        self.now += 60
        copy.tick()
        self.assertFalse(storage.SHARE.exists())
        self.assertTrue((self.person / 'photo.jpg').exists())  # a de verdade fica
        self.assertTrue(self.said('Cópia da galeria apagada'))

    def test_daily_restart_with_the_option_on_neither_renews_nor_repeats_it(self):
        self.start()
        self.now += 15 * HOUR
        self.start()  # o servidor reinicia todo dia
        self.assertEqual(len(self.shared()), 2)
        self.now += 9 * HOUR
        self.start()
        self.assertFalse(storage.SHARE.exists())
        self.now += 24 * HOUR
        self.start()
        self.assertFalse(storage.SHARE.exists())

    def test_turning_the_option_off_and_on_exports_again(self):
        self.start()
        self.now += HOUR
        self.start(wanted=False)
        self.assertEqual(len(self.shared()), 2)  # desligar não apaga antes do prazo
        self.gallery.rename(self.ana, 'Nova')
        self.now += HOUR
        copy = self.start()
        text = (storage.SHARE / 'gallery.json').read_text()
        self.assertEqual([(d['id'], d['name']) for d in json.loads(text)['items']], [(self.ana.id, 'Nova')])
        self.now += 23 * HOUR
        copy.tick()
        self.assertEqual(len(self.shared()), 2)  # o prazo é o da cópia nova
        self.now += HOUR
        copy.tick()
        self.assertFalse(storage.SHARE.exists())

    def test_only_what_the_app_copied_is_deleted(self):
        copy = self.start()
        storage.RESTORE.write_text('do usuário')
        (storage.SHARE / 'photos' / 'outra.jpg').write_bytes(b'x')
        (storage.SHARE / 'gallery.json').write_text('outro arquivo no lugar')
        self.now += 25 * HOUR
        copy.tick()
        self.assertEqual(self.shared(), {'juntar_amostras.json', 'photos/outra.jpg', 'gallery.json'})
        self.assertTrue(self.said('não é mais o arquivo'))

    def test_failure_to_delete_is_tried_again(self):
        copy = self.start()
        self.now += 25 * HOUR
        with mock.patch.object(export.Path, 'unlink', side_effect=PermissionError('sem permissão')):
            copy.tick()
        self.assertEqual(len(self.shared()), 2)
        self.now += HOUR
        self.start(wanted=False)
        self.assertFalse(storage.SHARE.exists())

    def test_failed_copy_leaves_nothing_and_the_next_start_tries_again(self):
        with mock.patch.object(PeopleStore, 'exchange', side_effect=OSError('disco cheio')):
            self.start()
        self.assertFalse(storage.SHARE.exists())
        self.start()
        self.assertEqual(len(self.shared()), 2)

    def test_app_stopped_in_the_middle_of_the_copy(self):
        with mock.patch.object(export.shutil, 'copy2', side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            self.start()
        (storage.SHARE / 'gallery.json').write_text('pela metade')
        self.now += 25 * HOUR
        self.start(wanted=False)
        self.assertFalse(storage.SHARE.exists())

    def test_without_writing_the_date_nothing_is_exported(self):
        with mock.patch.object(Database, 'set', side_effect=OSError('cheio')):
            self.start()
        self.assertFalse(storage.SHARE.exists())

    def test_clock_that_went_back_does_not_stretch_the_deadline(self):
        copy = self.start()
        self.now -= 90 * 24 * HOUR
        copy._checked_at = None
        copy.tick()
        self.now += 24 * HOUR
        copy.tick()
        self.assertFalse(storage.SHARE.exists())

    def test_old_copy_only_gets_a_warning(self):
        storage.SHARE.mkdir()
        (storage.SHARE / 'gallery.json').write_text('de outra versão')
        copy = self.start(wanted=False)
        self.now += 48 * HOUR
        copy.tick()
        self.assertEqual(self.shared(), {'gallery.json'})
        self.assertTrue(self.said('não apaga automaticamente (gallery.json)'))

    def test_nothing_to_do_without_the_option(self):
        self.start(wanted=False).tick()
        self.assertEqual((storage.SHARE.exists(), self.logged), (False, []))

    def test_no_password_goes_to_the_shared_folder(self):
        storage.save_settings({'cameras': [{'room': 'Sala', 'source': 'rtsp://u:segredo@camera/1'}], 'shared': 'sala'})
        storage.database().set(access={'salt': '00', 'hash': 'segredo'})
        self.start()
        self.assertTrue(self.shared())
        self.assertFalse([p for p in storage.SHARE.rglob('*') if p.is_file() and b'segredo' in p.read_bytes()])
