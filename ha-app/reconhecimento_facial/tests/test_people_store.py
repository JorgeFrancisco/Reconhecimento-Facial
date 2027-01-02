"""O cadastro nos dois bancos (pessoas e amostras): conversão, queda no meio, arquivo e banco estragados, exclusão e atividade."""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from facerec import database as database_module
from facerec import history as history_module
from facerec import records
from facerec.database import Database
from facerec.gallery import EmbeddingModel, Gallery, NewerGalleryError, OtherModelError, PeopleStore
from facerec.gallery import gallery as gallery_module
from facerec.gallery import people_store
from facerec.gallery import store as store_module
from facerec.gallery import suspended as suspended_module
from facerec.gallery import sample_file
from facerec.gallery.sample import info_of, pack
from facerec.gallery.sample_file import SampleFile, to_blob
from facerec.gallery.store import BROKEN_KEEP
from facerec.gallery.suspects import Strong, fingerprint
from facerec.gallery.suspended import FROM_ENTRY
from facerec.history import History
from facerec.second_opinion import SecondOpinion

from tests.helpers import random_person, sample_of, with_similarity

MODEL, BIGGER = EmbeddingModel('m-1', 512), EmbeddingModel('maior', 4)
WHY = Strong('', 'Cleo', ('teste',), {'a': 0.5})


class PeopleTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(mock.patch.stopall)
        self.dir = Path(tmp.name) / 'data'
        self.dir.mkdir()
        self.path, self.folder = self.dir / 'gallery.json', self.dir / 'people'
        self.logged = []
        for module in (gallery_module, people_store, store_module, suspended_module, history_module, database_module, sample_file):
            mock.patch.object(module, 'log', self.logged.append).start()

    def open(self, model=MODEL) -> Gallery:
        store = PeopleStore(self.path, model=model)
        return Gallery(store, store.photos)

    def fill(self, names=('Ana', 'Bia', 'Cleo')) -> Gallery:
        """Pessoas com foto, amostras nas duas luzes, suspensas, uma restaurada, um par confirmado e os pares do segundo modelo."""
        gallery = self.open()
        for name in names:
            person = random_person()
            identity = gallery.enroll([with_similarity(person, 0.7) for _ in range(6)], name)
            gallery.add_samples(identity, [with_similarity(person, 0.7) for _ in range(3)], night=True)
            gallery.save_photo(identity, name.encode(), 200.0)
        ana, bia, cleo = self.ids = [i.id for i in gallery.identities]
        self.entry = sample_of(random_person())
        gallery._hold([gallery._record(gallery.get(ana), self.entry, False, FROM_ENTRY, 5.0, WHY)])
        gallery.suspend([(ana, False, gallery.get(ana).prototypes[2], WHY), (bia, False, gallery.get(bia).prototypes[0], WHY)])
        gallery.suspend([(cleo, True, gallery.get(cleo).night_prototypes[0], WHY)])
        gallery.restore_suspended(gallery.quarantine.of(cleo))
        gallery.quarantine.different = [sorted((ana, bia))]
        gallery.quarantine.save()
        gallery.store.save_pairs({code: [0.25] * 4 for codes in self.codes(gallery).values() for code in codes}, BIGGER)
        gallery.save(force=True)
        return gallery

    def to_old(self, gallery, one_file=True) -> None:
        """Deixa a pasta como a 1.7.1 (arquivo único) ou a 1.8.0 (um arquivo por pessoa) deixava."""
        files, photos = dict(gallery.store.exchange()), {k: p.read_bytes() for k, p in gallery.store.photo_files().items()}
        for path in self.dir.iterdir():
            shutil.rmtree(path) if path.is_dir() else path.unlink()
        for name, text in files.items():
            if name != 'gallery.json' or one_file:
                (self.dir / name).write_text(text, encoding='utf-8')
        if one_file:
            (self.dir / 'photos').mkdir()
            for name, data in photos.items():
                (self.dir / name).write_bytes(data)
            return
        whole = json.loads(files['gallery.json'])
        for item in whole['items']:
            folder = self.folder / item['id']
            folder.mkdir(parents=True)
            for name in ('person.json', 'person.json.bak'):
                (folder / name).write_text(json.dumps({**whole, 'items': [item]}), encoding='utf-8')
            (folder / 'photo.jpg').write_bytes(photos[f'photos/{item["id"]}.jpg'])

    def to_files(self, gallery) -> None:
        """Deixa a pasta como a 1.11.0 deixava: uma pasta por amostra, e o banco do App na estrutura 1."""
        pairs = {code: (model, v.tolist()) for code, model, v in gallery.store.samples.pairs()}
        for s in list(gallery.store.samples.read(512)):
            folder = self.folder / s.person_id / 'samples' / s.code
            folder.mkdir(parents=True)
            (folder / 'sample.json').write_text(json.dumps({'version': 5, 'model': 'm-1', 'light': s.light, **pack(s.sample)}), encoding='utf-8')
            if s.code in pairs:
                (folder / 'second.json').write_text(json.dumps({'model': pairs[s.code][0], 'v': pairs[s.code][1]}), encoding='utf-8')
        for path in self.dir.glob('samples.db*'):
            path.unlink()
        with closing(sqlite3.connect(self.dir / 'app.db')) as db:
            db.execute('PRAGMA user_version = 1')

    def codes(self, gallery) -> dict[str, set[str]]:
        """ID -> todas as amostras, em uso ou suspensas."""
        return {i.id: {fingerprint(s) for s in i.all_prototypes} | {s.code for s in gallery.quarantine.of(i.id)} for i in gallery.identities}

    def state(self, gallery) -> dict:
        """Tudo o que se sabe das pessoas. A ordem das amostras só importa na primeira."""
        people, held_original = {}, {s.identity_id for s in gallery.quarantine.samples if s.original}
        for i in gallery.identities:
            d = i.to_dict()
            first = None if i.id in held_original else json.dumps((d['prototypes'] or d['night_prototypes'])[0])
            people[i.id] = {**d, 'first': first, 'photo': gallery.photo(i),
                            **{k: sorted(json.dumps(s, sort_keys=True) for s in d[k]) for k in ('prototypes', 'night_prototypes')}}
        q = gallery.quarantine
        held = sorted((s.code, s.identity_id, s.person, s.origin, s.night, s.since, s.resembles, s.resembles_id, s.evidence, s.measures, s.original,
                       fingerprint(s.vector)) for s in q.samples)
        return {'people': people, 'held': held, 'released': {k: sorted(v) for k, v in q.released.items()}, 'different': q.different,
                'pairs': {k: v.tolist() for k, v in gallery.store.read_pairs(BIGGER).items()}}

    def files(self, name='') -> set[str]:
        return {p.relative_to(self.dir).as_posix() for p in (self.dir / name).rglob('*') if p.is_file()}

    def stored(self) -> dict[str, set[str]]:
        """Pessoa -> as amostras dela no banco das amostras."""
        found: dict = {}
        for s in SampleFile(self.dir / 'samples.db').read(512):
            found.setdefault(s.person_id, set()).add(s.code)
        return found

    def spoil(self, code: str, what='v = zeroblob(2048)', name='samples.db') -> None:
        with closing(sqlite3.connect(self.dir / name)) as db:
            db.execute(f'UPDATE samples SET {what} WHERE code = ?', (code,))
            db.commit()

    def check_in_step(self, gallery, where='') -> None:
        """Os dois bancos e as pastas das fotos dizem o mesmo, e nada aponta para quem não existe."""
        db = gallery.store.database
        listed: dict = {i: set() for i, in db.rows('SELECT id FROM people')}
        for person, code in db.rows('SELECT person_id, code FROM samples'):
            listed[person].add(code)
        self.assertEqual(self.stored(), {k: v for k, v in listed.items() if v}, where)
        self.assertEqual(listed, self.codes(gallery), where)
        self.assertLessEqual({p.name for p in self.folder.iterdir()}, listed.keys(), where)
        for database in (db, gallery.store.samples):
            self.assertEqual(database.rows('PRAGMA foreign_key_check'), [], where)

    def stop_everywhere(self, work, allowed, at_least: int) -> None:
        """Derruba o App em cada troca de arquivo, pasta apagada e gravação no banco de `work`, uma por vez, e abre de novo."""
        start, n = self.dir.with_name('antes'), 0
        shutil.copytree(self.dir, start)
        real = {'replace': os.replace, 'rmtree': shutil.rmtree, 'change': Database.change, 'unlink': Path.unlink}
        while True:
            left = [n]

            def step(name):
                def run(*args, **kwargs):
                    if left[0] == 0:
                        raise KeyboardInterrupt
                    left[0] -= 1
                    return real[name](*args, **kwargs)
                return run
            real['rmtree'](self.dir)
            shutil.copytree(start, self.dir)
            try:
                with mock.patch.object(os, 'replace', step('replace')), mock.patch.object(shutil, 'rmtree', step('rmtree')), \
                        mock.patch.object(Database, 'change', step('change')), mock.patch.object(Path, 'unlink', step('unlink')):
                    work()
                finished = True
            except KeyboardInterrupt:
                finished = False
            again = self.open()
            self.assertIn(self.state(again), allowed, n)
            self.check_in_step(again, n)
            self.assertEqual([p.name for p in self.dir.iterdir() if p.name.endswith(('.tmp', '.novo', '.parte'))], [], n)
            if finished:
                break
            n += 1
        self.assertGreaterEqual(n, at_least)


