"""Segundo modelo na dúvida: quando é chamado, quando pode dar o nome e o que acontece com as amostras dele."""

import json
import tempfile
import time
import types
import unittest
from collections import Counter
from dataclasses import replace
from pathlib import Path
from unittest import mock

import numpy as np

from facerec import second_opinion
from facerec.config import CameraConfig, Settings
from facerec.gallery import EmbeddingModel, Gallery, GalleryStore, PhotoStore
from facerec.gallery.sample import SampleInfo, info_of, with_info
from facerec.gallery.suspects import fingerprint
from facerec.hub import Hub
from facerec.second_opinion import MAX_CALLS, MIN_PAIRS, Doubt, Job, SecondOpinion, Worker

from .helpers import FakeDetector, FakeFace, FakeQuality, FakeRecognizer, random_person, sample_of, with_similarity
from tests.helpers import taken

MODEL = EmbeddingModel('maior:teste', 512)
FRAME = np.full((480, 640, 3), (60, 90, 160), np.uint8)  # com cor: sem ela, o ambiente estaria no infravermelho


class HandWorker(Worker):
    """Só calcula quando o teste manda."""

    def __init__(self, model):
        super().__init__(lambda: model)
        self.jobs = []

    def add(self, job):
        self.jobs.append(job)
        return job

    def work(self):
        jobs, self.jobs = self.jobs, []
        for job in jobs:
            self.compute(job)
        return len(jobs)


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.gallery = Gallery(GalleryStore(self.dir / 'gallery.json'), PhotoStore(self.dir / 'photos'))
        self.answer = random_person()  # o que o maior responde para um rosto em dúvida
        self.worker = HandWorker(lambda crop: crop if crop.ndim == 1 else self.answer)
        self.second = self.open()

    def open(self):
        return SecondOpinion(self.gallery, 0.5, 0.06, MODEL, self.dir / 'second.json', self.worker)

    def person(self, name, pairs=MIN_PAIRS, samples=12):
        """Pessoa com `pairs` amostras que têm par; devolve (ID, rosto no de sempre, rosto no maior)."""
        small, big = random_person(), random_person()
        identity = self.gallery.enroll([sample_of(small)], name)
        for n in range(samples):
            s = with_info(sample_of(small), SampleInfo('Sala'))
            if n < pairs:
                s.crop = sample_of(big)  # no teste, o "rosto" já é a resposta do modelo
            identity.prototypes.append(s)
        self.settle()
        return identity, small, big

    def settle(self):
        self.second.tick()
        self.worker.work()
        self.second.tick()

    def ask(self, seen, big, readings=2):
        """Leituras de um rosto em dúvida e a resposta do maior."""
        doubt, self.answer = Doubt(), big
        for n in range(readings):
            self.second.reading(doubt, self.gallery.evaluate(seen), 10.0 + n, lambda: FRAME)
        self.second.advance(doubt, 100.0)
        self.asked = self.worker.work()
        return self.second.advance(doubt, 101.0)


