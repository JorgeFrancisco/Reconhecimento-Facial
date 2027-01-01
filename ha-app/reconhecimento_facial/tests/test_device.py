"""Modelos na placa de vídeo: escolha, conferência e volta ao processador."""

import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from facerec import device
from facerec.database import Database
from facerec.device import CPU, DeviceSession, Devices, find_device, start_on_card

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

    def test_trusting_the_card_never_loads_the_processor(self):
        load = mock.Mock()
        session = DeviceSession(None, 'modelo.onnx', 'GPU.0', FakeCore(1.5), check=False, load=load)
        with mock.patch.object(device, 'RECHECK', 2):
            answers = [float(session.run(['saida'], {'entrada': BLOB})[0][0, 0]) for _ in range(5)]
        self.assertEqual((answers, load.call_count, session.failed), ([1.5] * 5, 0, ''))

    def test_without_a_spare_the_processor_is_loaded_only_when_needed(self):
        load, core = mock.Mock(return_value=self.original), FakeCore()
        session = DeviceSession(None, 'modelo.onnx', 'GPU.0', core, load=load)
        session.run(['saida'], {'entrada': BLOB})
        self.assertEqual((load.call_count, session.original), (1, None))  # conferiu e saiu da memória
        core.error = RuntimeError('driver')
        for _ in range(3):
            self.assertEqual(float(session.run(['saida'], {'entrada': BLOB})[0][0, 0]), 1.0)
        self.assertEqual((load.call_count, session.original), (2, self.original))  # assumiu e ficou

    def test_a_failure_later_also_goes_back(self):
        core = FakeCore()
        session, _found = self.run_with(core)
        core.error = RuntimeError('driver')
        self.assertEqual(float(session.run(['saida'], {'entrada': BLOB})[0][0, 0]), 1.0)
        self.assertIn('driver', session.failed)


    def test_answers_are_checked_again_from_time_to_time(self):
        core = FakeCore()
        with mock.patch.object(device, 'RECHECK', 3):
            session, _found = self.run_with(core, 2)
            core.answer = 1.5
            self.assertEqual(float(session.run(['saida'], {'entrada': BLOB})[0][0, 0]), 1.0)
        self.assertIn('diferente', session.failed)

    def test_two_cameras_never_use_it_together(self):
        inside, most = [], []

        class SlowCore(FakeCore):
            def _fail(self):
                inside.append(1)
                most.append(len(inside))
                threading.Event().wait(0.01)
                inside.pop()

        session = DeviceSession(self.original, 'modelo.onnx', 'GPU.0', SlowCore())
        threads = [threading.Thread(target=session.run, args=(['saida'], {'entrada': BLOB})) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual((max(most), len(most), session.failed), (1, 4, ''))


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


class Model:
    """Reconhecedor que só passa a imagem para a sessão."""

    model_path = 'r.onnx'

    def __init__(self, session):
        self.session = session

    def get_embedding(self, _image):
        return self.session.run(['saida'], {'entrada': BLOB})[0]


class Detector(Model):
    detect = Model.get_embedding


class StartTest(unittest.TestCase):
    def setUp(self):
        self.log = mock.patch.object(device, 'log').start()
        self.addCleanup(mock.patch.stopall)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.database = Database(Path(folder.name) / 'app.db')
        self.original = mock.Mock(**{'run.return_value': [np.ones((1, 4), np.float32)]})
        self.models = [Detector(self.original), Model(self.original)]

    def start(self, core, wanted=True, check=True, spare=True):
        with mock.patch('openvino.Core', return_value=core):
            return start_on_card(wanted, self.models, self.database, check, spare)

    def test_by_default_only_the_card_is_used(self):
        with mock.patch('openvino.Core', return_value=FakeCore()), mock.patch.object(device, 'processor_session') as load:
            devices = start_on_card(True, self.models, self.database)
        self.assertEqual((devices.check, devices.spare, load.call_count, self.original.run.call_count), (False, False, 0, 0))
        self.assertEqual([m.session.original for m in self.models], [None, None])
        self.assertIn('desligada', self.log.call_args.args[0])

    def test_a_broken_card_at_the_start_loads_the_processor(self):
        with mock.patch.object(device, 'processor_session', return_value=self.original) as load:
            self.start(FakeCore(error=RuntimeError('GPU HANG')), check=False, spare=False)
        self.assertEqual([c.args for c in load.call_args_list], [('r.onnx',), ('r.onnx',)])
        self.assertEqual(float(self.models[1].get_embedding(None)[0, 0]), 1.0)

    def test_models_are_ready_and_checked_before_the_cameras(self):
        core = FakeCore()
        self.assertEqual(self.start(core).name, 'GPU.0')
        self.assertEqual((core.compiled, self.original.run.call_count, bool(self.database.get('testing_card'))), (['GPU.0', 'GPU.0'], 2, False))

    def test_off_uses_the_processor_and_forgets_the_failure(self):
        self.database.set(testing_card=True)
        self.assertIsNone(self.start(FakeCore(), wanted=False))
        self.assertEqual((bool(self.database.get('testing_card')), self.models[1].session), (False, self.original))

    def test_the_driver_took_the_app_down_last_time(self):
        self.database.set(testing_card=True)
        core = FakeCore()
        self.assertIsNone(self.start(core))
        self.assertEqual((core.compiled, bool(self.database.get('testing_card'))), ([], True))
        self.assertIn('partida anterior', self.log.call_args.args[0])

    def test_without_a_card_or_with_a_broken_driver(self):
        core = FakeCore()
        core.available_devices = ['CPU']
        self.assertIsNone(self.start(core))
        broken = FakeCore()
        broken.get_property = mock.Mock(side_effect=RuntimeError('driver'))
        self.assertIsNone(self.start(broken))
        self.assertEqual((self.models[0].session, bool(self.database.get('testing_card'))), (self.original, False))


if __name__ == '__main__':
    unittest.main()
