"""Falhas que só apareciam no log (ou nem nele): o HA continuava com um valor antigo ou errado."""

import unittest
from unittest import mock

from adapters.homeassistant import __main__ as app_module
from facerec import room as room_module

from tests import test_analysis_failure as failure
from tests.helpers import FakeFace


class SilentTest(failure.AnalysisFailureTest):
    """O laço de verdade com relógio falso (os testes da classe de base não se repetem aqui)."""


for _name in [n for n in dir(failure.AnalysisFailureTest) if n.startswith('test_')]:
    setattr(SilentTest, _name, None)


class MainStreamTest(SilentTest):
    """Dois streams: sem imagem do principal não dá para saber quem está no ambiente."""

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
        self.assertIsNone(self.sala.video)  # ambiente parado: o principal fechou de propósito
        self.assertEqual(self.last('estado'), 'Ninguém')
        self.client.publish.reset_mock()
        self.main_works = False  # alguém chega e o principal leva alguns segundos para abrir
        self.detector.faces = [FakeFace(100, 100)]
        self.play(5)
        self.assertIsNotNone(self.sala.video)
        self.assertEqual(self.published('estado'), [])


class ListTest(SilentTest):
    """A lista com problema não pode segurar o estado do ambiente."""

    def test_state_goes_on_when_the_list_fails(self):
        mock.patch.object(self.app, '_list_rows', side_effect=RuntimeError('desenho')).start()
        self.detector.faces = []
        self.play(8)
        self.assertEqual((self.last('estado'), self.last('estado', 'quarto')), ('Ninguém', 'Ninguém'))
        self.assertTrue(any('RuntimeError: desenho' in line for line in self.logged))

    def test_mesh_that_does_not_load_keeps_state_and_list(self):
        loader = mock.patch.object(app_module, 'load_mesher', side_effect=OSError('modelo')).start()
        self.detector.faces = []
        self.play(8)
        self.sala.entities.mesh_on = True
        mock.patch.object(self.app.panel, 'watching', return_value=True).start()
        self.detector.faces = [FakeFace(100, 100)]
        self.play(10)
        self.assertEqual(self.last('estado'), 'Ana')
        self.assertEqual([c['name'] for c in self.sala.entities.listed.cards], ['Ana'])
        self.assertTrue(any('ERRO em malha do ambiente Sala: OSError' in line for line in self.logged))
        self.assertEqual(loader.call_count, 1)  # carregar é lento: não tenta de novo a cada volta
        self.play(app_module.MESH_RETRY)
        self.assertEqual(loader.call_count, 2)


class ReopenTest(SilentTest):
    def test_video_that_fails_to_open_is_tried_again(self):
        self.sala.entities.enabled = False
        self.play(1)
        self.assertEqual(self.last('estado'), 'Desligado')
        self.sala.entities.enabled = True
        with mock.patch.object(room_module, 'Camera', side_effect=RuntimeError("can't start new thread")) as camera:
            self.play(4)
            self.assertEqual(self.last('estado'), 'Sem câmera')
            self.assertLessEqual(camera.call_count, 2)  # sem insistir a cada volta
        self.play(app_module.OPEN_RETRY + 1)
        self.assertEqual(self.last('estado'), 'Ana')


del SilentTest

if __name__ == '__main__':
    unittest.main()