class ConversionTest(PeopleTest):
    def setUp(self):
        super().setUp()
        gallery = self.fill()
        self.expected = self.state(gallery)
        self.to_old(gallery)

    def test_everything_goes_to_the_database_and_the_folders(self):
        gallery = self.open()
        self.assertEqual(self.state(gallery), self.expected)
        self.check_in_step(gallery)
        self.assertEqual({name.rsplit('/', 1)[1] for name in self.files('people')}, {'photo.jpg'})
        self.assertEqual({p.name for p in self.dir.iterdir()}, {'app.db', 'samples.db', 'people'})  # nada do formato anterior fica para trás
        self.assertEqual(self.state(self.open()), self.expected)
        self.assertEqual(sum('amostras no banco do App' in line for line in self.logged), 1)  # só converte uma vez

    def test_from_the_version_1_8_0(self):
        self.to_old(self.open(), one_file=False)
        gallery = self.open()
        self.assertEqual(self.state(gallery), self.expected)
        self.check_in_step(gallery)
        self.assertFalse([name for name in self.files('people') if 'person.json' in name])
        self.assertEqual({p.name for p in self.dir.iterdir()}, {'app.db', 'samples.db', 'people'})

    def test_from_the_version_1_11(self):
        self.to_files(self.open())
        gallery = self.open()
        self.assertEqual(self.state(gallery), self.expected)
        self.check_in_step(gallery)
        self.assertEqual({name.rsplit('/', 1)[1] for name in self.files('people')}, {'photo.jpg'})
        self.assertEqual({p.name for p in self.dir.iterdir()}, {'app.db', 'samples.db', 'people'})
        self.assertEqual(gallery.store.database.rows('PRAGMA user_version'), [(database_module.VERSION,)])  # a 1.11.0 não abre mais este
        self.assertEqual(self.state(self.open()), self.expected)

    def test_stopping_at_any_point_from_the_version_1_11(self):
        self.to_files(self.open())
        self.stop_everywhere(self.open, [self.expected], 6)

    def test_a_full_disk_from_the_version_1_11_keeps_working_and_tries_again(self):
        self.to_files(self.open())
        with mock.patch.object(SampleFile, 'put', side_effect=OSError(28, 'cheio')):
            gallery = self.open()
            self.assertEqual({i.name for i in gallery.identities}, {'Ana', 'Bia', 'Cleo'})
            gallery.rename(gallery.by_name('Ana'), 'Ana Clara')
            held = gallery.suspend([(self.ids[1], False, gallery.get(self.ids[1]).prototypes[1], WHY)])
        self.assertEqual((gallery.unsaved, gallery.store.ready, held), (True, False, []))
        self.assertEqual(len(list(self.folder.rglob('sample.json'))), sum(map(len, self.codes(gallery).values())))
        gallery.save(force=True)
        self.assertEqual((gallery.unsaved, gallery.store.ready), (False, True))
        again = self.open()
        self.assertEqual(self.codes(again), self.codes(gallery))
        self.assertIsNotNone(again.by_name('Ana Clara'))
        self.assertEqual([h[0] for h in self.state(again)['held']], [h[0] for h in self.expected['held']])
        self.assertEqual(self.state(again)['pairs'], self.expected['pairs'])
        self.check_in_step(again)

    def test_a_broken_file_of_the_version_1_11_is_left_out(self):
        self.to_files(self.open())
        broken = sorted((self.folder / self.ids[0]).rglob('sample.json'))[0]
        broken.write_text('{', encoding='utf-8')
        gallery = self.open()
        self.assertNotIn(broken.parent.name, self.codes(gallery)[self.ids[0]])
        self.assertTrue(any(broken.parent.name in line for line in self.logged))
        self.check_in_step(gallery)

    def test_the_version_1_11_without_the_database_of_the_app(self):
        codes = self.codes(self.open())
        self.to_files(self.open())
        (self.dir / 'app.db').write_bytes(b'x' * 9000)
        again = self.open()
        self.assertEqual((self.codes(again), {i.name for i in again.identities}), (codes, {None}))
        self.check_in_step(again)

    def test_another_model_or_a_newer_file_of_the_version_1_11_changes_nothing(self):
        self.to_files(self.open())
        before = {name: (self.dir / name).read_bytes() for name in self.files() - {'app.db'}}
        with self.assertRaises(OtherModelError):
            self.open(EmbeddingModel('m-2', 128))
        path = next(self.folder.rglob('sample.json'))
        path.write_text(json.dumps({**json.loads(path.read_text(encoding='utf-8')), 'version': 6}), encoding='utf-8')
        before[path.relative_to(self.dir).as_posix()] = path.read_bytes()
        with self.assertRaises(NewerGalleryError):
            self.open()
        self.assertEqual({name: (self.dir / name).read_bytes() for name in self.files() - {'app.db'}}, before)

    def test_stopping_at_any_point_loses_nothing(self):
        self.stop_everywhere(self.open, [self.expected], 9)

    def test_stopping_at_any_point_from_the_version_1_8_0(self):
        self.to_old(self.open(), one_file=False)
        self.stop_everywhere(self.open, [self.expected], 8)

    def test_a_full_disk_keeps_using_the_old_files_and_tries_again(self):
        before = self.files()
        with mock.patch.object(SampleFile, 'put', side_effect=OSError(28, 'cheio')):
            gallery = self.open()
        self.assertEqual({n for n in self.files() if not n.startswith(('app.db', 'people.tmp', 'samples.db.novo'))}, before)
        self.assertEqual((gallery.unsaved, [gallery.photo(i) for i in gallery.identities]), (True, [b'Ana', b'Bia', b'Cleo']))
        self.assertEqual(self.state(self.open()), self.expected)

    def test_with_space_again_it_converts_without_restarting(self):
        with mock.patch.object(SampleFile, 'put', side_effect=OSError(28, 'cheio')):
            gallery = self.open()
        gallery.rename(gallery.by_name('Ana'), 'Ana Clara')
        self.assertTrue(gallery.store.ready)
        again = self.open()
        self.assertEqual(self.state(again)['pairs'], self.expected['pairs'])
        self.assertIsNotNone(again.by_name('Ana Clara'))
        self.check_in_step(again)

    def test_what_does_not_match_is_not_used(self):
        real = SampleFile.put
        for wrong in (lambda me, db, i, c, light, s, pair=None: real(me, db, i, c, 'baixa', s, pair), lambda me, db, i, c, light, s, pair=None: real(me, db, i, c, light, s),
                      lambda me, db, i, c, light, s, pair=None: real(me, db, i, c, light, s * 1.0001, pair)):
            with mock.patch.object(SampleFile, 'put', wrong):
                self.assertTrue(self.open().unsaved)
        self.assertFalse(self.folder.exists() or (self.dir / 'samples.db').exists())
        self.assertEqual(self.state(self.open()), self.expected)

    def test_what_older_versions_kept_leaves_at_once(self):
        store = self.open().store
        for name in ('people.anterior', 'photos.anterior'):
            (self.dir / name / self.ids[0]).mkdir(parents=True)
            (self.dir / name / self.ids[0] / 'person.json').write_text('{}')
        for name in ('gallery.json.anterior', 'settings.json.anterior', 'gallery.json.formato3', 'galeria.json.migrada', 'history.db.antes'):
            (self.dir / name).write_text('{}')
        (self.dir / 'history.db').write_bytes(b'x')
        store.remove_leftovers()
        self.assertEqual({p.name for p in self.dir.iterdir()}, {'app.db', 'samples.db', 'people', 'history.db'})
        self.assertEqual(self.state(self.open()), self.expected)

    def test_nothing_leaves_before_the_database_is_in_use(self):
        with mock.patch.object(SampleFile, 'put', side_effect=OSError(28, 'cheio')):
            store = self.open().store
        (self.dir / 'gallery.json.anterior').write_text('{}')
        store.remove_leftovers()
        self.assertTrue((self.dir / 'gallery.json.anterior').exists())

    def test_broken_files_stay_for_their_time(self):
        store = self.open().store
        kept = [self.dir / name for name in ('app.db.broken-20270101-000000', 'samples.db.corrompido-20270101-000000', 'gallery.json.corrompida-20270101-000000',
                                             'suspended.json.ilegivel')]
        for path in kept:
            path.write_text('{}')
        store.remove_leftovers()
        self.assertTrue(all(p.exists() for p in kept))
        for path in kept:
            past = path.stat().st_mtime - BROKEN_KEEP - 60
            os.utime(path, (past, past))
        store.remove_leftovers()
        self.assertFalse(any(p.exists() for p in kept))

    def test_a_broken_file_of_one_person_does_not_leave_with_the_folder(self):
        self.to_old(self.open(), one_file=False)
        (self.folder / self.ids[0] / 'person.json').write_text('{', encoding='utf-8')
        self.assertEqual(self.state(self.open()), self.expected)  # veio da cópia ao lado
        self.assertEqual([p.read_text(encoding='utf-8') for p in self.dir.glob(f'{self.ids[0]}.person.json.broken-*')], ['{'])


