"""Leitura do sensor de movimento das câmeras no HA."""

import unittest

from adapters.homeassistant.motion import CameraMotion


class CameraMotionReaderTest(unittest.TestCase):
    def reader(self, states):
        motion = CameraMotion.__new__(CameraMotion)  # sem a linha de fundo
        motion.entities, motion._states, motion._warned = list(states), {e: None for e in states}, set()
        motion._read = states.get
        return motion

    def test_on_off_and_unavailable(self):
        motion = self.reader({'binary_sensor.a': 'on', 'binary_sensor.b': 'off', 'binary_sensor.c': 'unavailable'})
        motion.poll_once()
        self.assertEqual([motion.moving(e) for e in ('binary_sensor.a', 'binary_sensor.b', 'binary_sensor.c')],
                         [True, False, None])
        self.assertIsNone(motion.moving('binary_sensor.outra'))  # câmera sem sensor
