"""Tempo sem imagem não é ausência: só um quadro novo pode dizer que alguém saiu do ambiente."""

import unittest
from unittest import mock

from tests import test_analysis_failure as failure
from tests.helpers import FakeFace


class BlindTest(failure.AnalysisFailureTest):
    """A Ana está no ambiente com o rosto fora de vista quando a imagem falha."""

    def out_of_sight(self, seconds: float, timeout: float = 5.0) -> None:
        self.sala.engine.presence.timeout = timeout
        self.detector.faces = []
        self.play(seconds)
        self.assertEqual(self.published('estado'), [])  # controle: ainda "Ana"

    def states(self) -> list:
        """Os estados desde "Ana", sem repetição (o atributo da câmera também publica o estado de novo)."""
        found = ['Ana']
        found += self.published('estado')
        return [s for i, s in enumerate(found) if i == 0 or s != found[i - 1]]

    def list_text(self) -> str:
        """O que a última lista da Sala mostra sem nenhuma linha."""
        rows, _mesh, empty, _photo = [c.args for c in self.panel.call_args_list if 'Quarto' not in c.args[2]][-1]
        self.assertEqual(rows, [])
        return empty

    def freeze(self, camera):
        """Conectada, mas sempre com a mesma imagem."""
        read, last = camera.read, camera.read()
        camera.read = lambda: last
        return lambda: setattr(camera, 'read', read)

    def drop(self, camera):
        read = camera.read
        camera.connected, camera.read = False, lambda: (None, 0)

        def back():
            camera.connected, camera.read = True, read
        return back

    def seconds_until_empty(self, limit: float = 40.0) -> float:
        """Quanto falta para o sensor mostrar "Ninguém"."""
        start = self.now
        while self.last('estado') != 'Ninguém' and self.now - start < limit:
            self.play(0.25)
        return self.now - start


for _name in [n for n in dir(failure.AnalysisFailureTest) if n.startswith('test_')]:
    setattr(BlindTest, _name, None)  # os testes da classe de base não se repetem aqui


class OneStreamTest(BlindTest):
    def test_frozen_video_is_not_an_empty_room(self):
        for timeout, unseen in ((5.0, 3.0), (5.0, 4.5), (20.0, 10.0), (20.0, 19.5)):
            with self.subTest(timeout=timeout, unseen=unseen):
                self.detector.faces = [FakeFace(100, 100)]
                self.play(1)
                self.client.publish.reset_mock()
                self.out_of_sight(unseen, timeout)
                thaw = self.freeze(self.sala.video)
                self.play(14)
                self.assertEqual(self.published('estado'), [])
                thaw()
                self.assertAlmostEqual(self.seconds_until_empty(), timeout - unseen, delta=0.6)  # só o que faltava

    def test_camera_that_drops_and_comes_back(self):
        self.out_of_sight(1)
        back = self.drop(self.sala.video)
        self.play(30)
        self.assertEqual(self.states(), ['Ana', 'Sem câmera'])
        self.assertFalse(self.last('atributos')['camera_conectada'])
        self.assertEqual(self.last('contagem'), '—')
        back()
        self.play(2)
        self.assertEqual(self.states(), ['Ana', 'Sem câmera', 'Ana'])
        self.play(6)
        self.assertEqual(self.states(), ['Ana', 'Sem câmera', 'Ana', 'Ninguém'])

    def test_who_left_during_the_drop_goes_after_the_timeout(self):
        back = self.drop(self.sala.video)  # vista até o último quadro
        self.play(30)
        self.detector.faces = []
        back()
        self.assertAlmostEqual(self.seconds_until_empty(), 5.0, delta=0.6)

    def test_countdown_stops_with_the_image(self):
        self.out_of_sight(3, timeout=20.0)
        thaw = self.freeze(self.sala.video)
        self.play(0.5)
        before = self.last('contagem')
        self.client.publish.reset_mock()
        self.play(13)
        self.assertEqual(self.published('contagem'), [])
        thaw()
        self.play(3)
        self.assertIn(self.last('contagem'), ('00:13', '00:14', '00:15'))
        self.assertIn(before, ('00:16', '00:17'))

    def test_list_does_not_say_the_room_is_empty(self):
        self.out_of_sight(1)
        back = self.drop(self.sala.video)
        self.play(10)
        self.assertEqual(self.list_text(), 'Sem câmera')
        back()
        self.play(10)
        self.assertNotEqual(self.list_text(), 'Sem câmera')

    def test_drop_with_two_people_does_not_lose_one_at_a_time(self):
        self.sala.engine.presence.mark('Bia', self.system)
        self.sala.engine.presence.seen['Ana'] = self.system - 3
        self.detector.faces = []
        self.play(0.25)
        self.client.publish.reset_mock()
        back = self.drop(self.sala.video)
        self.play(30)
        self.assertNotIn('Bia', self.published('estado'))
        self.assertEqual(self.last('estado'), 'Sem câmera')
        back()
        self.play(0.5)
        self.assertEqual(self.last('estado'), 'Ana e Bia')

    def test_normal_intervals_do_not_stretch_the_presence(self):
        for every in (1, 2, 4, 6):  # um quadro novo a cada tantas voltas de 0,25 s
            with self.subTest(interval=every * 0.25):
                self.detector.faces = [FakeFace(100, 100)]
                self.play(2)
                self.client.publish.reset_mock()
                read, turn, last = self.sala.video.read, [0], [None]

                def slow():
                    if turn[0] % every == 0:  # noqa: B023
                        last[0] = read()  # noqa: B023
                    turn[0] += 1  # noqa: B023
                    return last[0]  # noqa: B023
                self.sala.video.read = slow
                self.detector.faces = []
                took = self.seconds_until_empty()
                self.sala.video.read = read
                self.assertLessEqual(took, 5.0 + 2 * every * 0.25)
                self.assertGreaterEqual(took, 4.5)

    def test_slowest_configured_rate_does_not_stretch_the_presence(self):
        self.sala.fps = 0.5 + 1  # menor fps das opções: o laço olha a câmera a cada 2 s
        read, last = self.sala.video.read, [self.sala.video.read(), self.now]

        def slow():
            if self.now - last[1] >= 2.25:
                last[:] = [read(), self.now]
            return last[0]
        self.sala.video.read = slow
        self.detector.faces = []
        self.assertLessEqual(self.seconds_until_empty(), 5.0 + 2.5)

    def test_frozen_and_then_failing_counts_once(self):
        self.out_of_sight(3, timeout=20.0)
        thaw = self.freeze(self.sala.video)
        self.play(10)
        thaw()
        failing = self.break_analysis(self.sala)
        self.play(8)
        failing.stop()
        self.assertAlmostEqual(self.seconds_until_empty(), 17.0, delta=0.8)

    def test_other_camera_goes_on(self):
        self.out_of_sight(1)
        self.freeze(self.sala.video)
        self.play(10)
        self.assertEqual(self.published('estado', 'quarto'), ['Ninguém'])

    def test_clock_of_the_system_that_jumps_while_frozen(self):
        self.out_of_sight(1)
        thaw = self.freeze(self.sala.video)
        self.play(5)
        self.system -= 3600
        thaw()
        self.assertLessEqual(self.seconds_until_empty(), 5.6)


