"""Cadastro grande: gravar só quem mudou, e a matriz com anexo dá o mesmo resultado que comparar com todos."""

from __future__ import annotations

import contextlib
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from facerec.gallery import EmbeddingModel, Gallery, Identity, PeopleStore
from facerec import suspect_watch
from facerec.gallery import people_store, suspects
from facerec.gallery.gallery import CLOSEST
from facerec.gallery.sample import with_info
from facerec.gallery.tracked import latest
from facerec.suspect_watch import SuspectWatch
from tests import in_background
from tests import suspects_reference as reference
from tests.helpers import open_gallery, random_person, sample_of

MODEL = EmbeddingModel('modelo', 32)


def photo(rng) -> np.ndarray:
    v = rng.standard_normal(32).astype(np.float32)
    return with_info(v / np.linalg.norm(v), None)


class LargeGalleryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path, self.rng = Path(folder.name) / 'gallery.json', np.random.default_rng(5)
        self.gallery = self.open()
        self.gallery.identities = [Identity(f'FACE-{n:08X}', [photo(self.rng) for _ in range(1 + n % 4)], name=f'Pessoa {n}', hue=n % 180, created_at=n)
                                   for n in range(120)]
        self.gallery.mark_dirty()

    def open(self) -> Gallery:
        store = PeopleStore(self.path, model=MODEL)
        return Gallery(store, store.photos)

    def saved(self, action) -> list[str]:
        """Os IDs que foram entregues para gravar."""
        store, asked = self.gallery.store, []
        keep = store.save
        with mock.patch.object(store, 'save', side_effect=lambda items, everyone: asked.extend(i['id'] for i in items) or keep(items, everyone)):
            action()
        return asked

    def compare(self):
        """A conta direta, pessoa por pessoa, tem de dar o mesmo."""
        for _ in range(5):
            emb = photo(self.rng)
            people, sims = self.gallery.similarities(emb)
            direct = [max(float(np.asarray(e) @ emb) for e in i.all_prototypes) for i in people]
            np.testing.assert_allclose(sims, direct, atol=1e-5)
            order = sorted(direct, reverse=True)
            match = self.gallery.evaluate(emb)
            self.assertIs(match.identity, people[int(np.argmax(direct))])
            self.assertAlmostEqual(match.margin, order[0] - order[1], places=5)
            self.assertEqual(len(match.scores), CLOSEST)

    def test_everything_that_is_kept_counts_as_a_change(self):
        one = self.gallery.identities[7]
        for name, value in (('name', 'Outro nome'), ('hue', 99), ('created_at', 12.5), ('photo_score', 321.0)):
            with self.subTest(name=name):
                setattr(one, name, value)
                self.assertEqual(self.saved(self.gallery.mark_dirty), [one.id])
                self.assertEqual(getattr(self.open().get(one.id), name), value)
        one.last_seen = 5.0  # vai para o histórico, não para o cadastro
        self.assertEqual(self.saved(self.gallery.mark_dirty), [])

    def test_what_was_not_saved_goes_next_time(self):
        one, other = self.gallery.identities[3], self.gallery.identities[4]
        with mock.patch.object(self.gallery.store, 'save', side_effect=OSError(28, 'cheio')), mock.patch('facerec.gallery.gallery.log'):
            self.gallery.rename(one, 'Novo')
        other.photo_score = 10.0
        self.assertEqual(self.saved(self.gallery.mark_dirty), [one.id, other.id])
        self.gallery.identities.remove(one)
        self.gallery.mark_dirty()
        self.gallery.identities.append(one)  # o mesmo, sem nenhuma mudança nele
        self.assertEqual(self.saved(self.gallery.mark_dirty), [one.id])

    def copied(self) -> bool:
        """A cópia das amostras tem as mesmas linhas do banco."""
        found = []
        for path in (self.gallery.store.samples.path, self.gallery.store.samples.copy):
            with contextlib.closing(sqlite3.connect(path)) as db:
                found.append([db.execute(f'SELECT * FROM {t} ORDER BY 1').fetchall() for t in ('samples', 'second', 'settings')])
        return found[0] == found[1] and bool(found[0][0])

    def test_the_copy_follows_every_change_without_comparing_everything(self):
        store, people, pairs = self.gallery.store, self.gallery.identities, EmbeddingModel('segundo', 8)
        store.tick(True)
        self.assertTrue(self.copied())
        for turn in range(40):
            for _ in range(self.rng.integers(1, 4)):
                one = people[int(self.rng.integers(len(people)))]
                kind = int(self.rng.integers(6))
                if kind == 0:
                    one.prototypes.append(photo(self.rng))
                elif kind == 1 and len(one.prototypes) > 1:
                    del one.prototypes[-1]
                elif kind == 2:
                    self.gallery.delete([one.id])
                elif kind == 3:
                    self.gallery.enroll([photo(self.rng) for _ in range(3)], f'Novo {turn}')
                elif kind == 4:
                    store.save_pairs({suspects.fingerprint(e): np.ones(8, np.float32) for e in one.prototypes}, pairs)
                elif kind == 5:
                    self.gallery.name_visitor(self.gallery.enroll([photo(self.rng) for _ in range(2)]), one.name, [])
            self.gallery.mark_dirty()
            matched, real = [], store.samples._copy_people
            with mock.patch.object(store.samples, '_copy_people', side_effect=lambda db, real=real, matched=matched: matched.append(real(db)) or matched[-1]):
                store.tick(True)
            self.assertNotIn(False, matched)  # as quantidades bateram: não comparou tudo
            self.assertTrue(self.copied(), turn)

    def test_a_copy_that_does_not_match_is_compared_in_full(self):
        store = self.gallery.store
        store.tick(True)
        with contextlib.closing(sqlite3.connect(store.samples.copy)) as db:
            db.execute('DELETE FROM samples WHERE id IN (SELECT id FROM samples LIMIT 5)')
            db.commit()
        self.gallery.identities[9].prototypes.append(photo(self.rng))
        self.gallery.mark_dirty()
        store.tick(True)
        self.assertTrue(self.copied())

    def test_a_failed_copy_is_compared_in_full_next_time(self):
        store = self.gallery.store
        store.tick(True)
        self.gallery.identities[9].prototypes.append(photo(self.rng))
        self.gallery.mark_dirty()
        with mock.patch.object(store.samples, '_copy_people', side_effect=sqlite3.OperationalError('disco cheio')), mock.patch('facerec.gallery.sample_file.log'):
            store.tick(True)
        self.assertFalse(self.copied())
        store.tick(True)
        self.assertTrue(self.copied())

    def test_only_who_changed_is_prepared_and_saved(self):
        ana = self.gallery.identities[7]
        self.assertEqual(self.saved(lambda: self.gallery.rename(ana, 'Ana')), [ana.id])
        ana.prototypes.append(photo(self.rng))
        self.assertEqual(self.saved(self.gallery.mark_dirty), [ana.id])
        self.assertEqual(self.saved(self.gallery.mark_dirty), [])
        gone = self.gallery.identities[9]
        self.assertEqual(self.saved(lambda: self.gallery.delete([gone.id])), [])
        again = self.open()
        self.assertEqual((again.get(ana.id).name, len(again.get(ana.id).prototypes), again.get(gone.id)), ('Ana', 5, None))
        self.assertEqual(len(again.identities), 119)

    def test_opening_does_not_save_anyone_again(self):
        self.gallery = self.open()
        self.assertEqual(self.saved(self.gallery.mark_dirty), [])

    def test_a_refused_save_is_repeated_whole(self):
        ana, before = self.gallery.identities[3], len(self.gallery.identities[3].prototypes)
        new = self.gallery.enroll([photo(self.rng)], 'Nova')
        with mock.patch.object(people_store.PeopleStore, '_save_decisions', side_effect=OSError(28, 'cheio')):
            ana.prototypes.append(photo(self.rng))
            self.gallery.rename(ana, 'Ana')
            self.gallery.rename(new, 'Outra')
        self.assertTrue(self.gallery.unsaved)
        self.gallery.mark_dirty()
        again = self.open()
        self.assertEqual((again.get(ana.id).name, len(again.get(ana.id).prototypes), again.get(new.id).name), ('Ana', before + 1, 'Outra'))

    def test_a_sample_of_a_refused_save_does_not_stay(self):
        ana = self.gallery.identities[3]

        def stored() -> set[str]:
            return {c for c, in self.gallery.store.samples.rows('SELECT code FROM samples WHERE person_id = ?', (ana.id,))}
        before = stored()
        with mock.patch.object(people_store.PeopleStore, '_save_decisions', side_effect=OSError(28, 'cheio')):
            ana.prototypes.append(photo(self.rng))
            self.gallery.mark_dirty()
        self.assertEqual(len(stored()), len(before) + 1)
        ana.prototypes.pop()
        self.gallery.mark_dirty()
        self.assertEqual(stored(), before)

    def test_matrix_follows_every_change(self):
        self.compare()
        people = self.gallery.identities
        people[2].prototypes.append(photo(self.rng))
        self.compare()
        people[5].night_prototypes = [photo(self.rng)]
        people[6].prototypes = people[6].prototypes[:1]
        self.compare()
        del people[10]
        people.insert(0, Identity('FACE-NOVA', [photo(self.rng)], name='Nova'))
        self.compare()
        people[20].prototypes = []
        self.compare()
        for i in people[30:90]:  # mais que o anexo: a matriz é refeita
            i.prototypes = [photo(self.rng) for _ in range(3)]
        self.compare()
        people.reverse()
        self.compare()

    def test_samples_from_the_database_are_compared_without_a_copy(self):
        self.gallery.save(force=True)
        self.gallery = self.open()
        self.compare()
        stored = [e for i in self.gallery.identities for e in i.all_prototypes]
        parts = self.gallery._matrix._base.samples.parts
        self.assertTrue(all(any(np.shares_memory(e, matrix) for matrix, _, _ in parts) for e in stored))
        self.assertEqual(sum(len(matrix) for matrix, _, _ in parts), len(stored))
        # sai uma, chega outra e uma pessoa some: a linha que sobra no bloco não conta
        mine, other, gone = self.gallery.identities[3], self.gallery.identities[7], self.gallery.identities[5]
        out, new = mine.prototypes[0], photo(self.rng)
        mine.prototypes = [*mine.prototypes[1:], new]
        other.night_prototypes = [photo(self.rng)]
        self.gallery.identities.remove(gone)
        self.compare()
        self.assertIs(self.gallery.evaluate(new).identity, mine)
        self.assertLess(self.gallery.evaluate(np.asarray(out)).sim, 0.99)
        self.gallery._matrix = type(self.gallery._matrix)()  # refeita do zero, com as do banco e as novas juntas
        self.compare()

    def test_a_calculation_does_not_keep_the_place_of_the_sample(self):
        """O resultado de uma conta tem outros números: não pode apontar para a linha do banco."""
        self.gallery.save(force=True)
        sample = self.open().identities[0].prototypes[0]
        self.assertIsNotNone(sample.place)
        self.assertIsNotNone(with_info(sample, None).place)  # os mesmos números
        for other in (sample * 2, sample.copy(), sample[:], np.mean([sample, sample], axis=0), with_info(sample / 2, None)):
            self.assertIsNone(getattr(other, 'place', None))

    def test_runner_up_has_another_name_even_if_one_name_fills_the_list(self):
        emb = photo(self.rng)
        for i in self.gallery.identities[:CLOSEST + 5]:
            i.name, i.prototypes = 'Ana', [emb]
        match = self.gallery.evaluate(emb)
        self.assertEqual(match.name, 'Ana')
        self.assertNotIn(match.runner_up, (None, 'Ana'))

    def test_skipping_the_full_comparison_never_changes_the_decision(self):
        centers = [photo(self.rng) for _ in range(12)]

        def near(c, share) -> np.ndarray:
            v = share * np.asarray(c) + (1 - share) * np.asarray(photo(self.rng))
            return with_info((v / np.linalg.norm(v)).astype(np.float32), None)
        self.gallery.identities = [Identity(f'FACE-{n:08X}', [near(c, self.rng.uniform(0.4, 0.8)) for _ in range(6 + n % 3)], name=f'P{n // 2 if n > 9 else n}')
                                   for n, c in enumerate(centers)]
        self.gallery.protect = True
        foreign = 0
        for _ in range(300):
            me = self.gallery.identities[self.rng.integers(12)]
            sample = near(centers[self.rng.integers(12)], self.rng.uniform(0.3, 0.9))
            quick = not self.gallery._screen(me, [sample])[0].refusal
            with mock.patch.object(self.gallery, '_like_other', return_value=True):
                self.assertEqual(quick, not self.gallery._screen(me, [sample])[0].refusal)
            foreign += quick
        self.assertGreater(foreign, 30)

    def test_index_follows_every_change(self):
        g, people = self.gallery, self.gallery.identities
        index = g.index
        self.assertIs(g.index, index)
        Identity('FACE-ENSAIO', [photo(self.rng)], name='Pessoa 1')  # não está na galeria: o índice é o mesmo
        self.assertIs(g.index, index)
        ana = people[1]
        for change in (lambda: ana.prototypes.append(photo(self.rng)), lambda: ana.prototypes.pop(), lambda: setattr(ana, 'name', 'Ana'),
                       lambda: ana.night_prototypes.extend([photo(self.rng)]), lambda: ana.night_prototypes.clear(),
                       lambda: ana.prototypes.__setitem__(0, photo(self.rng)), lambda: people.remove(people[2]), lambda: people.insert(0, people.pop())):
            before, index = latest(), g.index
            change()
            self.assertGreater(latest(), before)
            self.assertIsNot(g.index, index)
            self.assertEqual([id(i) for i in g.index.compared], [id(i) for i in people if i.all_prototypes])
        self.assertIs(g.by_name('Ana'), ana)
        self.assertIsNone(g.by_name('Pessoa 1'))
        self.assertIs(g.get(f' {ana.id.lower()} '), ana)


