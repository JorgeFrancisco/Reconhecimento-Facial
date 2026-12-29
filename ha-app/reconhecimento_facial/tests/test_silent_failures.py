"""Falhas que só apareciam no log (ou nem nele): o HA continuava com um valor antigo ou errado."""

import unittest
from unittest import mock

from adapters.homeassistant import __main__ as app_module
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
        self.panel.side_effect = RuntimeError('desenho')
        self.detector.faces = []
        self.play(8)
        self.assertEqual((self.last('estado'), self.last('estado', 'quarto')), ('Ninguém', 'Ninguém'))
        self.assertTrue(any('RuntimeError: desenho' in line for line in self.logged))

    def test_mesh_that_does_not_load_keeps_state_and_list(self):
        loader = mock.patch.object(app_module, 'load_mesher', side_effect=OSError('modelo')).start()
        self.detector.faces = []
        self.play(8)
        self.sala.entities.mesh_on = True
        self.detector.faces = [FakeFace(100, 100)]
        self.panel.reset_mock()
        self.play(10)
        self.assertEqual(self.last('estado'), 'Ana')
        rows = [c.args[0] for c in self.panel.call_args_list if c.args[1]]  # as listas com a malha ligada
        self.assertEqual([r.name for r in rows[-1]], ['Ana'])
        self.assertTrue(any('ERRO em malha da Sala: OSError' in line for line in self.logged))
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


class ButtonTest(SilentTest):
    """Botão que falha: a resposta aparece no painel, e os outros botões da mesma volta funcionam."""

    def test_every_button_answers(self):
        hub, pub = self.app.hub, self.app.pub
        for flag, owner, method, topic in (
            ('enroll_requested', hub, 'enroll', 'cadastro/status'),
            ('rename_requested', hub, 'rename', 'editar/status'),
            ('photo_reset_requested', hub, 'swap_photo', 'editar/trocar_foto/status'),
            ('photo_stop_requested', hub.photo_swap, 'stop', 'editar/trocar_foto/status'),
            ('photo_cancel_requested', hub, 'cancel_photo_swap', 'editar/trocar_foto/status'),
            ('guided_requested', hub, 'start_guided', 'editar/juntar/status'),
            ('guided_cancel_requested', hub, 'cancel_guided', 'editar/juntar/status'),
            ('guided_stop_requested', hub, 'stop_guided', 'editar/juntar/status'),
        ):
            with self.subTest(button=flag), mock.patch.object(owner, method, side_effect=RuntimeError('disco cheio')):
                self.client.publish.reset_mock()
                setattr(pub, flag, True)
                self.play(1)
                self.assertIn('disco cheio', self.command_status(topic))
                self.assertFalse(getattr(pub, flag))
                self.assertTrue(any('RuntimeError: disco cheio' in line for line in self.logged))  # e a pilha no log

    def test_one_button_failing_does_not_hold_the_next(self):
        self.app.pub.rename_requested = self.app.pub.guided_stop_requested = True
        with mock.patch.object(self.app.hub, 'rename', side_effect=RuntimeError('x')):
            self.app.guarded('comandos', self.app.handle_commands)
        self.assertIn('Nenhum Juntar amostras', self.command_status('editar/juntar/status'))


del SilentTest

if __name__ == '__main__':
    unittest.main()
