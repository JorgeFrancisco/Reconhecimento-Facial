"""Uma pasta por pessoa: conversão, queda no meio, arquivo estragado, exclusão e a atividade no banco."""

import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from facerec.gallery import EmbeddingModel, Gallery, GalleryStore, PeopleStore, PhotoStore
from facerec.gallery import gallery as gallery_module
from facerec.gallery import people_store, store as store_module
from facerec.gallery.store import OLD_COPY_KEEP
from facerec.history import History
from facerec import history as history_module
from facerec import records

from tests.helpers import on_disk, random_person, sample_of

MODEL = EmbeddingModel('m-1', 512)


class PeopleTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(mock.patch.stopall)
        self.dir = Path(tmp.name)
        self.path, self.folder = self.dir / 'gallery.json', self.dir / 'people'
        self.logged = []
        for module in (gallery_module, people_store, store_module, history_module):
            mock.patch.object(module, 'log', self.logged.append).start()

    def open(self) -> Gallery:
        store = PeopleStore(self.path, model=MODEL)
        return Gallery(store, store.photos)

    def old(self, names=('Ana', 'Bia')) -> Gallery:
        """Uma galeria da 1.7: arquivo único e pasta de fotos."""
        gallery = Gallery(GalleryStore(self.path, model=MODEL), PhotoStore(self.dir / 'photos'))
        for name in names:
            person = random_person()
            identity = gallery.enroll([sample_of(person) for _ in range(6)], name)
            gallery.add_samples(identity, [sample_of(person) for _ in range(3)], night=True)
            gallery.photos.write(identity.id, name.encode())
        return gallery

    def people(self, gallery) -> list[dict]:
        return sorted((i.to_dict() for i in gallery.identities), key=lambda d: d['id'])

    def files(self, name='') -> set[str]:
        return {p.relative_to(self.dir).as_posix() for p in (self.dir / name).rglob('*') if p.is_file()}


class ConversionTest(PeopleTest):
    def test_each_person_gets_a_folder_with_the_same_samples_and_photo(self):
        before = self.old()
        original, expected = self.path.read_bytes(), self.people(before)
        gallery = self.open()
        self.assertEqual(self.people(gallery), expected)
        self.assertEqual([gallery.photo(i) for i in gallery.identities], [b'Ana', b'Bia'])
        self.assertEqual(self.files('people'), {f'people/{i.id}/{name}' for i in gallery.identities for name in ('person.json', 'photo.jpg')})
        self.assertEqual((self.dir / 'gallery.json.anterior').read_bytes(), original)
        self.assertEqual(len(self.files('photos.anterior')), 2)
        self.assertFalse(self.path.exists() or (self.dir / 'gallery.json.bak').exists() or (self.dir / 'photos').exists())
        self.assertEqual(self.people(self.open()), expected)  # e só converte uma vez
        self.assertEqual(sum('uma pasta por pessoa' in line for line in self.logged), 1)

    def test_stopping_at_any_write_loses_nobody(self):
        """O App cai em cada troca de nome da conversão, uma por vez, e abre de novo."""
        expected, n = self.people(self.old()), 0
        start = self.dir.with_name(self.dir.name + '-antes')
        shutil.copytree(self.dir, start)
        self.addCleanup(shutil.rmtree, start)
        real = os.replace
        while True:
            left = [n]

            def replace(a, b):
                if left[0] == 0:
                    raise KeyboardInterrupt
                left[0] -= 1
                real(a, b)
            shutil.rmtree(self.dir)
            shutil.copytree(start, self.dir)
            try:
                with mock.patch.object(os, 'replace', replace):
                    self.open()
                finished = True
            except KeyboardInterrupt:
                finished = False
            again = self.open()
            self.assertEqual(self.people(again), expected, n)
            self.assertEqual([again.photo(i) is not None for i in again.identities], [True, True], n)
            self.assertFalse(self.path.exists() or (self.dir / 'people.tmp').exists(), n)
            if finished:
                break
            n += 1
        self.assertGreater(n, 4)

    def test_a_full_disk_keeps_the_old_format_and_tries_again(self):
        expected = self.people(self.old())
        with mock.patch.object(people_store.shutil, 'rmtree'), mock.patch.object(GalleryStore, 'save', side_effect=OSError(28, 'cheio')):
            gallery = self.open()
            self.assertEqual(self.people(gallery), expected)
            self.assertEqual(gallery.photo(gallery.identities[0]), b'Ana')
        self.assertFalse(self.folder.exists())
        gallery.mark_dirty()
        self.assertEqual(self.people(self.open()), expected)
        self.assertTrue(self.folder.exists())

    def test_what_does_not_match_is_not_used(self):
        expected = self.people(self.old())
        save = GalleryStore.save
        with mock.patch.object(GalleryStore, 'save', lambda store, items: save(store, [{**d, 'name': 'outro'} for d in items])):
            self.assertEqual(self.people(self.open()), expected)
        self.assertFalse(self.folder.exists())
        self.assertEqual(self.people(self.open()), expected)

    def test_only_the_copy_of_the_old_file_was_left(self):
        expected = self.people(self.old())
        os.replace(self.path, self.dir / 'gallery.json.bak')
        self.assertEqual(self.people(self.open()), expected)

    def test_an_old_file_that_shows_up_later_is_left_alone(self):
        self.old()
        self.open()
        self.path.write_text('{}', encoding='utf-8')
        self.assertEqual(len(self.open().identities), 2)
        self.assertEqual(self.path.read_text(encoding='utf-8'), '{}')
        self.assertIn('ignorado', ''.join(self.logged))

    def test_the_old_ones_leave_after_their_time(self):
        self.old()
        store = self.open().store
        store.remove_old_copy()
        self.assertTrue(store.kept.exists() and store.kept_photos.exists())
        for path in (store.kept, store.kept_photos):
            past = path.stat().st_mtime - OLD_COPY_KEEP - 60
            os.utime(path, (past, past))
        store.remove_old_copy()
        self.assertFalse(store.kept.exists() or store.kept_photos.exists())


