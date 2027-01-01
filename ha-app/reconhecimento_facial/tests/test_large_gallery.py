"""Cadastro grande: gravar só quem mudou, e a matriz com anexo dá o mesmo resultado que comparar com todos."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from facerec.gallery import EmbeddingModel, Gallery, Identity, PeopleStore
from facerec.gallery import people_store
from facerec.gallery.gallery import CLOSEST
from facerec.gallery.sample import with_info
from facerec.gallery.suspects import _medians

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
            people, sims = self.gallery._similarities(emb)
            direct = [max(float(np.asarray(e) @ emb) for e in i.all_prototypes) for i in people]
            np.testing.assert_allclose(sims, direct, atol=1e-5)
            order = sorted(direct, reverse=True)
            match = self.gallery.evaluate(emb)
            self.assertIs(match.identity, people[int(np.argmax(direct))])
            self.assertAlmostEqual(match.margin, order[0] - order[1], places=5)
            self.assertEqual(len(match.scores), CLOSEST)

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

    def test_medians_in_groups_are_the_same(self):
        owner = self.rng.permutation(np.repeat(np.arange(12), self.rng.integers(1, 7, 12)))
        vectors = np.stack([photo(self.rng) for _ in owner])
        mine = np.flatnonzero(owner == 4)
        block = vectors[mine] @ vectors.T
        table = _medians(block, owner, 12, mine, 4)
        for person in set(range(12)) - {4}:
            np.testing.assert_array_equal(table[:, person], np.median(block[:, owner == person], axis=1))


if __name__ == '__main__':
    unittest.main()
