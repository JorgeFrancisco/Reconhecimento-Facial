"""Apagar ID e É esta pessoa: o ID sai de tudo com o App ligado, e só ele."""

import json
import unittest
from unittest import mock

import numpy as np

from facerec.confirm import Confirmation, _Sequence, _Visit
from facerec.gallery.suspects import Strong, fingerprint
from facerec.passages import BAD_FACE, LOOKALIKE, PassageLog, summarize

from tests import test_engine
from tests.helpers import FakeFace, random_person, sample_of
from tests.test_robustness import AppTest


class HubTest(unittest.TestCase):
    setUp = test_engine.EngineTest.setUp
    tearDown = test_engine.EngineTest.tearDown
    settings = test_engine.EngineTest.settings
    step = test_engine.EngineTest.step

    def visitor(self, person=None):
        identity = self.gallery.enroll([sample_of(random_person() if person is None else person) for _ in range(8)])
        self.gallery.save_photo(identity, b'jpeg', 300.0)
        return identity

    def assert_gone(self, identity):
        self.assertIsNone(self.gallery.get(identity.id))
        self.assertFalse(self.gallery.has_photo(identity))
        store = self.gallery.store
        self.assertFalse((store.folder / identity.id).exists())
        for path in (store.database.path, store.database.copy):
            self.assertNotIn(identity.id.encode(), path.read_bytes(), path.name)

    def test_visitor_in_view_leaves_everything(self):
        face = random_person()
        visitor = self.visitor(face)
        for _ in range(3):
            self.step(FakeFace(100, 100), sample_of(face))
        label = self.gallery.display_name(visitor)
        self.assertIn(label, self.engine.presence.seen)
        self.assertIs(self.hub.enrollment.candidate.identity, visitor)
        self.assertIn('apagado', self.hub.delete(visitor.id))
        self.assert_gone(visitor)
        self.assertEqual(self.engine.presence.seen, {})
        self.assertIsNone(self.hub.enrollment.candidate)
        self.assertFalse(self.hub.enrollment.active)
        [track] = self.engine.tracker.tracks
        self.assertEqual((track.name, track.confirmed_id), (None, None))
        self.assertNotIn(visitor.id, str(summarize(track.passage, 'Sala', 0, 1, 8)))
        self.step(FakeFace(100, 100), sample_of(face))  # continua na frente da câmera: volta a ser desconhecido
        self.assertNotIn(label, self.engine.presence.seen)
        self.assertEqual({i.name for i in self.gallery.identities}, {'Ana', 'Bia'})

    def test_named_person_needs_the_name_typed(self):
        ana = self.gallery.by_name('Ana')
        for typed in ('', 'Bia', 'An'):
            self.assertIn('Nada foi apagado', self.hub.delete(ana.id, typed))
        self.assertIs(self.gallery.get(ana.id), ana)
        self.assertIn('ID apagado', self.hub.delete(ana.id, ' ana '))
        self.assert_gone(ana)
        self.assertIsNotNone(self.gallery.by_name('Bia'))

    def test_nothing_chosen(self):
        for ident in ('', 'FACE-00000000'):
            self.assertIn('Escolha um ID', self.hub.delete(ident))
        self.assertEqual(len(self.gallery.identities), 2)

    def test_what_was_running_for_the_id_stops_and_the_rest_goes_on(self):
        ana, bia = self.gallery.by_name('Ana'), self.gallery.by_name('Bia')
        for identity in (ana, bia):
            self.gallery.save_photo(identity, b'jpeg', 300.0)
        self.hub.start_guided(ana.id, self.now)
        self.hub.swap_photo(bia.id, self.now)
        self.hub.delete(ana.id, 'Ana')
        self.assertFalse(self.hub.guided.active)
        self.assertTrue(self.hub.photo_swap.active)
        self.hub.delete(bia.id, 'Bia')
        self.assertFalse(self.hub.photo_swap.active)

    def test_confirmation_leaves_with_the_id(self):
        ana, confirmer = self.gallery.by_name('Ana'), self.engine.confirmer
        found = Confirmation(ana.id, 'Ana', 'Sala', self.now, 0.8, 0.9, False)
        confirmer.last, confirmer._confirmed, confirmer._waiting = found, {ana.id: _Visit(found, self.now, self.now, np.zeros(1))}, [found]
        confirmer._sequences = {1: _Sequence(ana.id, self.now, self.now, None, None, frames=1)}
        self.hub.delete(ana.id, 'Ana')
        self.assertEqual((confirmer.last, confirmer._confirmed, confirmer._waiting, confirmer._sequences), (None, {}, [], {}))

    def test_another_id_with_the_same_name_keeps_it(self):
        ana = self.gallery.by_name('Ana')
        other = self.visitor()
        other.name = 'Ana'
        self.engine.presence.mark('Ana', self.now)
        self.hub.delete(other.id, 'Ana')
        self.assertIn('Ana', self.engine.presence.seen)
        self.assertIs(self.gallery.by_name('Ana'), ana)

    def test_suspicions_of_the_id_leave_the_record(self):
        ana, bia, watch = self.gallery.by_name('Ana'), self.gallery.by_name('Bia'), self.hub.suspects
        watch.alerts = {'1': {'id': ana.id, 'amostras': []}, '2': {'id': bia.id, 'parece_id': ana.id, 'amostras': []},
                        '3': {'id': bia.id, 'amostras': []}}
        for alert in watch.alerts.values():
            alert |= {'pessoa': 'x', 'tipo': 'y', 'desde': 1.0}
        watch.history = [{'id': ana.id, 'desde': 1.0}, {'id': bia.id, 'desde': 1.0}]
        self.gallery.entries = [(ana, [], []), (bia, [], [])]
        self.hub.delete(ana.id, 'Ana')
        self.assertEqual((list(watch.alerts), watch.history), (['3'], [{'id': bia.id, 'desde': 1.0}]))
        self.assertEqual([e[0] for e in self.gallery.entries], [bia])
        self.assertEqual(self.gallery.store.database.rows('SELECT person_id FROM alerts'), [(bia.id,)] * 2)

    def test_full_disk_is_told(self):
        visitor = self.visitor()
        with mock.patch.object(self.gallery.store, 'save', side_effect=OSError(28, 'cheio')):
            self.assertIn('ainda não gravado', self.hub.delete(visitor.id))
            self.assertIn('ainda não gravado', self.hub.rename(self.gallery.identities[0].id, 'Outro Nome'))

    def test_visitor_was_a_registered_person(self):
        face, ana = random_person(), self.gallery.by_name('Ana')
        visitor = self.visitor(face)
        for _ in range(3):
            self.step(FakeFace(100, 100), sample_of(face))
        samples, photo = list(ana.all_prototypes), self.gallery.has_photo(ana)
        self.assertIn('era Ana', self.hub.was_person(visitor.id, ana.id))
        self.assert_gone(visitor)
        self.assertEqual(list(self.engine.presence.seen), ['Ana'])
        self.assertTrue(all(np.array_equal(a, b) for a, b in zip(ana.all_prototypes, samples, strict=True)))
        self.assertEqual(self.gallery.has_photo(ana), photo)
        self.assertEqual(summarize(self.engine.tracker.tracks[0].passage, 'Sala', 0, 1, 8)['resultado'], 'Ana')

    def test_the_samples_of_the_visitor_go_to_the_registered_person(self):
        ana, face = self.gallery.by_name('Ana'), random_person()
        visitor, bia = self.visitor(face), list(self.gallery.by_name('Bia').all_prototypes)
        for _ in range(3):
            self.step(FakeFace(100, 100), sample_of(face))
        before, arriving = list(ana.all_prototypes), list(visitor.all_prototypes)
        with mock.patch.object(self.gallery, '_screen', lambda who, embs: [Strong('sem evidência')] * len(embs)):
            message = self.hub.was_person(visitor.id, ana.id, keep=True)
        self.assertRegex(message, r'era Ana: amostras passadas para o cadastro: [1-9]')
        self.assertIsNone(self.gallery.get(visitor.id))
        self.assert_gone(visitor)
        self.assertEqual({c for c, in self.gallery.store.samples.rows('SELECT code FROM samples WHERE person_id = ?', (ana.id,))}, {fingerprint(e) for e in ana.all_prototypes})
        self.assertTrue(all(any(e is b for e in ana.all_prototypes) for b in before))
        self.assertTrue(any(any(e is a for e in ana.all_prototypes) for a in arriving))
        self.assertEqual(len(self.gallery.by_name('Bia').all_prototypes), len(bia))
        self.assertEqual(list(self.engine.presence.seen), ['Ana'])
        self.assertIsNone(self.hub.enrollment.candidate)

    def test_only_a_visitor_can_be_another_person(self):
        ana, bia, visitor = self.gallery.by_name('Ana'), self.gallery.by_name('Bia'), self.visitor()
        self.assertIn('visitante sem nome', self.hub.was_person(bia.id, ana.id))
        for person in ('', visitor.id, 'FACE-00000000'):
            self.assertIn('pessoa certa', self.hub.was_person(visitor.id, person))
        self.assertEqual(len(self.gallery.identities), 3)