class TwoStreamsTest(BlindTest):
    def setUp(self):
        super().setUp()
        self.sala.camera.detect_source = 'secundario'
        self.sala.close()
        self.sala.main_size = None
        self.sala.engine.refiner = self.detector
        self.play(3)
        self.assertIn('Ana', self.sala.engine.presence.seen)
        self.assertTrue(self.sala.connected)
        self.client.publish.reset_mock()

    def test_frozen_secondary(self):
        for timeout in (5.0, 20.0):
            with self.subTest(timeout=timeout):
                self.detector.faces = [FakeFace(100, 100)]
                self.play(1)
                self.client.publish.reset_mock()
                self.out_of_sight(3, timeout)
                thaw = self.freeze(self.sala.detect)
                self.play(14)
                self.assertEqual(self.published('estado'), [])
                thaw()
                self.assertAlmostEqual(self.seconds_until_empty(), timeout - 3, delta=0.6)

    def test_both_streams_drop(self):
        self.out_of_sight(1)
        backs = [self.drop(self.sala.detect), self.drop(self.sala.video)]
        self.play(30)
        self.assertEqual(self.states(), ['Ana', 'Sem câmera'])
        for back in backs:
            back()
        self.play(7)
        self.assertEqual(self.states(), ['Ana', 'Sem câmera', 'Ana', 'Ninguém'])

    def test_main_that_drops_or_freezes(self):
        # sem o principal ninguém é reconhecido: o secundário sozinho não prova que a pessoa saiu
        for fault in (self.drop, self.freeze):
            with self.subTest(fault=fault.__name__):
                self.detector.faces = [FakeFace(100, 100)]
                self.play(2)
                self.client.publish.reset_mock()
                self.out_of_sight(1)
                back = fault(self.sala.video)
                self.play(30)
                self.assertNotIn('Ninguém', self.published('estado'))
                back()
                self.play(0.5)
                self.assertNotIn('Ninguém', self.published('estado'))
                self.assertAlmostEqual(self.seconds_until_empty(), 3.5, delta=0.8)

    def test_main_that_drops_at_the_end_of_the_time(self):
        self.out_of_sight(4.5)
        self.drop(self.sala.video)
        self.play(30)
        self.assertNotIn('Ninguém', self.published('estado'))

    def test_main_closed_to_save_does_not_hold_the_presence(self):
        self.detector.faces = []
        with mock.patch.object(self.sala.engine, 'wants_detail', lambda: False):
            self.play(1)
            self.assertIsNone(self.sala.video)
            self.assertLessEqual(self.seconds_until_empty(), 5.0)


if __name__ == '__main__':
    unittest.main()