class DecisionTest(Base):
    def test_confirms_who_the_first_model_was_unsure_about(self):
        ana, small, big = self.person('Ana')
        self.person('Bia')
        found = self.ask(with_similarity(ana.prototypes[0], 0.44), with_similarity(big, 0.7))
        self.assertIs(found[0], ana)

    def test_never_names_someone_else(self):
        ana, _, _ = self.person('Ana')
        _, _, bia_big = self.person('Bia')
        self.assertIsNone(self.ask(with_similarity(ana.prototypes[0], 0.44), bia_big))
        self.assertEqual(self.asked, 1)

    def test_a_stranger_stays_unknown(self):
        ana, _, _ = self.person('Ana')
        self.person('Bia')
        self.assertIsNone(self.ask(with_similarity(ana.prototypes[0], 0.44), random_person()))

    def test_far_from_everyone_is_not_even_asked(self):
        ana, _, big = self.person('Ana')
        self.assertIsNone(self.ask(with_similarity(ana.prototypes[0], 0.3), big))
        self.assertEqual(self.asked, 0)

    def test_needs_enough_samples_of_the_person(self):
        ana, _, big = self.person('Ana', pairs=MIN_PAIRS - 1)
        self.assertIsNone(self.ask(with_similarity(ana.prototypes[0], 0.44), big))
        self.assertEqual(self.asked, 0)

    def test_does_not_choose_between_two_when_it_only_knows_one(self):
        ana, _, _ = self.person('Ana')
        bia, _, _ = self.person('Bia', pairs=0)
        match = self.gallery.evaluate(with_similarity(ana.prototypes[0], 0.44))
        self.assertTrue(self.second._can_judge(match))  # a Bia está longe: não é uma escolha entre as duas
        self.assertFalse(self.second._can_judge(replace(match, runner_up='Bia', margin=0.01)))
        self.assertEqual(self.second.count(bia), 0)

    def test_alone_in_the_gallery_needs_more_similarity(self):
        ana, _, _ = self.person('Ana')
        seen = with_similarity(ana.prototypes[0], 0.44)
        own = self.second._by_id[ana.id][0]
        with mock.patch.dict(self.second._by_id, {ana.id: own[None]}), mock.patch.object(self.second, 'count', lambda _i: MIN_PAIRS):
            self.assertIsNone(self.ask(seen, with_similarity(own, 0.50)))
            self.assertIsNotNone(self.ask(seen, with_similarity(own, 0.55)))

    def test_person_deleted_while_it_was_thinking(self):
        ana, _, big = self.person('Ana')
        doubt, self.answer = Doubt(), big
        for n in range(2):
            self.second.reading(doubt, self.gallery.evaluate(with_similarity(ana.prototypes[0], 0.44)), n, lambda: FRAME)
        self.second.advance(doubt, 100.0)
        self.gallery.delete([ana.id])
        self.worker.work()
        self.assertIsNone(self.second.advance(doubt, 101.0))

    def test_asks_at_most_twice_and_about_the_sharpest_faces(self):
        ana, _, _ = self.person('Ana')
        doubt, match, crops = Doubt(), self.gallery.evaluate(with_similarity(ana.prototypes[0], 0.44)), []
        self.worker = self.second.worker = HandWorker(lambda crop: (crops.append(int(crop[0])), random_person())[1])
        for n, sharp in enumerate((11, 19, 12, 17, 13)):
            self.second.reading(doubt, match, sharp, lambda sharp=sharp: np.array([sharp]))
        for n in range(6):
            self.assertIsNone(self.second.advance(doubt, 100.0 + n))
            self.worker.work()
        self.assertEqual(crops, [19, 17])
        self.assertEqual(doubt.calls, MAX_CALLS)

    def test_one_reading_is_not_enough(self):
        ana, _, big = self.person('Ana')
        self.assertIsNone(self.ask(with_similarity(ana.prototypes[0], 0.44), big, readings=1))
        self.assertEqual(self.asked, 0)


