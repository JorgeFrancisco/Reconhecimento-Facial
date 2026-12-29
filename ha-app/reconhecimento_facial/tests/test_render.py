"""Imagens do painel: tamanho da lista de quem está no ambiente."""

import itertools
import unittest

import cv2
import numpy as np

from facerec.render import Row, room_panel


class RoomPanelTest(unittest.TestCase):
    @staticmethod
    def size(rows, mesh_on, photo_on):
        jpeg = room_panel(rows, mesh_on, 'Sala vazia', photo_on)
        return cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR).shape

    def test_empty_room_has_the_size_of_one_person(self):
        for mesh_on, photo_on in itertools.product((False, True), repeat=2):
            with self.subTest(mesh_on=mesh_on, photo_on=photo_on):
                self.assertEqual(self.size([], mesh_on, photo_on), self.size([Row('Ana', 'FACE-1')], mesh_on, photo_on))


if __name__ == '__main__':
    unittest.main()