class SameAsTheWholeCheckTest(unittest.TestCase):
    """Conferir só quem mudou, e quem isso pode afetar, dá o mesmo que conferir todos de novo."""

    SIZE = 24  # com poucos números, rostos de pessoas diferentes se parecem por acaso: muitos casos no limite

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        store = PeopleStore(Path(folder.name) / 'gallery.json', model=EmbeddingModel('modelo', self.SIZE))
        self.gallery = Gallery(store, store.photos)
        self.count = 0
        self.seen = {'suspeitas': 0, 'pares': 0, 'suspensas': 0}

    def face(self, center: np.ndarray, noise: float) -> np.ndarray:
        v = center + noise * self.rng.standard_normal(self.SIZE) / np.sqrt(self.SIZE)
        return with_info((v / np.linalg.norm(v)).astype(np.float32), None)

    def newcomer(self) -> Identity:
        self.count += 1
        base = self.rng.standard_normal(self.SIZE)
        if self.centers and self.rng.random() < 0.4:  # parente de alguém
            base = base * 0.6 + self.centers[self.rng.integers(len(self.centers))] * np.sqrt(self.SIZE)
        center = base / np.linalg.norm(base)
        self.centers.append(center)
        name = None if self.rng.random() < 0.1 else f'Pessoa {self.rng.integers(self.count)}' if self.rng.random() < 0.1 else f'Pessoa {self.count}'
        shots = [self.face(center, self.rng.uniform(0.5, 1.3)) for _ in range(self.rng.integers(1, 14))]
        night = [self.face(center, 1.3) for _ in range(self.rng.integers(0, 4))]
        return Identity(f'FACE-{self.count:08X}', shots, name=name, night_prototypes=night)

    def change(self) -> None:
        people, rng = self.gallery.identities, self.rng
        one, kind = people[rng.integers(len(people))], rng.integers(8)
        if kind <= 2:  # uma amostra, quase sempre de outra pessoa
            drawer = one.prototypes if rng.random() < 0.7 else one.night_prototypes
            drawer.insert(rng.integers(len(drawer) + 1), self.face(self.centers[rng.integers(len(self.centers))], rng.uniform(0.3, 1.2)))
        elif kind == 3 and len(one.prototypes) > 1:
            one.prototypes.pop(rng.integers(len(one.prototypes)))
        elif kind == 4 and len(people) > 4:
            people.remove(one)
        elif kind == 5:
            people.append(self.newcomer())
        elif kind == 6:
            one.name = f'Pessoa {rng.integers(self.count + 1)}'
        else:  # várias de outra pessoa de uma vez
            copied = people[rng.integers(len(people))].prototypes[:4]  # quase iguais: nas idênticas, a ordem do empate é arbitrária
            one.prototypes = [*one.prototypes, *(self.face(np.asarray(e), 0.05) for e in copied)]

    def compare(self, watch: SuspectWatch) -> None:
        watch.check_now()
        last = watch._last
        rows = reference.snapshot(self.gallery)
        found = [s for part in reference.inspect(rows) for s in part]
        by_place = lambda s: (s.identity_id, s.drawer, s.position)  # noqa: E731
        self.assertEqual(sorted(last.found, key=by_place), sorted(found, key=by_place))
        pairs = {p.ids: p.similarity for part in reference.alike_pairs(rows, found) for p in part}
        now = {p.ids: p.similarity for p in last.pairs.values()}
        self.assertEqual(now.keys(), pairs.keys())
        for ids, value in pairs.items():
            self.assertAlmostEqual(now[ids], value, places=5)
        plan = reference.plan_suspensions(rows, found, {}, self.gallery.different_from)
        self.assertEqual(last.plan, plan)
        self.seen['suspeitas'] += len(found)
        self.seen['pares'] += len(pairs)
        self.seen['suspensas'] += sum(not p.refusal for p in plan.values())

    def test_after_every_kind_of_change(self):
        self.gallery.protect = True
        for seed in range(6):
            with self.subTest(seed=seed), mock.patch.object(self.gallery, 'suspend', return_value=[]):  # senão, a galeria mudaria no meio
                self.rng, self.centers = np.random.default_rng(seed), []
                self.gallery.identities = [self.newcomer() for _ in range(14)]
                watch = SuspectWatch(self.gallery)
                self.compare(watch)
                for _ in range(40):
                    for _ in range(self.rng.integers(1, 3)):
                        self.change()
                    self.compare(watch)
        self.assertGreater(min(self.seen['suspeitas'], self.seen['pares'], self.seen['suspensas']), 100, self.seen)  # houve o que comparar

    def test_kept_between_runs_even_if_stopped_halfway(self):
        self.gallery.protect, kept = True, self.gallery.checks_path
        for seed in range(6):
            with (self.subTest(seed=seed), mock.patch.object(self.gallery, 'suspend', return_value=[]),
                  mock.patch.object(suspect_watch, 'SAVE_EVERY', 0.0)):
                self.rng, self.centers = np.random.default_rng(seed), []
                self.gallery.identities = [self.newcomer() for _ in range(14)]
                watch = SuspectWatch(self.gallery)
                for _ in range(40):
                    for _ in range(self.rng.integers(0, 3)):
                        self.change()
                    if self.rng.random() < 0.6:  # o App parou no meio de uma conferência
                        watch._recheck()
                        watch._start()
                        for _ in range(self.rng.integers(1, 12)):
                            watch._work.step()
                        watch._stop()
                        for _ in range(self.rng.integers(0, 3)):
                            self.change()
                    if self.rng.random() < 0.7:
                        watch = SuspectWatch(self.gallery)
                    self.compare(watch)
                    self.assertTrue(kept.exists())
        self.assertGreater(min(self.seen['suspeitas'], self.seen['pares'], self.seen['suspensas']), 100, self.seen)

    def test_a_new_run_checks_only_what_is_missing(self):
        self.rng, self.centers = np.random.default_rng(1), []
        self.gallery.identities = [Identity(f'FACE-{n:08X}', [self.face(np.eye(self.SIZE)[n], 0.3) for _ in range(5)], name=f'Pessoa {n}') for n in range(20)]
        kept, check = self.gallery.checks_path, suspects.check

        def asked() -> list[str]:
            names: list[str] = []
            with mock.patch.object(suspects, 'check', side_effect=lambda crowd, name: names.append(name) or check(crowd, name)):
                SuspectWatch(self.gallery).check_now()
            return names
        self.assertEqual((len(asked()), asked()), (20, []))
        self.gallery.identities[3].prototypes.append(self.face(np.eye(self.SIZE)[3], 0.3))
        self.assertEqual(asked(), ['Pessoa 3'])
        self.gallery.identities.pop(7)
        self.assertEqual(asked(), [])
        self.assertNotIn(b'Pessoa 7', kept.read_bytes())  # apagada: o nome não fica no arquivo
        with mock.patch('facerec.gallery.checks.rules', lambda: 'outras'):
            self.assertEqual(len(asked()), 19)
        self.assertEqual(len(asked()), 19)
        kept.write_bytes(b'estragado' * 1000)
        self.assertEqual((len(asked()), asked()), (19, []))  # o estragado sai e é refeito

    def test_a_cancelled_check_writes_nothing_more(self):
        self.rng, self.centers = np.random.default_rng(1), []
        self.gallery.identities = [self.newcomer() for _ in range(20)]
        kept = self.gallery.checks_path
        with mock.patch.object(suspect_watch, 'SAVE_EVERY', 0.0):
            watch = SuspectWatch(self.gallery)
            watch._start()
            old = watch._work
            for _ in range(3):
                old.step()
            watch._stop()
            before = kept.read_bytes()
            while old.step():  # a linha de execução antiga ainda estava no meio de uma volta
                pass
            self.assertEqual(kept.read_bytes(), before)

    def test_only_who_changed_is_checked(self):
        self.rng, self.centers = np.random.default_rng(1), []
        self.gallery.identities = [Identity(f'FACE-{n:08X}', [self.face(np.eye(self.SIZE)[n], 0.3) for _ in range(5)], name=f'Pessoa {n}') for n in range(20)]
        watch, asked = SuspectWatch(self.gallery), []
        watch.check_now()
        check = suspects.check
        with mock.patch.object(suspects, 'check', side_effect=lambda crowd, name: asked.append(name) or check(crowd, name)):
            watch.check_now()
            self.assertEqual(asked, [])
            self.gallery.identities[3].prototypes.append(self.face(np.eye(self.SIZE)[3], 0.3))
            watch.check_now()
            self.assertEqual(asked, ['Pessoa 3'])

    def test_it_runs_outside_the_main_loop(self):
        self.rng, self.centers = np.random.default_rng(2), []
        self.gallery.identities = [self.newcomer() for _ in range(20)]
        for fails in (False, True):
            with self.subTest(fails=fails), mock.patch.object(suspect_watch.Round, 'advance', in_background), mock.patch.object(
                    suspect_watch, 'inspect', side_effect=RuntimeError('x') if fails else suspects.inspect):
                self.gallery.checks_path.unlink(missing_ok=True)
                watch = SuspectWatch(self.gallery)
                watch.tick()
                self.assertIsNotNone(watch._work)
                until = time.monotonic() + 20
                while watch._work is not None and time.monotonic() < until:
                    self.assertEqual(watch.tick(), '')
                    time.sleep(0.005)
                self.assertIsNone(watch._work)
                self.assertEqual(watch._last is None, fails)
                if not fails:
                    self.assertEqual(watch.checked_samples, len(reference.snapshot(self.gallery)))



