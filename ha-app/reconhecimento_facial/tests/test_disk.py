"""Gravação que espera o disco: a ordem das etapas é o que protege de uma queda de energia."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from adapters.homeassistant import backup, storage
from facerec import disk
from facerec.gallery import Gallery
from facerec.gallery.people_store import PeopleStore
from tests.helpers import random_person
from tests.test_robustness import TempDataTest


class DiskTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def test_the_content_reaches_the_disk_before_taking_the_place(self):
        path, done = self.dir / 'a.jpg', []
        path.write_bytes(b'antes')
        with mock.patch.object(disk.os, 'fsync', side_effect=lambda _: done.append(path.read_bytes())):
            disk.replace_file(path, b'depois')
        self.assertEqual((done, path.read_bytes(), list(self.dir.iterdir())), ([b'antes'], b'depois', [path]))

    def test_every_file_of_the_folders_is_waited_for(self):
        (self.dir / 'x' / 'y').mkdir(parents=True)
        for name in ('1', 'x/2', 'x/y/3'):
            (self.dir / name).write_bytes(b'.')
        with mock.patch.object(disk.os, 'fsync') as waited:
            disk.settle(self.dir, self.dir / 'nao_existe')
        self.assertEqual(waited.call_count, 6 if disk.OPENS_FOLDERS else 3)


class RestoreOrderTest(TempDataTest):
    def setUp(self):
        super().setUp()
        store = storage.people()
        self.gallery = Gallery(store, store.photos)
        self.gallery.save_photo(self.gallery.enroll([random_person()], 'Ana'), b'foto', 500.0)
        self.gallery.save(force=True)
        self.copy = self.dir / 'copia.zip'
        backup.pack_people(self.copy)

    def test_the_old_enrollment_leaves_only_after_the_copy_is_on_the_disk(self):
        order = []
        reset = PeopleStore.reset
        with mock.patch.object(disk.os, 'fsync', side_effect=lambda _: order.append('disco')), \
                mock.patch.object(PeopleStore, 'reset', lambda store: (order.append('troca'), reset(store))):
            self.assertEqual(backup.restore(self.copy), 2)
        self.assertEqual(order.count('troca'), 1)
        self.assertGreaterEqual(order.index('troca'), 3)  # a cópia do cadastro de agora, a foto e a galeria

    def test_the_folders_waited_for_are_those_of_the_files(self):
        waited = []
        with mock.patch.object(disk, 'OPENS_FOLDERS', True), mock.patch.object(disk, '_sync', lambda path, _: waited.append(path)):
            backup.restore(self.copy)
            storage.people().load()  # a conversão, na partida seguinte
        self.assertTrue({storage.PHOTOS, storage.GALLERY.parent} <= set(waited))
        self.assertEqual([p for p in waited if not p.is_relative_to(self.dir)], [])

    def test_stopping_before_the_end_keeps_the_old_enrollment(self):
        self.gallery.rename(self.gallery.identities[0], 'Ana Clara')
        self.gallery.save(force=True)
        with mock.patch.object(PeopleStore, 'reset', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            backup.restore(self.copy)
        store = storage.people()
        again = Gallery(store, store.photos)
        self.assertEqual([i.name for i in again.identities], ['Ana Clara'])
        self.assertEqual(again.photos.read(again.identities[0].id), b'foto')


if __name__ == '__main__':
    unittest.main()
