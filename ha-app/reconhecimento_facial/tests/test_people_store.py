"""O cadastro no banco e uma pasta por amostra: conversão, queda no meio, arquivo e banco estragados, exclusão e atividade."""

import json
import os
import shutil
import sqlite3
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
from facerec.gallery.store import OLD_COPY_KEEP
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
        for module in (gallery_module, people_store, store_module, suspended_module, history_module, database_module):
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

    def on_folders(self) -> dict[str, set[str]]:
        return {p.name: {s.name for s in (p / 'samples').iterdir()} for p in self.folder.iterdir()}

    def check_in_step(self, gallery, where='') -> None:
        """O banco e as pastas dizem o mesmo, e nada aponta para quem não existe."""
        db = gallery.store.database
        listed: dict = {i: set() for i, in db.rows('SELECT id FROM people')}
        for person, code in db.rows('SELECT person_id, code FROM samples'):
            listed[person].add(code)
        self.assertEqual(self.on_folders(), listed, where)
        self.assertEqual(listed, self.codes(gallery), where)
        self.assertEqual(db.rows('PRAGMA foreign_key_check'), [], where)

    def stop_everywhere(self, work, allowed, at_least: int) -> None:
        """Derruba o App em cada troca de arquivo, pasta apagada e gravação no banco de `work`, uma por vez, e abre de novo."""
        start, n = self.dir.with_name('antes'), 0
        shutil.copytree(self.dir, start)
        real = {'replace': os.replace, 'rmtree': shutil.rmtree, 'change': Database.change}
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
                        mock.patch.object(Database, 'change', step('change')):
                    work()
                finished = True
            except KeyboardInterrupt:
                finished = False
            again = self.open()
            self.assertIn(self.state(again), allowed, n)
            self.check_in_step(again, n)
            self.assertFalse((self.dir / 'people.tmp').exists(), n)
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
        original = self.path.read_bytes()
        gallery = self.open()
        self.assertEqual(self.state(gallery), self.expected)
        self.check_in_step(gallery)
        self.assertEqual({name.rsplit('/', 1)[1] for name in self.files('people')}, {'photo.jpg', 'sample.json', 'second.json'})
        self.assertEqual({p.name for p in self.dir.iterdir()},
                         {'app.db', 'people', 'gallery.json.anterior', 'photos.anterior', 'suspended.json.anterior'})
        self.assertEqual((self.dir / 'gallery.json.anterior').read_bytes(), original)
        self.assertEqual(self.state(self.open()), self.expected)
        self.assertEqual(sum('no banco do App' in line for line in self.logged), 1)  # só converte uma vez

    def test_from_the_version_1_8_0(self):
        self.to_old(self.open(), one_file=False)
        gallery = self.open()
        self.assertEqual(self.state(gallery), self.expected)
        self.check_in_step(gallery)
        self.assertFalse([name for name in self.files('people') if 'person.json' in name])
        self.assertEqual(len(list((self.dir / 'people.anterior').glob('*/person.json'))), 3)

    def test_stopping_at_any_point_loses_nothing(self):
        self.stop_everywhere(self.open, [self.expected], 30)

    def test_stopping_at_any_point_from_the_version_1_8_0(self):
        self.to_old(self.open(), one_file=False)
        self.stop_everywhere(self.open, [self.expected], 30)

    def test_a_full_disk_keeps_using_the_old_files_and_tries_again(self):
        before = self.files()
        with mock.patch.object(people_store, 'write_json', side_effect=OSError(28, 'cheio')):
            gallery = self.open()
        self.assertEqual(self.files() - {'app.db'}, before)
        self.assertEqual((gallery.unsaved, [gallery.photo(i) for i in gallery.identities]), (True, [b'Ana', b'Bia', b'Cleo']))
        self.assertEqual(self.state(self.open()), self.expected)

    def test_with_space_again_it_converts_without_restarting(self):
        with mock.patch.object(people_store, 'write_json', side_effect=OSError(28, 'cheio')):
            gallery = self.open()
        gallery.rename(gallery.by_name('Ana'), 'Ana Clara')
        self.assertTrue(gallery.store.ready)
        again = self.open()
        self.assertIsNotNone(again.by_name('Ana Clara'))
        self.check_in_step(again)

    def test_what_does_not_match_is_not_used(self):
        real = people_store.write_json
        with mock.patch.object(people_store, 'write_json', lambda path, content: real(path, {**content, 'room': 'Outro'})):
            self.assertTrue(self.open().unsaved)
        self.assertFalse(self.folder.exists())
        self.assertEqual(self.state(self.open()), self.expected)

    def test_the_old_ones_leave_after_their_time(self):
        store = self.open().store
        kept = [self.dir / f'{name}.anterior' for name in ('gallery.json', 'photos', 'suspended.json')]
        kept.append(self.dir / 'galeria.json.migrada')
        kept[-1].write_text('{}')
        store.remove_old_copy()
        self.assertTrue(all(p.exists() for p in kept))
        for path in kept:
            past = path.stat().st_mtime - OLD_COPY_KEEP - 60
            os.utime(path, (past, past))
        store.remove_old_copy()
        self.assertFalse(any(p.exists() for p in kept))


