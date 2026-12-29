"""Câmeras analisadas ao mesmo tempo: só os modelos correm juntos, e o resultado é o mesmo da fila."""

import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from facerec.config import OPTION_KEYS, CameraConfig, Settings
from facerec.gallery import Gallery, GalleryStore, PhotoStore
from facerec.hub import Hub
from facerec.together import Together, cameras_at_once, cores_per_model

from .helpers import FakeDetector, FakeFace, FakeQuality, FakeRecognizer, random_person, sample_of

ROOMS = ('Sala', 'Quarto', 'Cozinha', 'Varanda')


class Model:
    """Conta quantas chamadas estão rodando ao mesmo tempo."""

    def __init__(self, together_with: int = 1) -> None:
        self.running = self.most = 0
        self.lock = threading.Lock()
        self.meet = threading.Barrier(together_with)

    def detect(self):
        with self.lock:
            self.running += 1
            self.most = max(self.most, self.running)
        try:
            self.meet.wait(5)
        finally:
            with self.lock:
                self.running -= 1


class TogetherTest(unittest.TestCase):
    def test_models_overlap_and_the_rest_does_not(self):
        together, model = Together(3), Model(3)
        together.model(model, 'detect')
        inside, clashes = [], []

        def analysis(n):
            def alone():
                inside.append(n)
                time.sleep(0.005)
                if inside != [n]:
                    clashes.append(list(inside))
                inside.remove(n)
            alone()
            model.detect()
            alone()
        together.run([lambda n=n: analysis(n) for n in range(3)])
        self.assertEqual(model.most, 3)
        self.assertEqual(clashes, [])

    def test_a_model_that_uses_another(self):
        together, model = Together(2), Model()
        model.photo = lambda: model.detect()
        together.model(model, 'detect', 'photo')
        together.run([model.photo, model.photo])
        self.assertEqual(model.running, 0)

    def test_limit(self):
        together, model = Together(2), Model(2)
        together.model(model, 'detect')
        together.run([model.detect] * 6)
        self.assertEqual(model.most, 2)

    def test_queue_runs_here_in_order_with_the_model_untouched(self):
        together, model, ran = Together(1), Model(), []
        self.assertIs(together.model(model, 'detect'), model)
        self.assertNotIn('detect', vars(model))
        together.run([lambda n=n: ran.append((n, threading.get_ident())) for n in range(3)])
        self.assertEqual(ran, [(n, threading.get_ident()) for n in range(3)])

    def test_an_error_does_not_stop_the_others_nor_keep_the_turn(self):
        together, ran = Together(2), []

        class Broken:
            def detect(self):
                raise ValueError('modelo')
        broken = together.model(Broken(), 'detect')
        for _ in range(2):
            with self.assertRaises(ValueError):
                together.run([broken.detect, lambda: ran.append(1), lambda: ran.append(2)])
        self.assertEqual(sorted(ran), [1, 1, 2, 2])

    def test_model_outside_the_analysis(self):
        together, model = Together(2), Model()
        together.model(model, 'detect').detect()
        self.assertEqual(model.most, 1)


class OptionTest(unittest.TestCase):
    def test_on_unless_switched_off(self):
        self.assertIn('parallel_cameras', OPTION_KEYS)
        self.assertIs(Settings.from_options({}).parallel_cameras, True)
        self.assertIs(Settings.from_options({'parallel_cameras': False}).parallel_cameras, False)
        config = (Path(__file__).parent.parent / 'config.yaml').read_text(encoding='utf-8')
        self.assertIn('  parallel_cameras: true\n', config)
        self.assertIn('  parallel_cameras: bool\n', config)

    def test_one_camera_per_core(self):
        for cores, parallel, cameras, expected in ((4, True, 2, 2), (4, True, 8, 4), (4, True, 1, 1), (4, False, 8, 1),
                                                   (None, True, 8, 1)):
            with self.subTest(cores=cores, parallel=parallel, cameras=cameras), \
                    mock.patch('os.cpu_count', return_value=cores):
                self.assertEqual(cameras_at_once(parallel, cameras), expected)

    def test_cores_are_shared_among_the_cameras(self):
        for cores, threads, at_once, expected in ((4, 2, 1, 2), (4, 2, 2, 2), (4, 4, 2, 2), (4, 1, 2, 1), (4, 2, 3, 1),
                                                  (4, 2, 4, 1), (12, 2, 4, 2), (None, 2, 1, 2)):
            with self.subTest(cores=cores, threads=threads, at_once=at_once), \
                    mock.patch('os.cpu_count', return_value=cores):
                self.assertEqual(cores_per_model(threads, at_once), expected)


class SameResultTest(unittest.TestCase):
    """As mesmas imagens, em fila e em paralelo: cada câmera vê as mesmas pessoas."""

    def watch(self, limit: int, people: list, samples: dict) -> list:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        gallery = Gallery(GalleryStore(Path(folder.name) / 'gallery.json'), PhotoStore(Path(folder.name) / 'photos'))
        for n, person in enumerate(people):
            gallery.enroll([person] * 3, f'Pessoa {n}')
        detector, recognizer, together = FakeDetector(), FakeRecognizer(), Together(limit)
        recognizer.embeddings = samples

        def slow(action):
            def run(*args):
                time.sleep(0.001)
                return action(*args)
            return run
        by_room = threading.local()
        detector.detect = slow(lambda _frame: [FakeFace(by_room.x, 100)])
        recognizer.get_embedding = slow(recognizer.get_embedding)
        together.model(detector, 'detect')
        together.model(recognizer, 'get_embedding')
        settings = Settings(cameras=[CameraConfig(room, 'rtsp://x') for room in ROOMS], recheck_interval=0)
        hub = Hub(settings, gallery, detector, recognizer, FakeQuality())
        seen: dict = {room: [] for room in ROOMS}
        frame = np.full((480, 1200, 3), 120, np.uint8)
        for step in range(12):
            def analyse(n, engine, step=step):
                by_room.x = 100 + 200 * n
                result = engine.process(frame, now=1000 + step / 4)
                seen[engine.camera.room].append([(v.title, v.known, round(v.sim, 3)) for v in result.faces])
            together.run([lambda n=n, e=e: analyse(n, e) for n, e in enumerate(hub.engines)])
        counts = [(e.stats['frames'], e.stats['detections'], e.stats['faces']) for e in hub.engines]
        return [seen, counts]

    def test_same_people_in_every_room(self):
        people = [random_person() for _ in ROOMS]
        samples = {100 + 200 * n + 36: sample_of(p, 0.02) for n, p in enumerate(people)}
        queue, parallel = self.watch(1, people, samples), self.watch(4, people, samples)
        self.assertEqual(parallel, queue)
        self.assertEqual([views[-1][0][0] for views in queue[0].values()], [f'Pessoa {n}' for n in range(len(ROOMS))])


if __name__ == '__main__':
    unittest.main()