class FilesTest(PeopleTest):
    def setUp(self):
        super().setUp()
        self.gallery = self.open()
        self.ana, self.bia = (self.gallery.enroll([sample_of(random_person()) for _ in range(5)], name) for name in ('Ana', 'Bia'))

    def file(self, identity, name='person.json') -> Path:
        return self.folder / identity.id / name

    def test_only_who_changed_is_written(self):
        before = self.file(self.bia).stat().st_mtime_ns, self.files('people')
        self.gallery.rename(self.ana, 'Ana Clara')
        self.assertEqual((self.file(self.bia).stat().st_mtime_ns, self.files('people')), (before[0], before[1] | {f'people/{self.ana.id}/person.json.bak'}))

    def test_a_broken_file_uses_the_copy_and_never_reaches_the_others(self):
        self.gallery.rename(self.ana, 'Ana Clara')
        self.file(self.ana).write_text('{"vers', encoding='utf-8')
        self.assertEqual({i.name for i in self.open().identities}, {'Ana', 'Bia'})  # a versão anterior da Ana
        for name in ('person.json', 'person.json.bak'):
            self.file(self.ana, name).write_text('x', encoding='utf-8')
        again = self.open()
        self.assertEqual([i.name for i in again.identities], ['Bia'])
        self.assertIn('As outras não são afetadas', ''.join(self.logged))
        again.mark_dirty()
        self.assertEqual(len(list(self.file(self.ana).parent.glob('*corrompida*'))), 3)  # nada foi apagado

    def test_stopping_between_the_two_swaps_keeps_the_person(self):
        os.replace(self.file(self.ana), self.file(self.ana, 'person.json.bak'))
        self.assertEqual({i.name for i in self.open().identities}, {'Ana', 'Bia'})

    def test_who_is_deleted_leaves_everything(self):
        shutil.rmtree(self.folder)
        self.old()
        gallery = self.open()
        ana = gallery.by_name('Ana')
        (self.folder / ana.id / 'person.json.corrompida-1').write_text('x')
        gallery.delete([ana.id])
        self.assertFalse((self.folder / ana.id).exists())
        left = ''.join(self.files()) + ''.join((self.dir / f).read_text(encoding='latin-1') for f in self.files())
        self.assertNotIn(ana.id, left)
        self.assertEqual([i.name for i in self.open().identities], ['Bia'])

    def test_stopping_while_deleting_does_not_bring_the_person_back(self):
        with mock.patch.object(people_store.shutil, 'rmtree', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.gallery.delete([self.ana.id])
        self.assertEqual([i.name for i in self.open().identities], ['Bia'])
        self.assertEqual([p.name for p in self.folder.iterdir()], [self.bia.id])

    def test_a_visitor_joined_to_a_person_leaves_only_one_folder(self):
        visitor = self.gallery.enroll([sample_of(random_person())])
        self.gallery.photos.write(visitor.id, b'foto')
        visitor.photo_score = 500.0
        self.gallery.name_visitor(visitor, 'Ana', [])
        self.assertEqual({p.name for p in self.folder.iterdir()}, {self.ana.id, self.bia.id})
        self.assertEqual(self.open().photo(self.ana), b'foto')

    def test_the_exchange_file_brings_everyone_to_a_new_place(self):
        text = self.gallery.store.bundle()
        self.assertEqual(json.loads(text)['model'], 'm-1')
        shutil.rmtree(self.folder)
        self.path.write_text(text, encoding='utf-8')
        self.assertEqual(self.people(self.open()), self.people(self.gallery))


class ActivityTest(PeopleTest):
    """O que muda a cada reconhecimento fica no banco."""

    def setUp(self):
        super().setUp()
        self.gallery = self.open()
        self.ana = self.gallery.enroll([sample_of(random_person())], 'Ana')

    def open_history(self) -> History:
        history = History(self.dir / 'history.db')
        self.addCleanup(history.close)
        return history

    def seen(self, gallery, at: float):
        identity = gallery.by_name('Ana')
        gallery.count_recognition(identity)
        gallery.mark_seen(identity, at, 'Sala')
        gallery.note_face_light(identity, 'sala', 120)

    def test_without_the_database_it_goes_to_the_file(self):
        self.seen(self.gallery, 50.0)
        self.gallery.save(force=True)
        self.assertEqual((on_disk(self.path)[0]['last_seen'], self.open().identities[0].recognitions), (50.0, 2))

    def test_with_it_the_file_is_not_written_and_the_newest_one_is_used(self):
        history = self.open_history()
        self.gallery.store.activity_apart = True
        file = self.folder / self.ana.id / 'person.json'
        before = file.read_bytes()
        self.seen(self.gallery, 50.0)
        self.gallery.save(force=True)
        self.gallery.mark_dirty()
        self.assertEqual(file.read_bytes(), before)
        history.sync_people({self.ana.id: 'Ana'})
        history.save_activity(self.gallery.activity())
        history.save_activity(self.gallery.activity())
        again = self.open()
        self.assertEqual(again.identities[0].recognitions, 1)
        again.take_activity(history.activity())
        self.assertEqual(again.activity(), self.gallery.activity())
        self.seen(again, 90.0)
        again.take_activity(history.activity())  # o banco é mais velho: vale o que já se sabe
        self.assertEqual((again.identities[0].last_seen, again.identities[0].recognitions), (90.0, 3))
        history.close()
        self.assertIsNone(history.activity())

    def test_a_database_of_the_version_1_7_gets_the_new_columns(self):
        history = self.open_history()
        history.sync_people({self.ana.id: 'Ana'})
        history.close()
        db = sqlite3.connect(self.dir / 'history.db')
        for column in records.PEOPLE_ACTIVITY:
            db.execute(f'ALTER TABLE people DROP COLUMN {column.split()[0]}')
        db.execute('PRAGMA user_version = 2')
        db.commit()
        db.close()
        history = self.open_history()
        self.assertEqual(history.activity(), {})
        history.save_activity(self.gallery.activity())
        self.assertEqual(history.activity(), self.gallery.activity())


if __name__ == '__main__':
    unittest.main()
