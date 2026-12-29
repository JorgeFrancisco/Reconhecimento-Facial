"""Objeto confundido com rosto não conta como outra pessoa no *Juntar amostras*; uma pessoa de verdade conta."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from facerec.config import Settings
from facerec.false_faces import HIT_WORTH, MAX_MISSES, OBJECT_AFTER, REOPEN_AGAIN, SPOT_MEMORY, FalseFaces
from facerec.gallery import Gallery, GalleryStore, PhotoStore
from facerec.guided import CROWD
from facerec.hub import Hub
from facerec.pace import ACTIVE_AFTER_TRIGGER

from tests.helpers import FakeDetector, FakeFace, FakeQuality, FakeRecognizer, random_person, sample_of

IMAGE = np.zeros((1080, 1920, 3), np.uint8)
IMAGE[:] = (90, 140, 200)
BOX = (0.0, 400.0, 115.0, 515.0)


class FalseFacesTest(unittest.TestCase):
    def setUp(self):
        self.spots, self.now = FalseFaces(), 1000.0

    def miss(self, times, box=BOX):
        for _ in range(times):
            self.now += 0.2
            self.spots.missed(box, self.now)

    def test_only_a_place_that_never_shows_a_face_is_an_object(self):
        self.miss(OBJECT_AFTER - 1)
        self.assertFalse(self.spots.is_object(BOX, self.now))
        self.miss(1)
        self.assertTrue(self.spots.is_object((5, 398, 118, 512), self.now))  # a caixa treme um pouco
        self.assertFalse(self.spots.is_object((900, 400, 1015, 515), self.now))

    def test_one_doubtful_hit_does_not_clear_it_but_a_sure_face_does(self):
        self.miss(MAX_MISSES + 10)
        self.spots.found(BOX, self.now, sure=False)
        self.assertTrue(self.spots.is_object(BOX, self.now))
        self.spots.found(BOX, self.now, sure=True)
        self.assertFalse(self.spots.is_object(BOX, self.now))

    def test_someone_in_profile_found_now_and_then_is_not_an_object(self):
        for _ in range(30):
            self.miss(HIT_WORTH)
            self.spots.found(BOX, self.now, sure=False)
            self.assertFalse(self.spots.is_object(BOX, self.now))

    def test_the_place_is_forgotten_after_a_while_or_when_cleared(self):
        self.miss(OBJECT_AFTER)
        self.assertFalse(self.spots.is_object(BOX, self.now + SPOT_MEMORY))
        self.miss(OBJECT_AFTER)
        self.spots.clear()
        self.assertFalse(self.spots.is_object(BOX, self.now))


class GuidedWithAnObjectTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        directory = Path(self.tmp.name)
        self.gallery = Gallery(GalleryStore(directory / 'gallery.json'), PhotoStore(directory / 'photos'))
        self.ana, self.other = random_person(), random_person()
        self.gallery.enroll([sample_of(self.ana) for _ in range(8)], 'Ana')
        self.gallery.enroll([sample_of(random_person()) for _ in range(8)], 'Bia')
        self.detector, recognizer = FakeDetector(), FakeRecognizer()
        recognizer.embeddings = {1000 + 140 * 0.3: self.ana, 100 + 140 * 0.3: self.other}
        settings = Settings(recheck_interval=0.0, steady_interval=0.0)
        settings.cameras[0].detect_source = 'rtsp://cam/sub'
        self.hub = Hub(settings, self.gallery, self.detector, recognizer, FakeQuality(), refiner=FakeDetector())
        self.engine, self.now = self.hub.engines[0], 1000.0

    def run_frames(self, frames, second, found):
        """Ana e um segundo rosto; `found`: o recorte do principal acha o segundo."""
        def refine(_detail, face, _refiner):
            return face if found or face.bbox[0] > 500 else None

        with mock.patch('facerec.engine.refine_face', refine):
            for _ in range(frames):
                self.now += 0.25
                self.detector.faces = [FakeFace(1000, 400, 140), second]
                self.engine.process(IMAGE, self.now, detail=IMAGE)

    def capture(self):
        self.hub.guided.start(self.gallery.by_name('Ana'), self.now)
        return self.hub.guided.capture

    def test_object_stops_counting_as_a_second_person(self):
        self.run_frames(OBJECT_AFTER, FakeFace(100, 400, 140), found=False)
        capture = self.capture()
        self.run_frames(8, FakeFace(100, 400, 140), found=False)
        self.assertEqual((len(capture.samples), capture.refused[CROWD]), (8, 0))

    def test_weak_or_tiny_detection_is_not_a_second_person(self):
        for second in (FakeFace(100, 400, 140, confidence=0.65), FakeFace(100, 400, 15)):
            with self.subTest(side=float(second.bbox[2] - second.bbox[0])):
                capture = self.capture()
                self.run_frames(4, second, found=False)
                self.assertEqual((len(capture.samples), capture.refused[CROWD]), (4, 0))

    def quiet_with(self, frames, *faces, found=False, detail=IMAGE):
        with mock.patch('facerec.engine.refine_face', lambda _d, face, _r: face if found else None):
            for _ in range(frames):
                self.now += 0.25
                self.detector.faces = list(faces)
                self.engine.process(IMAGE, self.now, detail=detail, detail_size=IMAGE.shape[:2])

    def calm_object(self):
        thing = FakeFace(100, 400, 140)
        self.quiet_with(OBJECT_AFTER, thing)
        self.assertTrue(self.engine.pace.active(self.now))
        self.quiet_with(int(ACTIVE_AFTER_TRIGGER * 4) + 4, thing)
        self.assertFalse(self.engine.pace.active(self.now))
        return thing

    def test_object_stops_speeding_up_the_search_even_when_seen_as_weak(self):
        self.calm_object()
        self.quiet_with(8, FakeFace(100, 400, 140, confidence=0.65))
        self.assertFalse(self.engine.pace.active(self.now))

    def test_object_stays_known_while_the_main_stream_is_closed(self):
        thing = self.calm_object()
        self.quiet_with(int(SPOT_MEMORY * 4) + 40, thing, detail=None)
        self.assertFalse(self.engine.pace.active(self.now))

    def test_a_face_elsewhere_speeds_up_at_once(self):
        thing = self.calm_object()
        self.engine.pace.last_detection = 0.0
        self.quiet_with(1, thing, FakeFace(1000, 400, 140, confidence=0.65))
        self.assertTrue(self.engine.pace.active(self.now))

    def test_a_face_found_in_the_place_of_the_object_speeds_up_at_once(self):
        thing = self.calm_object()
        self.engine.pace.last_detection = 0.0
        self.quiet_with(1, thing, found=True)
        self.assertTrue(self.engine.pace.active(self.now))

    def test_object_reopens_the_main_stream_only_once(self):
        thing = FakeFace(100, 400, 140)
        self.quiet_with(130, thing)
        self.assertIsNotNone(self.engine.detail_stuck(self.now))  # pode ser travamento: reabre para tirar a dúvida
        self.engine.detail_reopened(self.now)
        self.quiet_with(200, thing)
        self.assertIsNone(self.engine.detail_stuck(self.now))  # continuou igual: é objeto

    def test_a_face_elsewhere_still_shows_that_the_main_stream_is_stuck(self):
        self.quiet_with(130, FakeFace(100, 400, 140))
        self.engine.detail_reopened(self.now)
        self.quiet_with(130, FakeFace(1000, 400, 140))
        self.assertIsNotNone(self.engine.detail_stuck(self.now))

    def test_the_same_place_can_reopen_again_much_later(self):
        thing = FakeFace(100, 400, 140)
        self.quiet_with(130, thing)
        self.engine.detail_reopened(self.now)
        for _ in range(int(REOPEN_AGAIN // 60) + 1):  # o objeto continua à vista, sem processar tudo
            self.now += 60
            self.engine.false_faces.missed((100.0, 400.0, 240.0, 540.0), self.now)
        self.quiet_with(160, thing)
        self.assertIsNotNone(self.engine.detail_stuck(self.now))

    def test_a_real_second_person_still_blocks_the_capture(self):
        self.run_frames(OBJECT_AFTER, FakeFace(100, 400, 140), found=True)
        capture = self.capture()
        self.run_frames(8, FakeFace(100, 400, 140), found=True)
        self.assertEqual(capture.samples, [])
        self.assertGreaterEqual(capture.refused[CROWD], 8)


if __name__ == '__main__':
    unittest.main()
