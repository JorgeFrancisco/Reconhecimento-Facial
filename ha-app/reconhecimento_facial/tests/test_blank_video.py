"""Stream que abre "cego": o ffmpeg entrega imagens no ritmo certo, mas lisas (verdes), e nunca se recupera.

Em uso, 29 de 198 aberturas do principal saíram assim. O App esperava 50 imagens lisas (10 s) e então
aceitava a imagem verde como boa: nenhum rosto era achado nela até o stream fechar.
"""

import io
import threading
import time
import unittest
from unittest import mock

import numpy as np

from facerec.vision import camera as c

from tests.test_camera import OUTPUT_LINE, FakeProcess, camera_without_thread

GREEN = bytes([0, 135, 0] * 8)  # imagem vazia do decodificador (Y, U e V zerados)
DARK = bytes([12, 12, 12] * 8)  # lente tampada: lisa, mas de verdade
SCENE = bytes(range(0, 240, 10))


class BlankVideoTest(unittest.TestCase):
    def setUp(self):
        mock.patch.object(c, 'BLANK_PATIENCE', 0.0, create=True).start()
        self.log = mock.patch.object(c, 'log').start()
        self.cam = camera_without_thread()
        self.cam.hardware, self.cam.scale_driver = False, None
        self.shown = []  # o que o resto do App vê a cada imagem entregue
        self.sleeps = []
        self.addCleanup(mock.patch.stopall)

    def play(self, *connections: list[bytes]) -> int:
        """Cada lista são as imagens de uma conexão; devolve quantas vezes o ffmpeg foi aberto."""
        waiting = [FakeProcess(["Output #0, rawvideo, to 'pipe:1':", OUTPUT_LINE], images) for images in connections]
        opened = []

        def popen(*_args, **_kwargs):
            opened.append(waiting.pop(0))
            return opened[-1]

        real_sleep = time.sleep

        def sleep(seconds):
            if threading.current_thread() is not threading.main_thread():
                return real_sleep(0.01)  # o vigia da câmera, na thread dele
            self.sleeps.append(seconds)
            if not waiting:
                self.cam.running = False
            return None

        notify = self.cam.cond.notify_all

        def delivered():
            self.shown.append(self.cam.frame.copy())
            notify()

        with mock.patch.object(c.subprocess, 'Popen', popen), mock.patch.object(c.time, 'sleep', sleep), \
                mock.patch.object(c, 'NO_FRAME_RECONNECT', 1e9), \
                mock.patch.object(self.cam.cond, 'notify_all', delivered, create=True):
            self.cam._ffmpeg_loop()
        return len(opened)

    def image(self, raw: bytes) -> np.ndarray:
        return np.frombuffer(raw, np.uint8).reshape(2, 4, 3)

    def test_green_video_is_reopened_and_never_shown(self):
        self.assertEqual(self.play([GREEN] * 60, [SCENE] * 3), 2)
        self.assertEqual(len(self.shown), 3)
        for frame in self.shown:
            self.assertTrue(np.array_equal(frame, self.image(SCENE)))
        self.assertTrue(any('verde' in str(call) for call in self.log.call_args_list))

    def test_green_is_never_accepted_however_long_it_lasts(self):
        self.play(*[[GREEN] * 60] * 6, [SCENE])
        self.assertEqual(len(self.shown), 1)

    def test_video_that_turns_green_later_is_reopened(self):
        self.play([SCENE] + [GREEN] * 200, [SCENE])
        self.assertTrue(np.array_equal(self.shown[-1], self.image(SCENE)))
        self.assertLess(len(self.shown), 10)  # não passa 200 imagens verdes adiante

    def test_covered_lens_is_accepted_after_a_few_tries(self):
        # imagem lisa de verdade: não pode ficar reabrindo a câmera para sempre
        opened = self.play(*[[DARK] * 60] * 5)
        self.assertLessEqual(opened, 5)
        self.assertTrue(self.shown and np.array_equal(self.shown[-1], self.image(DARK)))

    def test_image_of_a_lost_connection_is_not_reused(self):
        # a câmera caiu: a última imagem ficava valendo por minutos, e quem sentasse no mesmo lugar
        # era reconhecido pelo rosto de quem estava nela
        self.play([SCENE] * 2)
        self.assertIsNone(self.cam.read()[0])

    def test_error_messages_survive_the_lines_of_each_image(self):
        # o ffmpeg do Debian escreve uma linha de cor por imagem: em 5 s ela tomava o lugar dos erros
        messages = c._FfmpegMessages()
        color = '[Parsed_showinfo_4 @ 0x55] color_range:pc color_space:gbr color_primaries:unknown color_trc:unknown'
        messages.drain(io.BytesIO('\n'.join(['[hevc @ 0x55] Could not find ref with POC 12'] + [color] * 60).encode()))
        self.assertEqual(list(messages.tail), ['[hevc @ 0x55] Could not find ref with POC 12'])

    def test_opencv_reader_also_drops_the_image_of_a_lost_connection(self):
        cam = self.cam
        cam.use_ffmpeg = False
        cap = mock.Mock(**{'read.side_effect': [(True, self.image(SCENE))] + [(False, None)] * 200})

        def sleep(seconds):
            if seconds >= 1:
                cam.running = False

        with mock.patch.object(cam, '_open', return_value=cap), mock.patch.object(c.time, 'sleep', sleep):
            cam._loop()
        self.assertEqual(cam.seq, 1)
        self.assertIsNone(cam.read()[0])

    def test_patience_grows_for_cameras_with_rare_key_images(self):
        with mock.patch.object(c, 'BLANK_PATIENCE', 5.0, create=True):
            self.assertEqual([c.blank_patience(n) for n in range(5)], [5.0, 10.0, 20.0, 40.0, 40.0])


if __name__ == '__main__':
    unittest.main()