class PassageTest(unittest.TestCase):
    def summary(self, person=None, **counters):
        log = PassageLog(frames=3, best={'X': 0.5, 'Ana': 0.4}, guided='X')
        for name, values in counters.items():
            getattr(log, name).update(values)
        log.forget('X', person)
        return summarize(log, 'Sala', 0, 1, 8)

    def test_deleted_name_never_shows(self):
        for counters in ({'recognized': {'X': 2}, 'outcomes': {'reconhecido': 2}},
                         {'lookalike': {'X': 2}, 'outcomes': {LOOKALIKE: 2}},
                         {'uncertain': {'Ana ou X': 2}, 'outcomes': {'incerto': 2}}):
            for person in (None, 'Ana'):
                with self.subTest(counters=counters, person=person):
                    text = json.dumps(self.summary(person, **counters), ensure_ascii=False)
                    self.assertNotIn('X', text)

    def test_unrelated_passage_keeps_its_reason(self):
        self.assertIn(BAD_FACE, self.summary(outcomes={BAD_FACE: 3})['texto'])


class PageTest(AppTest):
    def test_the_page_tells_what_stopped(self):
        ana = self.app.gallery.identities[0]
        self.app.gallery.save_photo(ana, b'jpeg', 300.0)
        self.app.hub.start_guided(ana.id)
        self.app.hub.swap_photo(ana.id)
        self.assertIn('Nada foi apagado', self.app.delete_person(self.app.hub.delete, 'Bia', ana.id))
        self.app.delete_person(self.app.hub.delete, 'Ana', ana.id)
        self.assertIsNone(self.app.gallery.get(ana.id))
        self.assertIn('cancelado', self.app.tasks.guided_text)
        self.assertIn('foi apagado', self.app.tasks.photo_text)



if __name__ == '__main__':
    unittest.main()