class PairsTest(Base):
    def test_survive_a_restart(self):
        ana, _, _ = self.person('Ana')
        self.gallery.mark_dirty()
        self.second.save(force=True)
        self.gallery = Gallery(GalleryStore(self.dir / 'gallery.json'), PhotoStore(self.dir / 'photos'))
        self.second = self.open()
        self.second.tick()
        self.assertEqual(self.second.count(self.gallery.get(ana.id)), MIN_PAIRS)

    def test_old_samples_have_none(self):
        ana, _, _ = self.person('Ana', pairs=0)
        self.assertEqual(self.second.count(ana), 0)

    def test_deleted_person_leaves_the_disk(self):
        ana, _, _ = self.person('Ana')
        self.second.save(force=True)
        self.gallery.delete([ana.id])
        self.second.tick()
        self.assertEqual(json.loads((self.dir / 'second.json').read_text(encoding='utf-8'))['pairs'], {})
        self.assertEqual([p.name for p in self.dir.glob('second*')], ['second.json'])

    def test_follow_the_sample_through_suspension(self):
        ana, _, _ = self.person('Ana')
        out = next(s for s in ana.prototypes if fingerprint(s) in self.second.pairs)
        ana.prototypes = [s for s in ana.prototypes if s is not out]
        self.gallery.quarantine.samples = [types.SimpleNamespace(code=fingerprint(out))]
        self.second.tick()
        self.assertEqual(self.second.count(ana), MIN_PAIRS - 1)
        ana.prototypes.append(with_info(np.array(out), info_of(out)))  # restaurada do arquivo: sem o rosto
        self.second.tick()
        self.assertEqual(self.second.count(ana), MIN_PAIRS)

    def test_visitor_gets_them_only_with_a_name(self):
        visitor = self.gallery.enroll([sample_of(random_person())])
        sample = with_info(sample_of(random_person()), None)
        sample.crop = random_person()
        visitor.prototypes.append(sample)
        self.second.tick()
        self.assertEqual(self.worker.jobs, [])
        self.gallery.rename(visitor, 'Ana')
        self.settle()
        self.assertEqual(self.second.count(visitor), 1)

    def test_bad_files_are_kept_aside(self):
        path = self.dir / 'second.json'
        good = {'version': 1, 'model': MODEL.name, 'pairs': {'a': [0.0] * 512}}
        for n, text in enumerate(('{', '[]', json.dumps(good | {'model': 'outro'}), json.dumps(good | {'pairs': {'a': [1.0]}}))):
            with mock.patch('facerec.second_opinion.time.strftime', return_value=str(n)):
                path.write_text(text, encoding='utf-8')
                self.assertEqual(self.open().pairs, {})
            self.assertEqual((self.dir / f'second.json.recusada-{n}').read_text(encoding='utf-8'), text)
        path.write_text(json.dumps(good), encoding='utf-8')
        self.assertEqual(list(self.open().pairs), ['a'])

    def test_full_disk_tries_again(self):
        self.person('Ana')
        with mock.patch('builtins.open', side_effect=OSError('sem espaço')):
            self.second._dirty = True
            self.second.save(force=True)
        self.assertTrue(self.second._dirty)
        self.second.save(force=True)
        self.assertFalse(self.second._dirty)


class WorkerTest(unittest.TestCase):
    def test_runs_in_the_background_with_doubts_first(self):
        order, worker = [], None

        def load():
            worker.add(Job(np.array([2]), 'par'))  # enquanto carrega, chegam um par e uma dúvida
            worker.add(Job(np.array([3])))
            return lambda crop: order.append(int(crop[0])) or crop
        worker = Worker(load)
        first = worker.add(Job(np.array([1])))
        limit = time.monotonic() + 5
        while len(order) < 3 and time.monotonic() < limit:
            time.sleep(0.01)
        self.assertEqual(order, [1, 3, 2])
        self.assertTrue(first.done)

    def test_without_the_model_it_waits_before_trying_again(self):
        load = mock.Mock(side_effect=OSError('sem internet'))
        worker, jobs = Worker(load), [Job(np.zeros(1)), Job(np.zeros(1))]
        for job in jobs:
            worker.compute(job)
        self.assertEqual((load.call_count, worker.available, [j.done for j in jobs], jobs[0].result), (1, False, [True, True], None))

    def test_one_failure_does_not_stop_it(self):
        model = mock.Mock(side_effect=[RuntimeError('falhou'), np.ones(1)])
        worker, bad, good = Worker(lambda: model), Job(np.zeros(1)), Job(np.zeros(1))
        worker.compute(bad)
        worker.compute(good)
        self.assertEqual((bad.done, bad.result, worker.available), (True, None, True))
        self.assertIsNotNone(good.result)