class LoopCostTest(unittest.TestCase):
    """O que se repete a cada volta do laço não pode crescer com o cadastro."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.gallery = open_gallery(Path(folder.name))
        self.people = [random_person() for _ in range(6)]
        for n, person in enumerate(self.people):
            self.gallery.enroll([sample_of(person) for _ in range(8)], f'P{n}' if n else None)

    def test_a_float64_face_is_compared_in_float32(self):
        face = sample_of(self.people[3])
        people, sims = self.gallery.similarities(np.asarray(face, np.float64))
        self.assertEqual(sims.dtype, np.float32)
        np.testing.assert_allclose(sims, [self.gallery.similarity(i, face) for i in people], atol=1e-5)
        used = []

        class Watched(np.ndarray):
            def __rmatmul__(self, other):
                used.append(other.dtype)
                return np.asarray(other) @ np.asarray(self)
        parts = self.gallery._matrix._base.samples if self.gallery._matrix._base.size else self.gallery._matrix._extra.samples
        parts.parts = [(m.view(Watched), rows, at) for m, rows, at in parts.parts]
        self.gallery.similarities(np.asarray(face, np.float64))
        self.assertEqual(set(used), {np.dtype(np.float32)})

    def test_the_names_are_only_made_again_when_something_changes(self):
        names = self.gallery.index.names
        self.assertEqual(names, {i.id: self.gallery.display_name(i) for i in self.gallery.identities})
        self.gallery.evaluate(sample_of(self.people[1]))
        self.assertIs(self.gallery.index.names, names)
        self.gallery.identities[1].name = 'Outro'
        self.assertEqual(self.gallery.index.names[self.gallery.identities[1].id], 'Outro')
        self.assertNotEqual(names, self.gallery.index.names)  # o de antes não muda por baixo de quem o guardou
        self.gallery.delete([self.gallery.identities[1].id])
        self.assertEqual(len(self.gallery.index.names), 5)

    def test_the_first_copy_does_not_hold_the_loop(self):
        store, go, done = self.gallery.store, threading.Event(), []
        self.gallery.save(force=True)
        with mock.patch.object(store.samples, 'tick', lambda now: (go.wait(10), done.append(now))):
            store.tick()
            store.tick()  # ainda copiando: o laço segue
            self.assertEqual(done, [])
            go.set()
            store.tick(now=True)  # alguém apagado, ou o App parando: espera a que está em andamento e faz outra
            self.assertEqual(done, [False, True])


if __name__ == '__main__':
    unittest.main()