class SavingTest(PeopleTest):
    def setUp(self):
        super().setUp()
        self.gallery = self.fill()
        self.ana, self.bia, self.cleo = self.gallery.identities

    def sample(self, identity, code: str) -> Path:
        return self.folder / identity.id / 'samples' / code

    def stamps(self) -> dict[str, int]:
        return {name: (self.dir / name).stat().st_mtime_ns for name in self.files('people')}

    def test_it_opens_again_as_it_was(self):
        self.assertEqual(self.state(self.open()), self.state(self.gallery))
        self.check_in_step(self.gallery)

    def test_a_sample_file_is_written_once_and_never_again(self):
        before = self.stamps()
        self.gallery.rename(self.ana, 'Ana Clara')
        self.gallery.suspend([(self.bia.id, False, self.bia.prototypes[1], WHY)])
        self.gallery.restore_suspended(list(self.gallery.quarantine.samples))
        self.assertEqual(self.stamps(), before)
        new = sample_of(random_person())
        self.ana.prototypes.append(new)
        self.gallery.mark_dirty()
        self.gallery.save(force=True)
        after = self.stamps()
        self.assertEqual(after.keys() - before.keys(), {f'people/{self.ana.id}/samples/{fingerprint(new)}/sample.json'})
        self.assertEqual({k: after[k] for k in before}, before)

    def test_nothing_changed_writes_nothing(self):
        before = (self.dir / 'app.db').read_bytes()
        self.gallery.mark_dirty()
        self.gallery.save(force=True)
        self.assertEqual((self.dir / 'app.db').read_bytes(), before)

    def test_a_removed_sample_leaves_the_disk_at_once_with_its_pair(self):
        code = fingerprint(self.ana.prototypes.pop())
        self.assertTrue((self.sample(self.ana, code) / 'second.json').exists())
        self.gallery.mark_dirty()
        self.gallery.save(force=True)
        self.assertFalse(self.sample(self.ana, code).exists())
        self.check_in_step(self.gallery)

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
        self.stop_everywhere(work, [old, new], 3)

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

    def test_the_folders_of_a_backup_bring_lost_samples_back(self):
        from adapters.homeassistant import storage
        share = self.dir.with_name('share') / 'juntar_amostras'
        shutil.copytree(self.folder / self.cleo.id, share / self.cleo.id)
        (share / 'FACE-OUTRA').mkdir()
        codes = self.codes(self.gallery)[self.cleo.id]
        self.cleo.prototypes = self.cleo.prototypes[:2]
        with mock.patch.object(storage, 'RESTORE', share.with_suffix('.json')), mock.patch.object(storage, 'log', self.logged.append):
            storage.restore_samples_from_share(self.gallery)
            storage.restore_samples_from_share(self.gallery)  # uma vez só
        self.assertEqual(self.codes(self.gallery)[self.cleo.id], codes)
        self.assertEqual([p.name for p in share.parent.iterdir()], ['juntar_amostras.juntado'])

    def test_the_exchange_files_bring_everything_to_a_new_place(self):
        expected = self.state(self.gallery)
        self.to_old(self.gallery)
        self.assertEqual(self.state(self.open()), expected)

    def test_exporting_with_the_app_running_cleans_nothing(self):
        code = '0' * 10
        arriving = self.sample(self.ana, code)  # o App acabou de escrever a amostra e ainda não gravou o banco
        arriving.mkdir()
        (arriving / 'sample.json').write_text('{}', encoding='utf-8')
        other = PeopleStore(self.path, model=MODEL)
        self.assertEqual(len(json.loads(other.bundle())['items']), 3)
        self.assertTrue((arriving / 'sample.json').exists())

    def test_a_full_disk_while_saving_changes_nothing_on_the_disk(self):
        expected = self.state(self.gallery)
        for what in (mock.patch.object(people_store.os, 'fsync', side_effect=OSError(28, 'cheio')),
                     mock.patch.object(Database, 'change', side_effect=OSError(28, 'cheio'))):
            gallery = self.open()
            with what:
                gallery.by_name('Ana').prototypes.append(sample_of(random_person()))
                gallery.mark_dirty()
                gallery.save(force=True)
                self.assertTrue(gallery.unsaved)
                self.assertEqual(gallery.delete([self.bia.id]), None)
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
        self.gallery.store.database.tick(now=True)

    def test_a_broken_sample_leaves_alone_and_is_kept_aside(self):
        codes = [fingerprint(s) for s in self.cleo.prototypes]
        samples = self.folder / self.cleo.id / 'samples'
        (samples / codes[1] / 'sample.json').write_text('{', encoding='utf-8')
        (samples / codes[2] / 'sample.json').write_text('{"version": 5, "light": "normal", "v": [1.0]}', encoding='utf-8')
        changed = json.loads((samples / codes[3] / 'sample.json').read_text(encoding='utf-8'))
        changed['v'][0] += 0.01  # um número trocado: o código não confere
        (samples / codes[3] / 'sample.json').write_text(json.dumps(changed), encoding='utf-8')
        shutil.rmtree(samples / codes[4])
        again = self.open()
        self.assertEqual({fingerprint(s) for s in again.get(self.cleo.id).prototypes}, {codes[0], *codes[5:]})
        self.assertEqual(sorted(p.name.split('.')[1].split('-')[0] for p in samples.iterdir() if '.' in p.name), ['corrompida', 'invalida', 'invalida'])
        self.assertEqual(self.state(again)['people'][self.bia.id], self.expected['people'][self.bia.id])
        self.assertIn('não existe mais', ''.join(self.logged))

    def test_a_person_without_any_readable_sample_is_not_deleted(self):
        for path in (self.folder / self.cleo.id).rglob('sample.json'):
            path.write_text('x', encoding='utf-8')
        again = self.open()
        self.assertIsNone(again.get(self.cleo.id))
        again.rename(again.get(self.ana.id), 'Ana Clara')
        self.assertEqual(again.store.database.rows('SELECT name FROM people WHERE id = ?', (self.cleo.id,)), [('Cleo',)])
        self.assertTrue((self.folder / self.cleo.id / 'photo.jpg').exists())
        self.assertEqual(len(self.open().identities), 2)

    def test_a_broken_database_comes_back_from_the_copy_and_keeps_newer_samples(self):
        new = sample_of(random_person())
        self.cleo.prototypes.append(new)
        self.gallery.mark_dirty()
        self.gallery.save(force=True)
        dani = self.gallery.enroll([sample_of(random_person())], 'Dani')  # depois da cópia
        (self.dir / 'app.db').write_bytes(b'x' * 9000)
        again = self.open()
        self.assertEqual({i.id: i.name for i in again.identities}, {**dict(zip(self.ids, ('Ana', 'Bia', 'Cleo'))), dani.id: None})
        self.assertIn(fingerprint(new), self.codes(again)[self.cleo.id])
        self.assertEqual(self.state(again)['held'], self.expected['held'])
        self.assertIn('O nome precisa ser informado de novo', ''.join(self.logged))
        self.check_in_step(again)
        self.assertEqual(self.state(self.open()), self.state(again))

    def test_without_database_nor_copy_the_folders_still_make_the_people(self):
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
        path = next((self.folder / self.ana.id).rglob('sample.json'))
        path.write_text(json.dumps({**json.loads(path.read_text(encoding='utf-8')), 'version': 6}), encoding='utf-8')
        with self.assertRaises(NewerGalleryError):
            self.open()
        before[path.relative_to(self.dir).as_posix()] = path.read_bytes()
        self.assertEqual({name: (self.dir / name).read_bytes() for name in self.files()}, before)