class SavingTest(PeopleTest):
    def setUp(self):
        super().setUp()
        self.gallery = self.fill()
        self.ana, self.bia, self.cleo = self.gallery.identities

    def rows(self) -> dict[int, tuple]:
        return {row[0]: row for row in self.gallery.store.samples.rows(f'SELECT {sample_file.ROW} FROM samples')}

    def test_it_opens_again_as_it_was(self):
        self.assertEqual(self.state(self.open()), self.state(self.gallery))
        self.check_in_step(self.gallery)

    def test_a_sample_is_written_once_and_never_again(self):
        before, content = self.rows(), (self.dir / 'samples.db').read_bytes()
        self.gallery.rename(self.ana, 'Ana Clara')
        self.gallery.suspend([(self.bia.id, False, self.bia.prototypes[1], WHY)])
        self.gallery.restore_suspended(list(self.gallery.quarantine.samples))
        self.assertEqual((self.dir / 'samples.db').read_bytes(), content)
        new = sample_of(random_person())
        self.ana.prototypes.append(new)
        self.gallery.mark_dirty()
        self.gallery.save(force=True)
        after = self.rows()
        (added,) = after.keys() - before.keys()
        self.assertEqual((after[added][1:3], after[added][-1]), ((self.ana.id, fingerprint(new)), to_blob(new)))
        self.assertEqual({k: after[k] for k in before}, before)

    def test_nothing_changed_writes_nothing(self):
        before = [(self.dir / name).read_bytes() for name in ('app.db', 'samples.db')]
        self.gallery.mark_dirty()
        self.gallery.save(force=True)
        self.assertEqual([(self.dir / name).read_bytes() for name in ('app.db', 'samples.db')], before)

    def test_a_removed_sample_leaves_the_disk_at_once_with_its_pair(self):
        sample = self.ana.prototypes.pop()
        pairs = len(list(self.gallery.store.samples.pairs()))
        self.assertIn(to_blob(sample), (self.dir / 'samples.db').read_bytes())
        self.gallery.mark_dirty()
        self.gallery.save(force=True)
        self.assertNotIn(to_blob(sample), (self.dir / 'samples.db').read_bytes())
        self.assertEqual(len(list(self.gallery.store.samples.pairs())), pairs - 1)
        self.check_in_step(self.gallery)

    def test_where_the_sample_came_from_is_kept(self):
        info = sample_file.SampleInfo('Sala', 1798830000.25, 'aprendizado', 3, 120.5, -12.25, 4.0, 98.0, 0.71, 2)
        self.ana.prototypes.append(sample_file.with_info(sample_of(random_person()), info))
        self.gallery.mark_dirty()
        self.gallery.save(force=True)
        self.assertIn(info.to_dict(), [i.to_dict() for s in self.open().get(self.ana.id).prototypes if (i := info_of(s)) is not None])

    def test_a_delete_that_fails_is_finished_at_the_next_start(self):
        code = fingerprint(self.ana.prototypes.pop())
        with mock.patch.object(SampleFile, 'remove', side_effect=OSError(28, 'cheio')):
            self.gallery.mark_dirty()
            self.gallery.save(force=True)
        self.assertFalse(self.gallery.unsaved)
        self.assertIn(code, self.stored()[self.ana.id])
        again = self.open()
        self.assertNotIn(code, self.stored()[self.ana.id])
        self.check_in_step(again)

    def test_stopping_at_any_point_while_replacing_a_sample(self):
        old = self.state(self.gallery)
        added = sample_of(random_person())
        ident = self.ana.id

        def work():
            gallery = self.open()
            ana = gallery.get(ident)
            ana.prototypes = [*ana.prototypes[:-1], added]
            gallery.mark_dirty()
            gallery.save(force=True)
        keep = self.dir.with_name('guardada')
        shutil.copytree(self.dir, keep)
        work()
        new = self.state(self.open())
        shutil.rmtree(self.dir)
        shutil.copytree(keep, self.dir)
        self.assertNotEqual(old, new)
        self.stop_everywhere(work, [old, new], 2)

    def test_stopping_at_any_point_while_suspending_and_restoring(self):
        before, ident = self.state(self.gallery), self.cleo.id

        def work():
            gallery = self.open()
            cleo = gallery.get(ident)
            held = gallery.suspend([(ident, False, cleo.prototypes[0], WHY)])
            states.append(self.state(gallery))
            gallery.restore_suspended(held)
        states: list = []
        keep = self.dir.with_name('guardada')
        shutil.copytree(self.dir, keep)
        with mock.patch.object(gallery_module.time, 'time', return_value=9.0):
            work()
            states.append(self.state(self.open()))
            shutil.rmtree(self.dir)
            shutil.copytree(keep, self.dir)
            self.stop_everywhere(work, [before, *states], 2)

    def test_the_original_keeps_its_place_through_a_suspension(self):
        original = fingerprint(self.cleo.prototypes[0])
        held = self.gallery.suspend([(self.cleo.id, False, self.cleo.prototypes[0], WHY)])
        self.assertTrue(held[0].original)
        again = self.open()
        self.assertEqual(len(again.restore_suspended(again.quarantine.of(self.cleo.id))), 1)
        self.assertEqual([fingerprint(g.get(self.cleo.id).prototypes[0]) for g in (again, self.open())], [original] * 2)

    def test_there_is_only_one_original_sample(self):
        """Com a original suspensa, a que ficou em primeiro não passa a ser a original, nem se for suspensa também."""
        first, second = self.ana.prototypes[:2]
        for sample in (first, second):
            self.assertEqual(len(self.gallery.suspend([(self.ana.id, False, sample, WHY)])), 1)
        held = {s.code: s.original for s in self.gallery.quarantine.of(self.ana.id)}
        self.assertEqual((held[fingerprint(first)], held[fingerprint(second)]), (True, False))
        for sample in (first, second):
            self.gallery.restore_suspended([s for s in self.gallery.quarantine.of(self.ana.id) if s.code == fingerprint(sample)])
        for gallery in (self.gallery, self.open()):
            self.assertEqual(fingerprint(gallery.get(self.ana.id).prototypes[0]), fingerprint(first))

    def test_who_has_every_sample_suspended_still_has_one_in_use(self):
        dani = self.gallery.enroll([sample_of(random_person())], 'Dani')
        self.gallery.suspend([(dani.id, False, dani.prototypes[0], WHY)])
        again = self.open()
        self.assertEqual((len(again.get(dani.id).all_prototypes), len(again.quarantine.of(dani.id))), (1, 1))
        again.restore_suspended(again.quarantine.of(dani.id))
        self.assertEqual((len(self.open().get(dani.id).all_prototypes), self.open().quarantine.of(dani.id)), (1, []))

    def test_a_visitor_joined_to_a_person_brings_the_pairs_and_leaves_no_folder(self):
        visitor = self.gallery.enroll([sample_of(random_person())])
        code = fingerprint(visitor.prototypes[0])
        self.gallery.store.save_pairs({code: [0.5] * 4}, BIGGER)
        self.gallery.save_photo(visitor, b'foto', 500.0)
        self.gallery.name_visitor(visitor, 'Ana', [])
        again = self.open()
        self.assertEqual({p.name for p in self.folder.iterdir()}, set(self.ids))
        self.assertEqual(again.photo(again.by_name('Ana')), b'foto')
        self.assertEqual(again.store.read_pairs(BIGGER)[code].tolist(), [0.5] * 4)

    def test_a_backup_brings_lost_samples_back(self):
        """O samples.db de um backup, ou a pasta da pessoa de um backup da 1.9.0 à 1.11.0."""
        from adapters.homeassistant import storage
        share, codes = self.dir.with_name('share'), self.codes(self.gallery)[self.cleo.id]
        for kind in ('juntar_amostras.db', 'juntar_amostras'):
            with self.subTest(kind):
                shutil.rmtree(share, ignore_errors=True)
                share.mkdir()
                if kind.endswith('.db'):
                    shutil.copyfile(self.dir / 'samples.db', share / kind)
                else:
                    other = self.dir.with_name('outra')
                    shutil.copytree(self.dir, other)
                    self.dir, here = other, self.dir
                    self.folder = self.dir / 'people'
                    self.to_files(self.open_at(other))
                    shutil.copytree(other / 'people' / self.cleo.id, share / kind / self.cleo.id)
                    (share / kind / 'FACE-OUTRA').mkdir()
                    self.dir, self.folder = here, here / 'people'
                self.cleo.prototypes = self.cleo.prototypes[:2]
                self.gallery.mark_dirty()
                self.gallery.save(force=True)
                with mock.patch.object(storage, 'RESTORE', share / 'juntar_amostras.json'), mock.patch.object(storage, 'log', self.logged.append):
                    storage.restore_samples_from_share(self.gallery)
                    storage.restore_samples_from_share(self.gallery)  # uma vez só
                self.assertEqual(self.codes(self.gallery)[self.cleo.id], codes)
                self.assertEqual([p.name for p in share.iterdir()], [kind + '.juntado'])

    def open_at(self, folder: Path) -> Gallery:
        store = PeopleStore(folder / 'gallery.json', model=MODEL)
        return Gallery(store, store.photos)

    def test_the_exchange_files_bring_everything_to_a_new_place(self):
        expected = self.state(self.gallery)
        self.to_old(self.gallery)
        self.assertEqual(self.state(self.open()), expected)

    def test_exporting_with_the_app_running_cleans_nothing(self):
        samples = self.gallery.store.samples
        arriving = sample_of(random_person())  # o App acabou de gravar a amostra e ainda não gravou o banco dele
        with samples.change() as db:
            samples.put(db, self.ana.id, fingerprint(arriving), 'normal', arriving)
        other = PeopleStore(self.path, model=MODEL)
        self.assertEqual(len(json.loads(other.bundle())['items']), 3)
        self.assertIn(fingerprint(arriving), self.stored()[self.ana.id])

    def test_a_full_disk_while_saving_changes_nothing_on_the_disk(self):
        expected = self.state(self.gallery)
        for what in (mock.patch.object(SampleFile, 'put', side_effect=OSError(28, 'cheio')),
                     mock.patch.object(Database, 'change', side_effect=OSError(28, 'cheio'))):
            gallery = self.open()
            with what:
                gallery.by_name('Ana').prototypes.append(sample_of(random_person()))
                gallery.mark_dirty()
                gallery.save(force=True)
                self.assertTrue(gallery.unsaved)
            gallery = self.open()
            with mock.patch.object(Database, 'change', side_effect=OSError(28, 'cheio')):
                self.assertEqual(gallery.suspend([(self.cleo.id, False, gallery.get(self.cleo.id).prototypes[1], WHY)]), [])
            again = self.open()
            self.assertEqual(self.state(again), expected)
            self.check_in_step(again)


