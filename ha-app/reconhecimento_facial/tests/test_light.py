"""Referência de luz de dia: aprendida por câmera, sem limite fixo."""

import unittest

import numpy as np

from facerec.vision.light import REF_DAYS, LightReference, face_light
from tests.helpers import FakeFace


class FaceLightTest(unittest.TestCase):
    def test_light_from_one_side_shows_in_the_sides_measure(self):
        frame = np.zeros((300, 300, 3), np.uint8)
        face = FakeFace(100, 100)  # nariz no meio da caixa (x = 160)
        frame[100:220, 100:160] = 60  # lado escuro
        frame[100:220, 160:220] = 180  # lado iluminado pelo monitor
        bright, sides, contrast = face_light(frame, face)
        self.assertEqual(round(bright), 120)
        self.assertAlmostEqual(sides, 1.0, 2)  # diferença de 120 sobre brilho 120
        self.assertAlmostEqual(contrast, 0.5, 2)

    def test_even_light_has_no_side_difference_whatever_the_skin_tone(self):
        for tone in (60, 200):
            frame = np.full((300, 300, 3), tone, np.uint8)
            _bright, sides, contrast = face_light(frame, FakeFace(100, 100))
            self.assertEqual((sides, contrast), (0.0, 0.0))


class LightReferenceTest(unittest.TestCase):
    def test_needs_enough_minutes_in_a_day(self):
        self.assertIsNone(LightReference({'2026-12-01': [150.0] * 10}).value)

    def test_day_peak_ignores_the_night(self):
        night_and_day = [40.0] * 600 + [150.0] * 300  # 10 h de noite, 5 h de dia
        self.assertEqual(LightReference({'2026-12-01': night_and_day}).value, 150.0)

    def test_two_hours_facing_the_sunny_balcony_do_not_move_the_day_peak(self):
        day = [40.0] * 600 + [180.0] * 600 + [240.0] * 120  # noite, dia e 2 h virada para a varanda
        self.assertEqual(LightReference({'2026-12-01': day}).value, 180.0)

    def test_one_very_sunny_or_cloudy_day_does_not_move_the_reference(self):
        days = {'2026-11-27': [150.0] * 60, '2026-11-28': [155.0] * 60, '2026-11-29': [148.0] * 60,
                '2026-11-30': [230.0] * 60, '2026-12-01': [90.0] * 60}  # sol forte e muito nublado
        self.assertEqual(LightReference(days).value, 150.0)

    def test_keeps_only_the_last_days(self):
        ref = LightReference()
        for day in range(1, 10):
            ref.add_minute(f'2026-11-{day:02d}', 100.0)
        self.assertEqual(len(ref.days), REF_DAYS)
        self.assertIn('2026-11-09', ref.days)
        self.assertTrue(ref.dirty)
