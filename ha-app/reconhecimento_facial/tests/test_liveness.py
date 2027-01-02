"""Prova de vida: as respostas do módulo, sem depender do reconhecimento."""

from __future__ import annotations

import io
import subprocess
import sys
import types
import unittest
from contextlib import redirect_stdout
from unittest import mock

import numpy as np

from facerec import liveness
from facerec.liveness import ATTACK, ATTACK_BELOW, DOUBTFUL, INFRARED, MIN_LIVE, NO_MODEL, REAL, TOO_CLOSE, Liveness, Proof
from tests.helpers import FakeFace, FakeLiveness

FRAME = np.zeros((480, 640, 3), np.uint8)
FACE, CLOSE = FakeFace(100, 100, 120), FakeFace(100, 100, 480 / 1.7)


class CheckTest(unittest.TestCase):
    def setUp(self):
        self.liveness = FakeLiveness()

    def test_answer_by_score(self):
        for score, result in ((1.0, REAL), (MIN_LIVE, REAL), (MIN_LIVE - 0.01, DOUBTFUL), (ATTACK_BELOW, DOUBTFUL),
                              (ATTACK_BELOW - 0.01, ATTACK), (0.0, ATTACK), (None, NO_MODEL)):
            self.liveness.alive = score
            self.assertEqual(self.liveness.check(FRAME, FACE, infrared=False), Proof(result, score))

    def test_where_it_is_not_valid_the_model_does_not_run(self):
        with mock.patch.object(self.liveness, 'score') as score:
            self.assertEqual(self.liveness.check(FRAME, FACE, infrared=True), Proof(INFRARED))
            self.assertEqual(self.liveness.check(FRAME, CLOSE, infrared=False), Proof(TOO_CLOSE))
            self.assertEqual(self.liveness.obstacle(FRAME, FACE, infrared=False), '')
        score.assert_not_called()

    def test_failing_model_is_not_an_approval(self):
        with mock.patch.object(self.liveness, 'score', side_effect=RuntimeError('falhou')), self.assertRaises(RuntimeError):
            self.liveness.check(FRAME, FACE, infrared=False)

    def test_it_knows_nothing_about_who_the_person_is(self):
        code = "import sys, facerec.liveness; print([m for m in sys.modules if m.startswith(('facerec.gallery', 'facerec.engine', 'facerec.vision'))])"
        done = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, check=True)
        self.assertEqual(done.stdout.strip(), '[]')


class ModelTest(unittest.TestCase):
    def setUp(self):
        self.liveness = Liveness()

    def test_loaded_once_in_a_thread(self):
        with mock.patch('uniface.spoofing.MiniFASNet') as model:
            self.assertEqual(self.liveness.check(FRAME, FACE, infrared=False), Proof(NO_MODEL))
            self.liveness._loading.join(5)
            for real, expected in ((True, Proof(REAL, 0.9)), (False, Proof(ATTACK, 0.0))):  # 90% de certeza de ser falso não é rosto de verdade
                model.return_value.predict.return_value = types.SimpleNamespace(is_real=real, confidence=0.9)
                self.assertEqual(self.liveness.check(FRAME, FACE, infrared=False), expected)
            self.assertEqual(model.call_count, 1)

    def test_model_that_does_not_load_is_tried_again_later(self):
        with mock.patch('uniface.spoofing.MiniFASNet', side_effect=RuntimeError('sem internet')) as model, \
                redirect_stdout(io.StringIO()) as out, mock.patch.object(liveness.time, 'monotonic') as clock:
            for clock.return_value, tries in ((1000.0, 1), (1100.0, 1), (1000.0 + liveness.LIVE_RETRY, 2)):
                self.assertIsNone(self.liveness.score(FRAME, FACE))
                self.liveness._loading.join(5)
                self.assertEqual(model.call_count, tries)
        self.assertIn('carregar a prova de vida', out.getvalue())
