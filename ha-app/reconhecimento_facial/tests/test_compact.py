"""Imagem compacta (nv12) convertida para BGR só onde é usada."""

import unittest

import numpy as np

from facerec.room import RoomVideo
from facerec.vision.compact import CompactImage, around_face, crop_of, whole


def compact(width=320, height=180, **options) -> CompactImage:
    data = np.random.default_rng(3).integers(16, 236, CompactImage.size(width, height), np.uint8)
    return CompactImage(data.tobytes(), width, height, **options)


def flat(light, u, v, **options) -> list[int]:
    data = bytes([light]) * 16 + bytes([u, v]) * 4
    return CompactImage(data, 4, 4, **options).full()[0, 0].tolist()


class CompactImageTest(unittest.TestCase):
    def test_known_colors(self):
        np.testing.assert_allclose(flat(16, 128, 128), [0, 0, 0], atol=1)
        np.testing.assert_allclose(flat(235, 128, 128), [255, 255, 255], atol=1)
        self.assertEqual(flat(255, 128, 128, full_range=True), [255, 255, 255])
        for space, red in (('smpte170m', (81, 90, 240)), ('bt709', (63, 102, 240))):  # vermelho puro em cada padrão
            np.testing.assert_allclose(flat(*red, space=space), [0, 0, 255], atol=3)

    def test_infrared_stays_gray(self):
        for full_range in (False, True):
            for space in ('bt709', 'smpte170m', 'unknown'):
                for light in range(16, 236):
                    pixel = flat(light, 128, 128, full_range=full_range, space=space)
                    self.assertLessEqual(max(pixel) - min(pixel), 1)

    def test_any_crop_is_the_same_as_in_the_full_image(self):
        image = compact()
        full = image.full()
        for x1, y1, x2, y2 in ((0, 0, 320, 180), (11, 7, 98, 64), (10, 7, 99, 64), (311, 171, 320, 180), (5, 5, 6, 6)):
            np.testing.assert_array_equal(crop_of(image, x1, y1, x2, y2), full[y1:y2, x1:x2])
            np.testing.assert_array_equal(crop_of(full, x1, y1, x2, y2), full[y1:y2, x1:x2])
        np.testing.assert_array_equal(image.sample(16), full[::16, ::16])
        np.testing.assert_array_equal(image.sample(2), full[::2, ::2])

    def test_around_the_face_has_the_full_coordinates(self):
        image = compact()
        full = image.full()
        part = around_face(image, (100, 80, 120, 100))
        self.assertEqual(part.shape, full.shape)
        np.testing.assert_array_equal(part[20:160, 40:180], full[20:160, 40:180])
        self.assertFalse(part[:, 200:].any())  # longe do rosto nem é convertido
        self.assertIs(around_face(image, (300, 0, 330, 30)), part)  # dois rostos na mesma imagem
        np.testing.assert_array_equal(part[20:160, 40:180], full[20:160, 40:180])
        np.testing.assert_array_equal(part[0:100, 220:320], full[0:100, 220:320])
        self.assertIs(around_face(full, (0, 0, 9, 9)), full)

    def test_room_converts_only_when_someone_asks(self):
        room, image = RoomVideo.__new__(RoomVideo), compact()
        room.frame = image
        self.assertIs(room._frame, image)
        np.testing.assert_array_equal(room.frame, image.full())
        self.assertIs(room.frame, room.frame)  # convertida uma vez só
        room.frame = None
        self.assertIsNone(room.frame)
        self.assertIsNone(whole(None))


if __name__ == '__main__':
    unittest.main()
