"""Falhas que só apareciam no log (ou nem nele): o HA continuava com um valor antigo ou errado."""

import unittest
from unittest import mock

from facerec import room as room_module

from tests import test_analysis_failure as failure
from tests.helpers import FakeFace


class SilentTest(failure.AnalysisFailureTest):
    """O laço de verdade com relógio falso (os testes da classe de base não se repetem aqui)."""

    def command_status(self, topic: str) -> str:
        found = [c.args[1] for c in self.client.publish.call_args_list if c.args[0].endswith(topic)]
        return found[-1] if found else ''


for _name in [n for n in dir(failure.AnalysisFailureTest) if n.startswith('test_')]:
    setattr(SilentTest, _name, None)


class MainStreamTest(SilentTest):
    """Dois streams: sem imagem do principal não dá para saber quem está no cômodo."""

    def setUp(self):
        super().setUp()
        self.sala.camera.detect_source = 'secundario'
        self.main_works = True
        test = self

        class TwoStreams(room_module.Camera):  # a câmera falsa, com o principal que pode não mandar imagem
            def read(self):
                frame, seq = super().read()
                return (frame, seq) if self.source == 'secundario' or test.main_works else (None, 0)

        mock.patch.object(room_module, 'Camera', TwoStreams).start()
        self.sala.close()
        self.sala.main_size = None
        self.sala.engine.refiner = self.detector

    def test_main_that_never_sends_an_image_is_not_an_empty_room(self):
        self.main_works = False
        self.client.publish.reset_mock()
        self.play(60)
        self.assertEqual(self.published('estado')[-1:], ['Sem câmera'])
        self.assertNotIn('Ninguém', self.published('estado'))
        self.assertFalse(self.last('atributos')['camera_conectada'])
        self.main_works = True  # chegou a primeira imagem: volta sozinho
        self.detector.faces = []
        self.play(1)
        self.assertEqual(self.last('estado'), 'Ninguém')

    def test_main_that_stops_with_someone_new_in_the_room(self):
        self.detector.faces = []
        self.play(10)
        self.assertEqual(self.last('estado'), 'Ninguém')
        self.main_works = False
        self.detector.faces = [FakeFace(100, 100)]  # alguém chega e não há como reconhecer
        self.play(room_module.MAIN_MISSING + 1)
        self.assertEqual(self.last('estado'), 'Sem câmera')
        self.main_works = True
        self.play(2)
        self.assertNotEqual(self.last('estado'), 'Sem câmera')

    def test_short_gap_of_the_main_changes_nothing(self):
        self.detector.faces = []
        self.play(10)
        self.client.publish.reset_mock()
        self.main_works = False
        self.play(5)
        self.main_works = True
        self.play(5)
        self.assertEqual(self.published('estado'), [])

    def test_main_closed_to_save_is_not_a_failure(self):
        self.detector.faces = []
        self.play(room_module.DETAIL_IDLE + 60)
        self.assertIsNone(self.sala.video)  # cômodo parado: o principal fechou de propósito
        self.assertEqual(self.last('estado'), 'Ninguém')
        self.client.publish.reset_mock()
        self.main_works = False  # alguém chega e o principal leva alguns segundos para abrir
        self.detector.faces = [FakeFace(100, 100)]
        self.play(5)
        self.assertIsNotNone(self.sala.video)
        self.assertEqual(self.published('estado'), [])


del SilentTest

if __name__ == '__main__':
    unittest.main()
