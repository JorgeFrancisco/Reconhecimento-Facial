"""Análise que falha: o HA recebe um estado de erro, nunca "Ninguém" (uma automação apagaria a luz)."""

import json
import time
import types
import unittest
from unittest import mock

from adapters.homeassistant import __main__ as app_module
from facerec import engine as engine_module
from facerec import hub as hub_module
from facerec import log as log_module
from facerec import room as room_module

from tests import test_robustness as base
from tests.helpers import FakeFace

ERROR = 'Erro na análise'


class AnalysisFailureTest(base.AppTest):
    """O laço de verdade, com relógio falso, e o que ele publica no broker."""

    def setUp(self):
        super().setUp()
        self.now, self.system = 1000.0, 1_790_000_000.0
        clock = types.SimpleNamespace(
            time=lambda: self.system, monotonic=lambda: self.now, perf_counter=lambda: self.now,
            sleep=lambda _s: None, strftime=time.strftime, localtime=time.localtime)
        for module in (app_module, engine_module, hub_module, room_module):
            mock.patch.object(module, 'time', clock).start()
        self.sala, self.quarto = self.app.rooms
        for room in self.app.rooms:
            room.engine.presence.timeout = 5.0  # o menor que as opções aceitam
        mock.patch.dict(log_module._reported, clear=True).start()  # erros já escritos valem para todos os testes
        self.panel = mock.patch.object(app_module, 'room_panel', wraps=app_module.room_panel).start()
        self.detector.faces = [FakeFace(100, 100)]
        self.play(2)
        self.assertEqual(self.last('estado'), 'Ana')  # controle: antes da falha, tudo normal
        self.client.publish.reset_mock()

    def play(self, seconds: float) -> None:
        """Voltas do laço por `seconds` s, no ritmo de 4 por segundo."""
        turns = [round(seconds * 4)]

        def sleep(_seconds):
            self.now += 0.25
            self.system += 0.25
            turns[0] -= 1
            if turns[0] <= 0:
                raise base.Stop
        app_module.time.sleep = sleep
        with self.assertRaises(base.Stop):
            self.app.run()

    def break_analysis(self, room, error='quadro ruim'):
        patch = mock.patch.object(room.engine, 'process', side_effect=RuntimeError(error))
        patch.start()
        return patch

    def published(self, name: str, room: str = 'sala') -> list:
        topic = f'reconhecimento_facial/{room}/{name}'
        return [c.args[1] for c in self.client.publish.call_args_list if c.args[0] == topic]

    def last(self, name: str, room: str = 'sala'):
        found = self.published(name, room)
        value = found[-1] if found else None
        return json.loads(value or '{}') if name == 'atributos' else value

    def test_isolated_failure_does_not_change_the_state(self):
        failing = self.break_analysis(self.sala)
        self.play(0.5)
        failing.stop()
        self.play(3)
        self.assertEqual(self.published('estado'), [])

    def test_isolated_failure_does_not_empty_the_room(self):
        self.detector.faces = []  # a pessoa virou o rosto: está nos últimos segundos da presença
        self.play(4.25)
        failing = self.break_analysis(self.sala)
        self.play(1.5)
        self.assertNotIn('Ninguém', self.published('estado'))
        failing.stop()
        self.play(5)
        self.assertEqual(self.published('estado'), ['Ninguém'])  # agora sim: a análise viu o ambiente vazio

    def test_lasting_failure_is_never_an_empty_room(self):
        self.break_analysis(self.sala, 'rtsp://admin:segredo@cam/1 quebrou')
        self.play(4.75)  # menos que o menor presence_timeout
        self.assertEqual(self.published('estado'), [ERROR])
        self.play(60)
        self.assertEqual(self.published('estado'), [ERROR])
        attributes = self.last('atributos')
        self.assertIn('RuntimeError', attributes.get('erro') or '')
        self.assertNotIn('segredo', attributes.get('erro'))
        self.assertEqual((attributes['pessoas'], attributes['desconhecidos']), ([], []))
        self.assertTrue(attributes['camera_conectada'] and attributes['reconhecimento_ligado'])

    def test_the_other_entities_agree_with_the_error(self):
        self.sala.entities.marks_on = True
        self.play(2)
        self.assertEqual(self.last('rostos')[:15], '{"quantidade": ')
        self.break_analysis(self.sala)
        self.play(6)
        self.assertEqual((self.last('contagem'), self.last('luz')), (ERROR, ERROR))
        self.assertEqual(json.loads(self.last('rostos')), {'quantidade': 0, 'rostos': []})
        rows, _mesh, empty, _photo = next(c.args for c in reversed(self.panel.call_args_list) if 'Quarto' not in c.args[2])
        self.assertEqual((rows, empty), ([], ERROR))

    def test_message_that_changes_is_published_only_once(self):
        with mock.patch.object(self.sala.engine, 'process', side_effect=[RuntimeError(f'quadro {i}') for i in range(100)]):
            self.play(15)
        self.assertEqual(len(self.published('atributos')), 1)

    def test_broken_detector_is_noticed_in_a_quiet_room(self):
        # com o ambiente quieto, o detector só roda em alguns quadros: os outros não podem contar como análise boa
        self.sala.engine.settings.quiet_interval = 2.5
        self.detector.faces = []
        self.play(20)
        self.sala.engine._quiet = lambda now: True
        self.sala.engine._active_until = 0.0
        self.client.publish.reset_mock()
        with mock.patch.object(self.sala.engine.detector, 'detect', side_effect=RuntimeError('modelo')):
            self.play(10)
        self.assertEqual(self.last('estado'), ERROR)

    def test_state_comes_back_by_itself(self):
        failing = self.break_analysis(self.sala)
        self.play(20)
        failing.stop()
        self.play(2)
        self.assertEqual(self.published('estado'), [ERROR, 'Ana'])
        self.assertIsNone(self.last('atributos').get('erro'))
        self.assertNotEqual((self.last('contagem'), self.last('luz')), (ERROR, ERROR))
        self.assertEqual(self.last('luz'), 'Luminosidade normal')

    def test_time_without_analysis_does_not_count_as_absence(self):
        failing = self.break_analysis(self.sala)
        self.play(60)
        failing.stop()
        self.detector.faces = []  # ao voltar, o rosto não aparece
        self.play(1)
        self.assertEqual(self.last('estado'), 'Ana')
        self.play(6)
        self.assertEqual(self.last('estado'), 'Ninguém')  # tempo normal de presença, contado com a análise boa

    def test_other_camera_goes_on(self):
        self.break_analysis(self.sala)
        self.play(10)
        self.assertEqual(self.published('estado', 'quarto'), [])  # continua "Ana"
        self.assertIn('Ana', self.quarto.engine.presence.seen)
        self.detector.faces = []
        self.play(6)
        self.assertEqual(self.published('estado', 'quarto'), ['Ninguém'])
        self.assertIsNone(self.last('atributos', 'quarto').get('erro'))

    def test_switching_off_and_on_during_the_failure(self):
        failing = self.break_analysis(self.sala)
        self.play(5)
        self.sala.entities.enabled = False
        self.play(1)
        self.assertEqual((self.last('estado'), self.last('luz')), ('Desligado', 'Desligado'))
        self.assertIsNone(self.last('atributos').get('erro'))
        failing.stop()
        self.sala.entities.enabled = True
        self.client.publish.reset_mock()
        self.play(3)
        self.assertEqual(self.last('estado'), 'Ana')
        self.assertNotIn(ERROR, self.published('estado') + self.published('contagem') + self.published('luz'))

    def test_failure_that_goes_on_after_switching_on_again(self):
        self.break_analysis(self.sala)
        self.play(5)
        self.sala.entities.enabled = False
        self.play(1)
        self.sala.entities.enabled = True
        self.client.publish.reset_mock()
        self.play(2)
        self.assertEqual(self.published('estado'), [])  # começa do zero: ainda pode ser uma falha isolada
        self.play(3)
        self.assertEqual(self.published('estado'), [ERROR])

    def test_camera_that_drops_during_the_failure(self):
        self.break_analysis(self.sala)
        self.play(5)
        self.sala.video.connected = False
        self.sala.video.read = lambda: (None, 0)
        self.play(6)
        self.assertEqual(self.last('estado'), 'Sem câmera')
        self.assertEqual((self.last('contagem'), self.last('luz')), ('—', 'Luminosidade normal'))  # o motivo agora é a câmera
        self.assertIsNone(self.last('atributos').get('erro'))

    def test_failures_far_apart_are_not_a_lasting_one(self):
        # um quadro ruim, a câmera cai e, ao voltar, outro quadro ruim
        failing = self.break_analysis(self.sala)
        self.play(0.25)
        self.sala.video.connected, read = False, self.sala.video.read
        self.sala.video.read = lambda: (None, 0)
        self.play(30)
        self.sala.video.connected, self.sala.video.read = True, read
        self.play(0.5)
        self.assertNotIn(ERROR, self.published('estado'))
        failing.stop()

    def test_clock_of_the_system_does_not_matter(self):
        self.break_analysis(self.sala)
        self.play(1)
        self.system -= 3600
        self.play(4)
        self.assertEqual(self.last('estado'), ERROR)


if __name__ == '__main__':
    unittest.main()