class DamageTest(PeopleTest):
    def setUp(self):
        super().setUp()
        self.gallery = self.fill()
        self.ana, self.bia, self.cleo = self.gallery.identities
        self.expected = self.state(self.gallery)
        self.gallery.store.tick(now=True)

    def test_a_broken_sample_comes_back_from_the_copy(self):
        codes = [fingerprint(s) for s in self.cleo.prototypes]
        self.spoil(codes[1])
        self.spoil(codes[2], "v = x'0000803f'")
        self.spoil(codes[3], "code = 'ffffffffff'")
        again = self.open()
        self.assertEqual(self.state(again), self.expected)
        self.assertIn('3 amostras estragadas recuperadas', ''.join(self.logged))
        self.check_in_step(again)

    def test_without_the_copy_only_the_broken_sample_is_out_and_stays_kept(self):
        codes = [fingerprint(s) for s in self.cleo.prototypes]
        (self.dir / 'samples.db.bak').unlink()
        self.spoil(codes[1])
        self.spoil(codes[2], "v = x'0000803f'")
        with closing(sqlite3.connect(self.dir / 'samples.db')) as db:
            db.execute('DELETE FROM samples WHERE code = ?', (codes[4],))
            db.commit()
        for _ in range(2):
            again = self.open()
            self.assertEqual({fingerprint(s) for s in again.get(self.cleo.id).prototypes}, {codes[0], codes[3], *codes[5:]})
            self.assertLessEqual({codes[1], codes[2]}, self.stored()[self.cleo.id])
        self.assertEqual(self.state(again)['people'][self.bia.id], self.expected['people'][self.bia.id])
        self.assertIn('não existe mais', ''.join(self.logged))
        again.rename(again.get(self.cleo.id), 'Cleonice')  # gravar não a apaga
        self.assertIn(codes[1], self.stored()[self.cleo.id])
        again.delete([self.cleo.id])
        self.assertNotIn(self.cleo.id, self.stored())

    def test_a_broken_sample_does_not_reach_the_copy(self):
        code, samples = fingerprint(self.cleo.prototypes[1]), self.gallery.store.samples
        self.spoil(code)
        self.cleo.prototypes.append(sample_of(random_person()))
        self.gallery.mark_dirty()
        self.gallery.save(force=True)
        samples.tick(now=True)
        again = self.open()
        self.assertEqual(len(again.get(self.cleo.id).prototypes), len(self.cleo.prototypes))
        self.assertIn(code, self.codes(again)[self.cleo.id])

    def test_a_person_without_any_readable_sample_is_not_deleted(self):
        (self.dir / 'samples.db.bak').unlink()
        for code in self.codes(self.gallery)[self.cleo.id]:
            self.spoil(code)
        again = self.open()
        self.assertIsNone(again.get(self.cleo.id))
        again.rename(again.get(self.ana.id), 'Ana Clara')
        self.assertEqual(again.store.database.rows('SELECT name FROM people WHERE id = ?', (self.cleo.id,)), [('Cleo',)])
        self.assertTrue((self.folder / self.cleo.id / 'photo.jpg').exists())
        self.assertEqual(len(self.open().identities), 2)

    def newer(self):
        """Uma amostra e uma pessoa mais novas que as cópias."""
        new = sample_of(random_person())
        self.cleo.prototypes.append(new)
        self.gallery.mark_dirty()
        self.gallery.save(force=True)
        return fingerprint(new), self.gallery.enroll([sample_of(random_person())], 'Dani')

    def test_a_broken_database_comes_back_from_the_copy_and_keeps_newer_samples(self):
        new, dani = self.newer()
        (self.dir / 'app.db').write_bytes(b'x' * 9000)
        again = self.open()
        self.assertEqual({i.id: i.name for i in again.identities}, {**dict(zip(self.ids, ('Ana', 'Bia', 'Cleo'))), dani.id: None})
        self.assertIn(new, self.codes(again)[self.cleo.id])
        self.assertEqual(self.state(again)['held'], self.expected['held'])
        self.assertIn('O nome precisa ser informado de novo', ''.join(self.logged))
        self.check_in_step(again)
        self.assertEqual(self.state(self.open()), self.state(again))

    def test_a_broken_page_of_the_samples_costs_only_what_was_in_it(self):
        """O arquivo sai, a cópia entra, e as mais novas que ela são lidas do estragado."""
        new, dani = self.newer()
        now = self.state(self.gallery)
        with closing(sqlite3.connect(self.dir / 'samples.db')) as db:
            db.execute('PRAGMA writable_schema = ON')
            page, = db.execute("SELECT rootpage FROM sqlite_schema WHERE name = 'samples_code'").fetchone()
        content = bytearray((self.dir / 'samples.db').read_bytes())
        start = (page - 1) * SampleFile.page_size
        content[start:start + SampleFile.page_size] = b'\xff' * SampleFile.page_size
        for copy in (True, False):
            with self.subTest(copy=copy):
                if not copy:
                    (self.dir / 'samples.db.bak').unlink()
                (self.dir / 'samples.db').write_bytes(content)
                again = self.open()
                self.assertEqual(self.state(again), now)
                self.assertIn(new, self.codes(again)[self.cleo.id])
                self.assertIsNotNone(again.get(dani.id))
                self.check_in_step(again)
        self.assertEqual(len(list(self.dir.glob('samples.db.broken-*'))), 2)
        self.assertIn('aproveitadas', ''.join(self.logged))

    def test_samples_lost_for_good_come_from_the_copy(self):
        new, dani = self.newer()
        for content in (b'x' * 9000, b'', None):
            path = self.dir / 'samples.db'
            path.unlink() if content is None else path.write_bytes(content)
            again = self.open()
            self.assertEqual(self.state(again)['people'][self.ana.id], self.expected['people'][self.ana.id])
            self.assertNotIn(new, self.codes(again)[self.cleo.id])
            self.assertIsNone(again.get(dani.id))  # só estava no que se perdeu: fica no banco do App, com o nome
            self.assertEqual(again.store.database.rows('SELECT name FROM people WHERE id = ?', (dani.id,)), [('Dani',)])
            again.store.tick(now=True)

    def test_without_the_database_of_the_app_the_samples_still_make_the_people(self):
        codes = self.codes(self.gallery)
        for gone in ('x', None):
            for name in ('app.db', 'app.db.bak'):
                (self.dir / name).unlink(missing_ok=True) if gone is None else (self.dir / name).write_bytes(b'x' * 9000)
            again = self.open()
            self.assertEqual((self.codes(again), {i.name for i in again.identities}), (codes, {None}))
            self.assertEqual(again.photo(again.get(self.ana.id)), b'Ana')
            self.check_in_step(again)

    def test_another_model_or_a_newer_version_changes_nothing(self):
        before = {name: (self.dir / name).read_bytes() for name in self.files()}
        with self.assertRaises(OtherModelError):
            self.open(EmbeddingModel('m-2', 128))
        self.assertEqual({name: (self.dir / name).read_bytes() for name in self.files()}, before)
        with closing(sqlite3.connect(self.dir / 'samples.db')) as db:
            db.execute(f'PRAGMA user_version = {SampleFile.version + 1}')
        before['samples.db'] = (self.dir / 'samples.db').read_bytes()
        with self.assertRaises(database_module.NewerDatabase):
            self.open()
        self.assertEqual({name: (self.dir / name).read_bytes() for name in self.files()}, before)


