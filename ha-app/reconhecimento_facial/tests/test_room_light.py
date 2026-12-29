"""Em que conjunto a amostra fica: pela luz no rosto da própria pessoa, não pela do ambiente."""

import unittest

from facerec.config import CameraConfig
from facerec.gallery.gallery import FACE_REF_MIN, Identity
from facerec.room_light import RoomLight
from facerec.vision.light import INFRARED, NORMAL, REF_LOW


class SampleNightTest(unittest.TestCase):
    def setUp(self):
        self.light = RoomLight(CameraConfig('Sala', 'x'))
        self.light.seen = NORMAL
        self.ana = Identity('FACE-1', [], 'Ana', face_light={'sala': [100.0] * FACE_REF_MIN})  # rosto dela com boa luz

    def test_face_darker_than_usual_goes_to_low_light(self):
        self.assertEqual(self.light.sample_night(self.ana, 100 * REF_LOW - 1), (True, 'rosto'))
        self.assertEqual(self.light.sample_night(self.ana, 100 * REF_LOW + 1), (False, 'rosto'))

    def test_the_face_decides_even_against_the_room(self):
        self.light.night = True
        self.assertEqual(self.light.sample_night(self.ana, 100.0), (False, 'rosto'))

    def test_without_reference_the_room_decides(self):
        new = Identity('FACE-2', [], 'Bia')
        for night in (True, False):
            self.light.night = night
            for identity, bright in ((new, 100.0), (None, 100.0), (self.ana, None)):
                self.assertEqual(self.light.sample_night(identity, bright), (night, 'ambiente'))

    def test_infrared_is_always_low_light(self):
        self.light.seen = INFRARED
        self.assertEqual(self.light.sample_night(self.ana, 100.0), (True, 'infravermelho'))


if __name__ == '__main__':
    unittest.main()
