"""Desvio do aprendizado: de visita em visita, o cadastro de uma pessoa não pode ir virando o de outra.

Rostos simulados, com semelhanças parecidas com as medidas em fotos de verdade (27/12/2026): entre
parentes próximos, até cerca de 0,5; para aprender é preciso 0,60.
"""

import tempfile
import unittest
from pathlib import Path

import numpy as np

from facerec.config import Settings
from facerec.gallery import Gallery, GalleryStore, PhotoStore
from facerec.hub import Hub

from tests.helpers import FakeDetector, FakeFace, FakeQuality, FakeRecognizer, random_person, sample_of, with_similarity

STEP = 1.0
VISIT = 12  # imagens por visita: já reconhecido, o rosto só é conferido a cada 2 s, e aprender pede 4 conferências
POSE = 0.8  # semelhança de cada visita (ângulo, luz) com o rosto "médio" da pessoa
RELATIVE = 0.5  # semelhança entre os rostos médios de dois parentes


class LearningDriftTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        directory = Path(tmp.name)
        self.gallery = Gallery(GalleryStore(directory / 'gallery.json'), PhotoStore(directory / 'photos'))
        self.ana = random_person()
        self.relative = with_similarity(self.ana, RELATIVE)
        self.ana_id = self.enroll(self.ana, 'Ana')
        self.detector, self.recognizer, self.settings = FakeDetector(), FakeRecognizer(), Settings()
        self.now = 1000.0

    def enroll(self, person, name):
        return self.gallery.enroll([with_similarity(person, POSE) for _ in range(15)], name)

    def visits(self, people, rounds=40):
        """Cada pessoa passa `rounds` vezes pela câmera, cada vez num ângulo; devolve os nomes dados a cada uma."""
        engine = Hub(self.settings, self.gallery, self.detector, self.recognizer, FakeQuality()).engines[0]
        names = [set() for _ in people]
        face = FakeFace(100, 100, 120)
        for _ in range(rounds):
            for person, seen in zip(people, names, strict=True):
                pose = with_similarity(person, POSE)
                for _ in range(VISIT):
                    self.now += STEP
                    self.detector.faces = [face]
                    self.recognizer.embeddings = {float(face.landmarks[0][0]): sample_of(pose, 0.005)}
                    result = engine.process(np.full((480, 640, 3), (90, 140, 200), np.uint8), self.now)
                    seen.update(v.title for v in result.faces if v.known)
                self.detector.faces = []
                self.now += 60  # saiu; a próxima visita é outra trilha
                engine.process(np.full((480, 640, 3), (90, 140, 200), np.uint8), self.now)
        return names

    @staticmethod
    def foreign(identity, owner, other):
        """Amostras do cadastro que são mais parecidas com a outra pessoa que com a dona."""
        return sum(float(p @ other) > float(p @ owner) for p in identity.all_prototypes)

    def test_a_relative_without_enrollment_never_enters_the_gallery(self):
        before = len(self.ana_id.all_prototypes)
        names = self.visits([self.ana, self.relative, random_person()])
        self.assertGreater(len(self.ana_id.all_prototypes), before)  # a própria Ana continua sendo aprendida
        self.assertEqual(self.foreign(self.ana_id, self.ana, self.relative), 0)
        self.assertEqual(names, [{'Ana'}, set(), set()])

    def test_two_enrolled_relatives_do_not_mix(self):
        other = self.enroll(self.relative, 'Bia')
        names = self.visits([self.ana, self.relative])
        self.assertEqual((self.foreign(self.ana_id, self.ana, self.relative),
                          self.foreign(other, self.relative, self.ana)), (0, 0))
        self.assertEqual(names, [{'Ana'}, {'Bia'}])

    def test_only_the_relative_in_front_of_the_camera(self):
        """O pior caso: nenhuma amostra nova da Ana, só o parente, muitas vezes."""
        before = len(self.ana_id.all_prototypes)
        self.assertEqual(self.visits([self.relative], rounds=120), [set()])
        self.assertEqual(len(self.ana_id.all_prototypes), before)

    def test_this_simulation_catches_a_loose_rule(self):
        """Prova de que os testes acima pegam o desvio: com a regra frouxa, o cadastro da Ana é tomado."""
        self.settings.threshold = self.settings.learn_threshold = 0.3
        self.assertEqual(self.visits([self.relative]), [{'Ana'}])
        self.assertGreater(self.foreign(self.ana_id, self.ana, self.relative), 5)


if __name__ == '__main__':
    unittest.main()