class EngineTest(Base):
    def setUp(self):
        super().setUp()
        self.ana, _, self.big = self.person('Ana')
        self.person('Bia')
        self.detector, self.recognizer, self.quality = FakeDetector(), FakeRecognizer(), FakeQuality()
        settings = Settings(cameras=[CameraConfig('Sala', 'x')], motion_sensitivity=0.0, idle_interval=0.0, quiet_interval=0.0, steady_interval=0.0)
        patch = mock.patch('facerec.engine.face_crop', lambda _f, _l: FRAME)
        patch.start()
        self.addCleanup(patch.stop)
        self.hub = Hub(settings, self.gallery, self.detector, self.recognizer, self.quality, second=self.second)
        self.engine, self.now = self.hub.engines[0], time.time()
        self.unsure = with_similarity(self.ana.prototypes[0], 0.44)  # um só: a média de vários diferentes daria certeza

    def see(self, emb, frames=1, frontal=False):
        face = FakeFace(100, 100, frontal=frontal)
        self.detector.faces = [face]
        self.recognizer.embeddings = {float(face.landmarks[0][0]): emb}
        for _ in range(frames):
            self.now += 0.25
            result = self.engine.process(FRAME, self.now)
        return result

    def doubtful(self):
        return self.unsure

    def test_names_the_person_without_teaching_or_confirming(self):
        self.answer, before = self.big, len(self.ana.all_prototypes)
        self.see(self.doubtful(), 3)
        self.assertEqual(self.engine.presence.seen, {})
        self.worker.work()
        view = self.see(self.doubtful(), 3).faces[0]
        self.assertEqual(view.title, 'Ana')
        self.assertIn('Ana', self.engine.presence.seen)
        self.assertEqual((len(self.ana.all_prototypes), self.engine.tracker.tracks[0].confirmed_at), (before, 0.0))
        self.assertIn('segundo_modelo=1', self.engine.stats_report(self.now + 100))

    def test_answer_that_arrives_after_the_person_left(self):
        self.answer = self.big
        self.see(self.doubtful(), 3)
        left, self.detector.faces = self.now, []
        self.worker.work()
        self.engine.process(FRAME, self.now + 2)
        self.assertEqual(self.engine.presence.seen['Ana'], left)  # vale a hora em que ela foi vista
        self.engine.process(FRAME, self.now + 6)
        self.assertIn('Ana', taken(self.engine)[0]['texto'])

    def test_a_photo_or_infrared_is_never_asked(self):
        self.quality.alive = 0.1
        self.see(self.doubtful(), 4, frontal=True)
        self.assertEqual(self.worker.jobs, [])
        self.quality.alive = 0.95
        with mock.patch.object(type(self.engine.room_light), 'infrared', True, create=True):
            self.see(self.doubtful(), 4)
        self.assertEqual(self.worker.jobs, [])

    def test_the_first_model_wins(self):
        self.answer = self.big
        self.see(self.doubtful(), 3)
        bia = self.gallery.by_name('Bia')
        self.see(bia.prototypes[0], 8)  # reconhecida com certeza enquanto o maior calculava
        self.worker.work()
        self.see(bia.prototypes[0], 1)
        self.assertEqual(list(self.engine.presence.seen), ['Bia'])

    def test_learned_and_guided_samples_get_a_pair(self):
        before = Counter(self.second.pairs)
        self.worker.work()
        self.hub.start_guided(self.ana.id, self.now)
        for _ in range(6):
            self.see(with_similarity(self.ana.prototypes[0], 0.8), frontal=True)
        self.hub.guided.stop()
        self.second.tick()
        self.assertTrue(self.worker.jobs)
        self.assertTrue(all(j.code for j in self.worker.jobs))
        self.worker.work()
        self.second.tick()
        self.assertGreater(len(self.second.pairs), len(before))

    def test_enrolling_with_equal_faces_still_makes_a_pair(self):
        face, crops = random_person(), [random_person() for _ in range(8)]
        samples = []
        for crop in crops:
            sample = with_info(np.array(face), SampleInfo('Sala'))
            sample.crop = crop
            samples.append(sample)
        cleo = self.gallery.enroll(samples, 'Cleo')
        self.assertEqual(len(cleo.prototypes), 1)  # todas iguais: só a média fica
        self.settle()
        self.assertEqual(self.second.count(cleo), 1)

    def test_off_nothing_changes(self):
        hub = Hub(self.hub.settings, self.gallery, self.detector, self.recognizer, self.quality)
        self.engine = hub.engines[0]
        self.see(self.doubtful(), 4)
        hub.tick(self.now)
        self.assertEqual(self.worker.jobs, [])
        self.assertNotIn('segundo_modelo', self.engine.stats_report(self.now + 100))


class DefaultsTest(unittest.TestCase):
    def test_comes_off(self):
        self.assertFalse(Settings().second_model)
        self.assertTrue(Settings.from_options({'second_model': True}).second_model)
        self.assertLess(second_opinion.RENEW, 10)  # antes de o nome da trilha vencer


if __name__ == '__main__':
    unittest.main()