class CopyTest(PeopleTest):
    """samples.db.bak: só recebe o que chegou e perde o que saiu."""

    def setUp(self):
        super().setUp()
        self.gallery = self.fill()
        self.samples = self.gallery.store.samples
        self.samples.tick()

    def content(self, name: str) -> list:
        with closing(sqlite3.connect(self.dir / name)) as db:
            return [db.execute(f'SELECT * FROM {table} ORDER BY 1').fetchall() for table in ('samples', 'second', 'settings')]

    def test_it_follows_every_change(self):
        self.assertEqual(self.content('samples.db.bak'), self.content('samples.db'))
        bia = self.gallery.get(self.ids[1])
        for change in (lambda: bia.prototypes.append(sample_of(random_person())), lambda: bia.prototypes.pop(2),
                       lambda: bia.night_prototypes.append(bia.prototypes.pop()), lambda: self.gallery.delete([self.ids[0]])):
            change()
            self.gallery.mark_dirty()
            self.gallery.save(force=True)
            self.gallery.store.save_pairs({code: [0.5] * 4 for codes in self.codes(self.gallery).values() for code in codes}, BIGGER)
            with mock.patch.object(Database, 'tick', side_effect=AssertionError('refeita inteira')):
                self.samples.tick(now=True)
            self.assertEqual(self.content('samples.db.bak'), self.content('samples.db'))

    def test_a_broken_or_missing_copy_is_made_again(self):
        for content in (b'x' * 9000, None):
            path = self.dir / 'samples.db.bak'
            path.unlink() if content is None else path.write_bytes(content)
            self.open().store.tick(now=True)
            self.assertEqual(self.content('samples.db.bak'), self.content('samples.db'))

    def test_it_waits_between_copies_and_a_failure_is_tried_again(self):
        before = self.content('samples.db.bak')
        self.gallery.get(self.ids[1]).prototypes.append(sample_of(random_person()))
        self.gallery.mark_dirty()
        self.gallery.save(force=True)
        self.samples.tick()
        self.assertEqual(self.content('samples.db.bak'), before)
        with mock.patch.object(SampleFile, '_update_copy', side_effect=sqlite3.OperationalError('disk I/O error')):
            self.samples.tick(now=True)
        self.assertEqual(self.content('samples.db.bak'), before)
        self.samples.tick(now=True)
        self.assertEqual(self.content('samples.db.bak'), self.content('samples.db'))

    def test_a_process_killed_while_updating_the_copy_leaves_a_good_one(self):
        """Morto no meio, com o principal estragado logo depois: a cópia volta à última gravação completa."""
        good = self.content('samples.db.bak')
        code = ('import os, sqlite3, sys\n'
                "db = sqlite3.connect(sys.argv[1], isolation_level=None)\ndb.execute('PRAGMA cache_size = 1')\ndb.execute('BEGIN')\n"
                "db.execute('UPDATE samples SET v = zeroblob(2048)')\ndb.execute('DELETE FROM second')\nos._exit(9)")
        done = subprocess.run([sys.executable, '-c', code, str(self.dir / 'samples.db.bak')], timeout=60, check=False)
        self.assertEqual((done.returncode, (self.dir / 'samples.db.bak-journal').exists()), (9, True))
        expected = self.state(self.gallery)
        (self.dir / 'samples.db').write_bytes(b'x' * 9000)
        self.assertEqual(self.state(self.open()), expected)
        self.assertEqual(self.content('samples.db.bak'), good)

    def test_a_process_killed_while_saving_leaves_the_samples_as_they_were(self):
        expected = self.state(self.gallery)
        code = ('import os, sqlite3, sys\n'
                "db = sqlite3.connect(sys.argv[1], isolation_level=None)\ndb.execute('PRAGMA cache_size = 1')\ndb.execute('BEGIN')\n"
                "db.execute('UPDATE samples SET v = zeroblob(2048)')\nos._exit(9)")
        subprocess.run([sys.executable, '-c', code, str(self.dir / 'samples.db')], timeout=60, check=False)
        self.assertTrue((self.dir / 'samples.db-journal').exists())
        self.assertEqual(self.state(self.open()), expected)

    def test_many_codes_at_once_are_the_same_as_one_by_one(self):
        block = people_store.np.stack([sample_of(random_person()) for _ in range(20)])
        self.assertEqual(sample_file.fingerprints(block), [fingerprint(v) for v in block])


