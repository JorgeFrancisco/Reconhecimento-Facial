"""Prévia de juntar um visitante: os números mostrados são os da junção de verdade, e nada muda antes dela."""

import unittest
from unittest import mock

import numpy as np

from adapters.homeassistant import who
from facerec.gallery.sample import SampleInfo, quality_of, with_info
from facerec.gallery.suspects import Strong

from tests import test_engine
from tests.helpers import on_disk, random_person, sample_of


def samples(face, n, room='Sala', quality=0.5, yaw=0, noise=0.03):
    return [with_info(np.asarray(sample_of(face, noise), np.float32), SampleInfo(room=room, at=float(i), yaw=yaw, pitch=0, quality=quality)) for i in range(n)]


class JoiningTest(unittest.TestCase):
    setUp = test_engine.EngineTest.setUp
    tearDown = test_engine.EngineTest.tearDown
    settings = test_engine.EngineTest.settings

    def pair(self, old, new):
        ana = self.gallery.by_name('Ana')
        ana.prototypes = list(old)
        visitor = self.gallery.enroll(new)
        visitor.prototypes = list(new)
        self.gallery.save_photo(visitor, b'jpeg', 300.0)
        return ana, visitor

    def check(self, ana, visitor):
        """A prévia não muda nada, e a junção faz o que ela disse."""
        before, disk, held = list(ana.prototypes), on_disk(self.gallery.store.path), list(self.gallery.quarantine.samples)
        told = self.hub.preview_join(visitor, ana)
        self.assertTrue(all(a is b for a, b in zip(before, ana.prototypes, strict=True)))
        self.assertEqual((on_disk(self.gallery.store.path), self.gallery.quarantine.samples), (disk, held))
        self.assertIsNotNone(self.gallery.get(visitor.id))
        message = self.hub.was_person(visitor.id, ana.id, keep=True)
        now = {id(e) for e in ana.all_prototypes}
        self.assertEqual(len(ana.all_prototypes), len(told.after.all_prototypes))
        self.assertEqual((told.entering, told.leaving), (len(now - {id(e) for e in before}), sum(id(e) not in now for e in before)))
        self.assertEqual(told.held, len(self.gallery.quarantine.samples) - len(held))
        self.assertIn(f'para o cadastro: {told.entering}', message)
        self.assertEqual(f'Substituídas: {told.leaving}' in message, bool(told.leaving))
        return told

    def test_a_full_set_changes_the_worst_for_the_new_ones(self):
        face = random_person()
        # as antigas são as mais parecidas entre si: é desses pares que sai uma, e as novas ficam
        ana, visitor = self.pair(samples(face, 45, quality=0.2, noise=0.02), samples(face, 10, room='Escritório', quality=0.8, noise=0.035))
        told = self.check(ana, visitor)
        self.assertEqual((told.entering, told.leaving, told.held, told.advised), (10, 10, 0, True))
        self.assertGreater(told.quality[1], told.quality[0])

    def test_with_room_nothing_leaves(self):
        face = random_person()
        told = self.check(*self.pair(samples(face, 5), samples(face, 6, yaw=40)))
        self.assertEqual((told.entering, told.leaving), (6, 0))

    def test_the_samples_of_an_open_offer_count(self):
        face = random_person()
        ana, visitor = self.pair(samples(face, 5), samples(face, 5))
        for sample in samples(face, 12):
            self.hub.enrollment.visitor_seen(visitor, mock.Mock(id=7), sample, 1.0, self.engine.presence)
        self.assertGreater(self.check(ana, visitor).entering, 5)

    def test_those_of_another_person_are_told_as_suspended(self):
        face = random_person()
        ana, visitor = self.pair(samples(face, 5), samples(face, 6))
        bad = visitor.prototypes[:4]
        verdicts = lambda _who, embs: [Strong('', 'Bia', ('x',)) if any(e is b for b in bad) else Strong('sem evidência') for e in embs]  # noqa: E731
        with mock.patch.object(self.gallery, '_screen', verdicts):
            told = self.check(ana, visitor)
        self.assertEqual((told.held, told.resembles, told.advised), (4, ['Bia'], False))
        self.assertIn('Bia', who.consequences(told, 'Ana')['advice'])

    def test_what_the_page_says(self):
        face = random_person()
        ana, visitor = self.pair(samples(face, 45, quality=0.2), samples(face, 1, room='Escritório', quality=0.8))
        said = who.consequences(self.hub.preview_join(visitor, ana), 'Ana')
        self.assertEqual((said['warn'], said['buttons'][0]['main'], said['lines'][0]), (False, True, 'Entram: 1 amostra.'))
        rows = {row[0]: row[1:] for row in said['table']['rows']}
        self.assertEqual((rows['Total de amostras'], rows['Escritório'], rows['Sala']), (['45', '45'], ['0', '1'], ['45', '44']))
        other = self.pair(samples(face, 5), samples(random_person(), 5))
        self.assertIn('pouco parecido', who.consequences(self.hub.preview_join(other[1], other[0]), 'Ana')['advice'])
        self.assertAlmostEqual(quality_of(ana.prototypes[0]), 0.5)


if __name__ == '__main__':
    unittest.main()
