"""Modelos na placa de vídeo, no programa do computador: escolha, conferência e volta ao processador."""

import types
import unittest
from unittest import mock

import numpy as np

from adapters.desktop import device
from adapters.desktop.device import CPU, DeviceSession, Devices, find_device

BLOB = np.ones((1, 3, 8, 8), np.float32)


class FakeCore:
    available_devices = ['CPU', 'GPU.0', 'GPU.1', 'NPU']

    def __init__(self, answer=1.0, error=None):
        self.answer, self.error, self.compiled = answer, error, []

    def get_property(self, name, _key):
        return {'GPU.0': 'Intel(R) Graphics', 'GPU.1': 'NVIDIA GeForce'}[name]

    def read_model(self, _path):
        return mock.Mock()

    def compile_model(self, _model, name, _options):
        self.compiled.append(name)
        request = mock.Mock()
        request.infer.side_effect = lambda _feeds: self._fail()
        request.get_tensor.side_effect = lambda _name: types.SimpleNamespace(data=np.full((1, 4), self.answer, np.float32))
        return mock.Mock(create_infer_request=lambda: request)

    def _fail(self):
        if self.error:
            raise self.error


class SessionTest(unittest.TestCase):
    def setUp(self):
        self.log = mock.patch.object(device, 'log').start()
        self.addCleanup(mock.patch.stopall)
        self.original = mock.Mock(**{'run.return_value': [np.ones((1, 4), np.float32)]})

    def run_with(self, core, times=1):
        session = DeviceSession(self.original, 'modelo.onnx', 'GPU.0', core)
        for _ in range(times):
            [found] = session.run(['saida'], {'entrada': BLOB})
        return session, found

    def test_the_processor_only_checks_the_first_answer(self):
        core = FakeCore(1.01)
        session, found = self.run_with(core, 3)
        self.assertAlmostEqual(float(found[0, 0]), 1.01, 5)
        self.assertEqual((self.original.run.call_count, core.compiled, session.failed), (1, ['GPU.0'], ''))

    def test_wrong_answer_or_failure_goes_back_to_the_processor(self):
        for core in (FakeCore(1.5), FakeCore(float('nan')), FakeCore(error=RuntimeError('GPU HANG'))):
            with self.subTest(core.answer):
                session, found = self.run_with(core, 2)
                self.assertEqual(float(found[0, 0]), 1.0)
                self.assertTrue(session.failed)
        self.assertEqual(self.log.call_count, 3)  # avisa uma vez cada, e não tenta de novo

    def test_a_failure_later_also_goes_back(self):
        core = FakeCore()
        session, _found = self.run_with(core)
        core.error = RuntimeError('driver')
        self.assertEqual(float(session.run(['saida'], {'entrada': BLOB})[0][0, 0]), 1.0)
        self.assertIn('driver', session.failed)


class PrecisionTest(unittest.TestCase):
    def test_the_video_card_uses_32_bits(self):
        self.assertEqual(device.options('GPU.0')['INFERENCE_PRECISION_HINT'], 'f32')
        self.assertNotIn('INFERENCE_PRECISION_HINT', device.options('NPU'))

    def test_rounding_in_an_almost_zero_answer_is_not_a_difference(self):
        self.assertLess(device.difference(np.full(3, 0.001), np.full(3, 0.002)), 0.01)


class DevicesTest(unittest.TestCase):
    def setUp(self):
        self.reco = types.SimpleNamespace(session='original', model_path='r.onnx')
        self.inside = types.SimpleNamespace(session='original', _model_path='d.onnx')
        self.models = [types.SimpleNamespace(detector=self.inside), self.reco, object()]

    def test_finds_each_kind(self):
        core = FakeCore()
        self.assertEqual([find_device(c, core) for c in ('gpu', 'nvidia', 'npu')], ['GPU.0', 'GPU.1', 'NPU'])
        core.available_devices = ['CPU']
        self.assertIsNone(find_device('gpu', core))
        self.assertIsNone(find_device('npu', core))

    def test_turns_on_and_off(self):
        devices = Devices()
        devices.core = FakeCore()
        self.assertEqual(devices.toggle(self.models), 'Modelos em: placa de vídeo Intel')
        self.assertEqual((self.reco.session.device, self.inside.session.device), ('GPU.0', 'GPU.0'))
        before = self.reco.session
        devices.place(self.models)
        self.assertIs(self.reco.session, before)  # já estava nela
        self.assertEqual(devices.toggle(self.models), 'Modelos em: processador')
        self.assertEqual((self.reco.session, self.inside.session), ('original', 'original'))

    def test_without_the_device_stays_as_it_is(self):
        devices = Devices('npu')
        devices.core = FakeCore()
        devices.core.available_devices = ['CPU']
        self.assertIn('não tem NPU', devices.toggle(self.models))
        self.assertEqual((devices.choice, self.reco.session), (CPU, 'original'))


if __name__ == '__main__':
    unittest.main()
