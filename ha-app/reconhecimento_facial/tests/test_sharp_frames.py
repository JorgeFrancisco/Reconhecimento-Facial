"""Peso dos quadros nítidos na média do reconhecimento, e o prazo dele."""

import tempfile
import unittest
from pathlib import Path

import numpy as np

from facerec.config import Settings
from facerec.gallery import Gallery, GalleryStore, PhotoStore
from facerec.hub import Hub
from facerec.models import face_embedding
from facerec.tracking import SHARP_SECONDS, Track

from tests.helpers import FakeDetector, FakeFace, FakeQuality, FakeRecognizer, random_person, with_similarity

SHARP, BLURRED = 22.0, 12.0  # tamanho do vetor num rosto nítido e num borrado
STEP = 0.2


def image() -> np.ndarray:
    return np.full((480, 640, 3), (90, 140, 200), np.uint8)


class RecognitionAverageTest(unittest.TestCase):
    def setUp(self):
        self.ana = random_person()
        self.track = Track(id=1, box=(0, 0, 1, 1), seen=0.0, created=0.0)

    def add(self, sim: float, norm: float, now: float) -> None:
        self.track.add_embedding(with_similarity(self.ana, sim), True, None, norm, now)

    def similarity(self) -> float:
        return float(self.track.recognition_embedding() @ self.ana)

    def test_one_sharp_frame_outweighs_the_blurred_ones(self):
        # o que não é da Ana em cada quadro aponta para um lado próprio: sorteado, às vezes coincidia e a média mudava
        sides = np.linalg.qr(np.column_stack([self.ana, *(random_person() for _ in range(6))]))[0].T[1:]
        for i in range(6):
            sim, norm = (0.75, SHARP) if i == 2 else (0.1, BLURRED)
            frame = (sim * self.ana + np.sqrt(1 - sim * sim) * sides[i]).astype(np.float32)
            self.track.add_embedding(frame, True, None, norm, i * STEP)
        self.assertGreater(self.similarity(), 0.7)
        self.assertLess(float(self.track.mean_embedding() @ self.ana), 0.5)  # a média simples não chegava

    def test_equally_sharp_frames_keep_the_simple_average(self):
        for norm in (SHARP, BLURRED, 3.0):  # nítidos, borrados ou abaixo do mínimo (ex.: infravermelho)
            self.track.embs, self.track.emb_marks = [], []
            for i in range(8):
                self.add(0.6, norm, i * STEP)
            np.testing.assert_allclose(self.track.recognition_embedding(), self.track.mean_embedding(), atol=1e-5)

    def test_old_sharp_frame_weighs_no_more_than_the_current_one(self):
        self.add(0.75, SHARP, 0.0)
        for i in range(3):
            self.add(0.0, BLURRED, SHARP_SECONDS + 0.1 + i)
        np.testing.assert_allclose(self.track.recognition_embedding(), self.track.mean_embedding(), atol=1e-5)

    def test_average_and_marks_stay_aligned(self):
        for i in range(20):
            self.add(0.5, SHARP, i * STEP)
        self.assertEqual(len(self.track.embs), len(self.track.emb_marks))

    def test_embedding_comes_normalized_with_its_size(self):
        recognizer = FakeRecognizer()
        recognizer.embeddings, recognizer.norm = {0.0: self.ana}, 17.0
        emb, norm = face_embedding(recognizer, None, [[0.0, 0.0]])
        self.assertEqual(emb.shape, (512,))
        self.assertAlmostEqual(norm, 17.0, places=3)
        self.assertAlmostEqual(float(np.linalg.norm(emb)), 1.0, places=5)


class EngineSharpFramesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        directory = Path(tmp.name)
        gallery = Gallery(GalleryStore(directory / 'gallery.json'), PhotoStore(directory / 'photos'))
        self.ana = random_person()
        gallery.enroll([with_similarity(self.ana, 0.97) for _ in range(8)], 'Ana')
        self.detector, self.recognizer = FakeDetector(), FakeRecognizer()
        self.engine = Hub(Settings(), gallery, self.detector, self.recognizer, FakeQuality()).engines[0]
        self.now = 1000.0

    def see(self, emb: np.ndarray, norm: float, frontal: bool = True) -> list:
        self.now += STEP
        face = FakeFace(100, 100, 120, frontal=frontal)
        self.detector.faces = [face]
        self.recognizer.embeddings, self.recognizer.norm = {float(face.landmarks[0][0]): emb}, norm
        return self.engine.process(image(), self.now).faces

    def test_walking_person_with_one_sharp_frame_is_named(self):
        sharp_face = with_similarity(self.ana, 0.65)
        blurred_face = with_similarity(sharp_face, 0.35)  # parecido o bastante para ser a mesma trilha
        names = set()
        for i in range(7):
            sharp = i == 3
            faces = self.see(sharp_face if sharp else blurred_face, SHARP if sharp else BLURRED, sharp)
            names.update(f.title for f in faces if f.known)
        self.assertEqual(names, {'Ana'})
        self.assertEqual(len(self.engine.tracker.tracks), 1)

    def test_blurred_stranger_in_the_same_place_does_not_keep_the_name(self):
        """O pior caso: a Ana nítida até o fim, e o rosto ruim de outra pessoa no mesmo lugar."""
        for _ in range(20):
            self.see(self.ana, SHARP)
        self.assertTrue(self.engine.tracker.tracks[0].name)
        start, stranger, last = self.now, random_person(), 0.0
        while self.now - start < 60:
            faces = self.see(with_similarity(stranger, 0.6), BLURRED, frontal=False)
            if any(f.known or 'Ana' in f.title for f in faces):
                last = self.now - start
        self.assertLess(last, 20)


if __name__ == '__main__':
    unittest.main()