class DeletionTest(PeopleTest):
    def test_who_is_deleted_leaves_everything(self):
        gallery = self.fill()
        gallery.rename(gallery.get(self.ids[0]), 'Nome Muito Raro')
        self.to_old(gallery)
        gallery = self.open()
        gallery.store.database.tick()
        ana = gallery.get(self.ids[0])
        numbers = json.dumps(ana.to_dict()['prototypes'][0]['v'][:3])[1:-1]
        gallery.delete([ana.id])
        for name in self.files():
            content = name.encode() + (self.dir / name).read_bytes()
            for trace in (ana.id, 'Muito Raro', numbers):
                self.assertNotIn(trace.encode(), content, name)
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
        self.stop_everywhere(work, [before, after], 3)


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

    def test_the_files_go_to_the_folder_of_the_person_and_the_other_folder_ends(self):
        samples = self.folder / self.visitor.id / 'samples'
        contents = {f'{code}/{name}': (samples / code / name).read_bytes() for code in self.arrived for name in ('sample.json', 'second.json')}
        others = {i: {p: p.read_bytes() for p in (self.folder / i).rglob('*') if p.is_file()} for i in self.ids[:2]}
        self.join(self.gallery)
        self.assertEqual({p.name for p in self.folder.iterdir()}, set(self.ids))
        mine = self.folder / self.cleo.id
        self.assertEqual(self.on_folders()[self.cleo.id], self.before | self.arrived)
        for name, content in contents.items():
            self.assertEqual(json.loads((mine / 'samples' / name).read_bytes()), json.loads(content))
        self.assertEqual((mine / 'photo.jpg').read_bytes(), b'foto melhor')
        self.assertEqual({i: {p: p.read_bytes() for p in (self.folder / i).rglob('*') if p.is_file()} for i in self.ids[:2]}, others)
        self.assertNotIn(self.visitor.id.encode(), (self.dir / 'app.db').read_bytes() + (self.dir / 'app.db.bak').read_bytes())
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
        self.assertFalse(left & self.on_folders()[self.cleo.id])
        self.check_in_step(self.gallery)

    def test_those_of_someone_else_stay_suspended_in_the_folder_of_the_person(self):
        foreign = self.visitor.prototypes[1]
        with mock.patch.object(Gallery, '_foreign', lambda _, identity, embs: [(e, WHY) for e in embs if e is foreign]):
            self.join(self.gallery)
        code = fingerprint(foreign)
        again = self.open()
        self.assertEqual([s.code for s in again.quarantine.of(self.cleo.id)], [code])
        self.assertNotIn(code, {fingerprint(s) for s in again.get(self.cleo.id).all_prototypes})
        self.assertTrue((self.folder / self.cleo.id / 'samples' / code / 'second.json').exists())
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
        self.stop_everywhere(lambda: self.join(self.open()), [before, early, after], 10)

    def test_a_full_disk_keeps_the_visitor_until_it_can_be_saved(self):
        gallery = self.open()
        with mock.patch.object(Database, 'change', side_effect=OSError(28, 'cheio')):
            self.join(gallery)
        self.assertTrue(gallery.unsaved)
        self.assertEqual(self.on_folders()[self.visitor.id], self.arrived)
        gallery.save(force=True)
        self.assertFalse((self.folder / self.visitor.id).exists())
        self.assertEqual(self.codes(self.open())[self.cleo.id], self.before | self.arrived)

    def test_a_new_name_keeps_the_folder_where_it_is(self):
        before = {p: p.stat().st_mtime_ns for p in (self.folder / self.visitor.id).rglob('*.json')}
        self.gallery.name_visitor(self.visitor, 'Dani', [])
        self.assertEqual({p: p.stat().st_mtime_ns for p in (self.folder / self.visitor.id).rglob('*.json')}, before)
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
        self.assertTrue(second._dirty)  # a amostra ainda não está no disco: o par espera
        gallery.mark_dirty()
        gallery.save(force=True)
        second.save(force=True)
        self.assertFalse(second._dirty)
        self.assertEqual(self.open().store.read_pairs(BIGGER)[fingerprint(new)].tolist(), [1.0] * 4)

    def test_pairs_of_another_model_or_broken_give_way_to_new_ones(self):
        gallery = self.fill()
        paths = sorted((self.folder / self.ids[0]).rglob('second.json'))
        paths[0].write_text('{', encoding='utf-8')
        paths[1].write_text(json.dumps({'model': 'outro', 'v': [0.25] * 4}), encoding='utf-8')
        paths[2].write_text(json.dumps({'model': 'maior', 'v': [0.25]}), encoding='utf-8')
        gallery = self.open()
        codes = {p.parent.name for p in paths[:3]}
        self.assertFalse(codes & gallery.store.read_pairs(BIGGER).keys())
        self.assertTrue(gallery.store.save_pairs(dict.fromkeys(codes, [0.5] * 4), BIGGER))
        self.assertLessEqual(codes, self.open().store.read_pairs(BIGGER).keys())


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