class DeletionTest(PeopleTest):
    def test_who_is_deleted_leaves_everything(self):
        gallery = self.fill()
        gallery.rename(gallery.get(self.ids[0]), 'Nome Muito Raro')
        self.to_old(gallery)
        gallery = self.open()
        gallery.store.tick(now=True)
        ana = gallery.get(self.ids[0])
        numbers = json.dumps(ana.to_dict()['prototypes'][0]['v'][:3])[1:-1]
        blob = to_blob(ana.prototypes[0])
        self.assertTrue(all(blob in (self.dir / name).read_bytes() for name in ('samples.db', 'samples.db.bak')))
        (self.dir / 'samples.db.broken-20270101-000000').write_bytes(blob)
        gallery.delete([ana.id])
        for name in self.files():
            content = name.encode() + (self.dir / name).read_bytes()
            for trace in (ana.id, 'Muito Raro', numbers):
                self.assertNotIn(trace.encode(), content, name)
            self.assertNotIn(blob, content, name)
        again = self.open()
        self.assertEqual(([i.name for i in again.identities], again.quarantine.different, len(again.quarantine.samples)), (['Bia', 'Cleo'], [], 1))
        self.check_in_step(again)

    def test_stopping_at_any_point_while_deleting(self):
        gallery = self.fill()
        before = self.state(gallery)

        def work():
            self.open().delete([self.ids[0]])
        keep = self.dir.with_name('guardada')
        shutil.copytree(self.dir, keep)
        work()
        after = self.state(self.open())
        shutil.rmtree(self.dir)
        shutil.copytree(keep, self.dir)
        self.stop_everywhere(work, [before, after], 2)


class VisitorTest(PeopleTest):
    """Um visitante que o usuário diz ser uma pessoa já cadastrada: o que acontece com os arquivos e a pasta dele."""

    def setUp(self):
        super().setUp()
        self.gallery = self.fill()
        face = random_person()
        self.visitor = self.gallery.enroll([with_similarity(face, 0.7) for _ in range(4)])
        self.gallery.add_samples(self.visitor, [with_similarity(face, 0.7)], night=True)
        self.gallery.save_photo(self.visitor, b'foto melhor', 500.0)
        self.arrived = {fingerprint(s) for s in self.visitor.all_prototypes}
        self.gallery.store.save_pairs({code: [0.5] * 4 for code in self.arrived}, BIGGER)
        self.gallery.save(force=True)
        self.cleo = self.gallery.by_name('Cleo')
        self.before = self.codes(self.gallery)[self.cleo.id]

    def join(self, gallery, new=()):
        return gallery.name_visitor(gallery.get(self.visitor.id), 'Cleo', list(new))

    def test_the_samples_go_to_the_person_and_the_folder_ends(self):
        def content(person: str) -> dict:
            return {code: (light, v, model, second) for code, light, v, model, second in self.gallery.store.samples.rows(
                'SELECT code, light, s.v, model, x.v FROM samples s LEFT JOIN second x ON x.sample_id = s.id WHERE person_id = ?', (person,))}
        arriving, others = content(self.visitor.id), {i: content(i) for i in self.ids[:2]}
        self.assertEqual(arriving.keys(), self.arrived)
        self.join(self.gallery)
        self.assertEqual({p.name for p in self.folder.iterdir()}, set(self.ids))
        mine = content(self.cleo.id)
        self.assertEqual(mine.keys(), self.before | self.arrived)
        self.assertEqual({code: mine[code] for code in arriving}, arriving)
        self.assertEqual((self.folder / self.cleo.id / 'photo.jpg').read_bytes(), b'foto melhor')
        self.assertEqual({i: content(i) for i in self.ids[:2]}, others)
        for name in ('app.db', 'app.db.bak', 'samples.db', 'samples.db.bak'):
            self.assertNotIn(self.visitor.id.encode(), (self.dir / name).read_bytes(), name)
        self.check_in_step(self.gallery)
        self.assertEqual(self.state(self.open()), self.state(self.gallery))

    def test_a_worse_photo_does_not_replace_the_one_of_the_person(self):
        self.visitor.photo_score = 50.0
        self.join(self.gallery)
        self.assertEqual(self.gallery.photo(self.cleo), b'Cleo')

    def test_what_gives_way_in_a_full_person_leaves_the_disk(self):
        with mock.patch.object(gallery_module.fit_prototypes, '__defaults__', (5, *gallery_module.fit_prototypes.__defaults__[1:])):
            self.join(self.gallery, [sample_of(random_person())])
        left = self.before - self.codes(self.gallery)[self.cleo.id]
        self.assertTrue(left)
        self.assertFalse(left & self.stored()[self.cleo.id])
        self.check_in_step(self.gallery)

    def test_those_of_someone_else_stay_suspended_in_the_folder_of_the_person(self):
        foreign = self.visitor.prototypes[1]
        with mock.patch.object(Gallery, '_foreign', lambda _, identity, embs: [(e, WHY) for e in embs if e is foreign]):
            self.join(self.gallery)
        code = fingerprint(foreign)
        again = self.open()
        self.assertEqual([s.code for s in again.quarantine.of(self.cleo.id)], [code])
        self.assertNotIn(code, {fingerprint(s) for s in again.get(self.cleo.id).all_prototypes})
        self.assertIn(code, again.store.read_pairs(BIGGER))
        self.check_in_step(again)

    def test_what_was_suspended_or_decided_on_the_visitor_goes_along(self):
        one, two = self.visitor.prototypes[:2]
        self.gallery.suspend([(self.visitor.id, False, s, WHY) for s in (one, two)])
        self.gallery.restore_suspended([s for s in self.gallery.quarantine.of(self.visitor.id) if s.code == fingerprint(two)])
        self.gallery.quarantine.different.append(sorted((self.visitor.id, self.ids[0])))
        self.gallery.quarantine.save()
        self.join(self.gallery)
        again = self.open()
        self.assertEqual([s.code for s in again.quarantine.of(self.cleo.id)], [fingerprint(one)])
        self.assertIn(fingerprint(two), again.quarantine.released[self.cleo.id])
        self.assertEqual(again.quarantine.different, [sorted(self.ids[:2])])
        self.check_in_step(again)

    def test_stopping_at_any_point_loses_no_sample_and_no_photo(self):
        before = self.state(self.gallery)
        keep = self.dir.with_name('guardada')
        shutil.copytree(self.dir, keep)
        self.join(self.open())
        after = self.state(self.open())
        shutil.rmtree(self.dir)
        shutil.copytree(keep, self.dir)
        # a foto melhor chega à pessoa antes da gravação
        early = {**before, 'people': {**before['people'], self.cleo.id: {**before['people'][self.cleo.id], 'photo': b'foto melhor'}}}
        self.stop_everywhere(lambda: self.join(self.open()), [before, early, after], 4)

    def test_a_full_disk_keeps_the_visitor_until_it_can_be_saved(self):
        gallery = self.open()
        with mock.patch.object(Database, 'change', side_effect=OSError(28, 'cheio')):
            self.join(gallery)
        self.assertTrue(gallery.unsaved)
        self.assertEqual(self.stored()[self.visitor.id], self.arrived)
        gallery.save(force=True)
        self.assertFalse((self.folder / self.visitor.id).exists())
        self.assertEqual(self.codes(self.open())[self.cleo.id], self.before | self.arrived)

    def test_a_new_name_changes_no_sample(self):
        before = (self.dir / 'samples.db').read_bytes()
        self.gallery.name_visitor(self.visitor, 'Dani', [])
        self.assertEqual((self.dir / 'samples.db').read_bytes(), before)
        self.assertEqual(self.open().by_name('Dani').id, self.visitor.id)


class SecondModelTest(PeopleTest):
    def test_a_pair_is_written_once_beside_its_sample(self):
        gallery = self.fill()
        second = SecondOpinion(gallery, 0.5, 0.06, BIGGER, mock.Mock())
        self.assertEqual(second.pairs.keys(), set().union(*self.codes(gallery).values()))
        ana = gallery.get(self.ids[0])
        ana.prototypes.append(new := sample_of(random_person()))
        second.pairs[fingerprint(new)], second._dirty = people_store.np.ones(4, 'f4'), True
        second.save(force=True)
        self.assertTrue(second._dirty)  # a amostra ainda não está no banco: o par espera
        gallery.mark_dirty()
        gallery.save(force=True)
        second.save(force=True)
        self.assertFalse(second._dirty)
        self.assertEqual(self.open().store.read_pairs(BIGGER)[fingerprint(new)].tolist(), [1.0] * 4)

    def test_pairs_of_another_model_or_broken_give_way_to_new_ones(self):
        gallery = self.fill()
        codes = sorted(self.codes(gallery)[self.ids[0]])[:3]
        with gallery.store.samples.change() as db:
            for code, change in zip(codes, ("v = x'0000c07f0000c07f0000c07f0000c07f'", "model = 'outro'", "v = x'0000c07f'")):
                db.execute(f'UPDATE second SET {change} WHERE sample_id = (SELECT id FROM samples WHERE code = ?)', (code,))
        gallery = self.open()
        self.assertFalse(set(codes) & gallery.store.read_pairs(BIGGER).keys())
        self.assertTrue(gallery.store.save_pairs(dict.fromkeys(codes, [0.5] * 4), BIGGER))
        self.assertLessEqual(set(codes), self.open().store.read_pairs(BIGGER).keys())


class ActivityTest(PeopleTest):
    """O que muda a cada reconhecimento fica no histórico; sem ele, no banco do App. Nunca regrava o cadastro."""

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

    def test_without_the_history_it_goes_to_the_database_of_the_app(self):
        self.seen(self.gallery, 50.0)
        self.assertFalse(self.gallery.unsaved)
        self.gallery.store.save_activity(self.gallery.activity())
        self.assertEqual((self.open().identities[0].last_seen, self.open().activity()), (50.0, self.gallery.activity()))

    def test_with_it_the_newest_one_is_used(self):
        history = self.open_history()
        self.seen(self.gallery, 50.0)
        history.sync_people({self.ana.id: 'Ana'})
        self.assertTrue(history.save_activity(self.gallery.activity()))
        again = self.open()
        self.assertEqual(again.identities[0].recognitions, 1)
        again.take_activity(history.activity())
        self.assertEqual(again.activity(), self.gallery.activity())
        self.seen(again, 90.0)
        again.take_activity(history.activity())  # o guardado é mais velho: vale o que já se sabe
        self.assertEqual((again.identities[0].last_seen, again.identities[0].recognitions), (90.0, 3))
        history.close()
        self.assertIsNone(history.activity())
        self.assertFalse(history.save_activity(again.activity()))

    def test_the_learned_light_comes_from_the_old_file_once(self):
        old = self.dir / 'light_reference.json'
        old.write_text('{"sala": {"1": 2}}', encoding='utf-8')
        history = self.open_history()
        self.assertEqual((history.light_days(), old.exists()), ({'sala': {'1': 2}}, False))
        history.save_light_days({'sala': {'1': 3}})
        self.assertEqual(history.light_days(), {'sala': {'1': 3}})
        old.write_text('{', encoding='utf-8')
        self.assertEqual((history.light_days(), old.exists()), ({}, False))

    def test_a_database_of_the_version_1_7_gets_the_new_columns(self):
        history = self.open_history()
        history.sync_people({self.ana.id: 'Ana'})
        history.close()
        with closing(sqlite3.connect(self.dir / 'history.db')) as db:
            for column in records.PEOPLE_ACTIVITY:
                db.execute(f'ALTER TABLE people DROP COLUMN {column.split()[0]}')
            db.execute('PRAGMA user_version = 2')
            db.commit()
        history = self.open_history()
        self.assertEqual(history.activity(), {})
        history.save_activity(self.gallery.activity())
        self.assertEqual(history.activity(), self.gallery.activity())


if __name__ == '__main__':
    unittest.main()
