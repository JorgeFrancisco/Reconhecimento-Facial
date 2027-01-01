"""Modelos (uniface falso), notas de qualidade, vídeos do ambiente e leitura pelo OpenCV."""

import io
import subprocess
import sys
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

from facerec import log as log_module
from facerec import models, render
from facerec import room as room_module
from facerec.config import OPTION_KEYS, CameraConfig, Settings
from facerec.vision import camera, quality

from tests.helpers import RNG, FakeFace
from tests.test_camera import FakeProcess, camera_without_thread


class PatchedTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(mock.patch.stopall)


class ModelsTest(PatchedTest):
    def test_cpu_limit_reaches_every_new_session(self):
        original = models.ort.SessionOptions
        self.addCleanup(setattr, models.ort, 'SessionOptions', original)
        self.addCleanup(cv2.setNumThreads, cv2.getNumThreads())
        models.limit_cpu(1)
        options = models.ort.SessionOptions()
        self.assertEqual((options.intra_op_num_threads, options.inter_op_num_threads), (1, 1))
        self.assertEqual(options.get_session_config_entry('session.intra_op.allow_spinning'), '0')

    def test_wide_detector_gets_its_own_anchors(self):
        retina = mock.patch('uniface.RetinaFace').start()
        square = models.load_detector(320, model='retinaface')
        self.assertEqual(retina.call_args.kwargs['input_size'], (320, 320))
        self.assertIsInstance(square._priors, mock.Mock)  # quadrado: as da biblioteca
        wide = models.load_detector(640, models.WIDE, 'retinaface')
        self.assertEqual(retina.call_args.kwargs['input_size'], (640, 384))
        self.assertEqual(wide._priors.shape, (2 * (80 * 48 + 40 * 24 + 20 * 12), 4))

    def test_scrfd_is_the_default_and_speaks_the_scale_of_the_app(self):
        scrfd, retina = mock.patch('uniface.SCRFD').start(), mock.patch('uniface.RetinaFace').start()
        detector = models.load_detector(640, models.WIDE)
        self.assertEqual(scrfd.call_args.kwargs['input_size'], (640, 384))
        self.assertAlmostEqual(scrfd.call_args.kwargs['confidence_threshold'], 0.358)
        raw = (0.358, 0.398, 0.42, 0.442, 0.492, 1.0)
        scrfd.return_value.detect.return_value = [FakeFace(0, 0, confidence=c) for c in raw]
        faces = detector.detect(None)
        np.testing.assert_allclose([f.confidence for f in faces], [0.6, 0.7, 0.75, 0.8, 0.9, 1.0])
        retina.assert_not_called()

    def test_scale_only_grows(self):
        for side in models.SCRFD_SCALE:
            self.assertTrue(np.all(np.diff(side) > 0))

    def test_without_the_new_model_the_previous_one_is_used(self):
        mock.patch('uniface.SCRFD', side_effect=RuntimeError('sem internet')).start()
        retina = mock.patch('uniface.RetinaFace').start()
        with redirect_stdout(io.StringIO()) as out, mock.patch.dict(log_module._reported, clear=True):
            self.assertIs(models.load_detector(320), retina.return_value)
        self.assertIn('usando o RetinaFace', out.getvalue())

    def test_option_reaches_the_settings(self):
        self.assertEqual((Settings().detector, Settings.from_options({'detector': 'retinaface'}).detector),
                         ('scrfd', 'retinaface'))
        self.assertIn('detector', OPTION_KEYS)
        config = (Path(models.__file__).parent.parent / 'config.yaml').read_text(encoding='utf-8')
        self.assertIn(f'  detector: list({"|".join(models.DETECTORS)})\n', config)
        self.assertIn(f'  detector: {Settings().detector}\n', config)

    def test_recognizer_and_mesh(self):
        arcface, mesh = mock.patch('uniface.ArcFace').start(), mock.patch('uniface.FaceMesh').start()
        self.assertIs(models.load_recognizer(), arcface.return_value)
        mesher, draw = models.load_mesher()
        self.assertIs(mesher, mesh.return_value)
        self.assertTrue(callable(draw))


def eye_points(iris: float, angle: float = 0.0) -> np.ndarray:
    """Pontos da malha com a íris nessa altura (em larguras do olho) e a cabeça girada nesse ângulo."""
    points = np.zeros((478, 2))
    for (start, end, center), (a, b) in zip(quality.EYES, ((100, 140), (200, 240)), strict=True):
        points[start], points[end], points[center] = (a, 100), (b, 100), ((a + b) / 2, 100 + 40 * iris)
    c, s = np.cos(np.radians(angle)), np.sin(np.radians(angle))
    return points @ np.array([[c, s], [-s, c]])


class QualityTest(PatchedTest):
    def setUp(self):
        super().setUp()
        noise = RNG.normal(150, 45, (480, 640, 1)).clip(60, 235)
        self.good = np.repeat(noise, 3, axis=2).astype(np.uint8)  # luz boa, nítida, com contraste
        self.face = FakeFace(100, 100, 200)
        self.pose = types.SimpleNamespace(pitch=-5.0, yaw=0.0)
        self.state = types.SimpleNamespace(left_eye_open=1.0, right_eye_open=1.0, sunglasses=0.0, mask=0.0)
        self.score = types.SimpleNamespace(score=0.8)
        self.head = mock.patch('uniface.HeadPose').start()
        self.head.return_value.estimate.return_value = self.pose
        mock.patch('uniface.EDifFIQA').start().return_value.predict.return_value = self.score
        mock.patch('uniface.FaceAttribNet').start().return_value.predict.return_value = self.state
        self.points = eye_points(-0.06)
        self.mesh = mock.patch('uniface.FaceMesh').start()
        self.mesh.return_value.get_landmarks.side_effect = lambda *_: self.points
        self.models = quality.QualityModels()

    def photo(self, current=0.0):
        return self.models.photo_score(self.good, self.face, current)[0]

    def test_confirmation_models(self):
        """Ângulo, prova de vida e criança, usados só pela pessoa confirmada."""
        self.assertEqual(self.models.angles(self.good, self.face), (-5.0, 0.0))
        spoofer = mock.patch('uniface.spoofing.MiniFASNet').start()
        self.assertIsNone(self.models.live(self.good, self.face))  # carrega numa thread
        self.models._spoofer_loading.join(5)
        for real, expected in ((True, 0.9), (False, 0.0)):  # 90% de certeza de ser falso não é rosto de verdade
            spoofer.return_value.predict.return_value = types.SimpleNamespace(is_real=real, confidence=0.9)
            self.assertEqual(self.models.live(self.good, self.face), expected)
        age = mock.patch('uniface.FairFace').start()
        for group, child in (('0-2', True), ('3-9', True), ('10-19', False), ('30-39', False)):
            age.return_value.predict.return_value = types.SimpleNamespace(age_group=group)
            self.assertEqual(self.models.is_child(self.good, self.face), child)
        self.assertEqual((spoofer.call_count, age.call_count), (1, 1))  # carregados uma vez só

    def test_liveness_that_does_not_load_is_tried_again_later(self):
        spoofer = mock.patch('uniface.spoofing.MiniFASNet', side_effect=RuntimeError('sem internet')).start()
        with redirect_stdout(io.StringIO()) as out, mock.patch.object(quality.time, 'monotonic') as clock:
            for clock.return_value, tries in ((1000.0, 1), (1100.0, 1), (1000.0 + quality.LIVE_RETRY, 2)):
                self.assertIsNone(self.models.live(self.good, self.face))
                self.models._spoofer_loading.join(5)
                self.assertEqual(spoofer.call_count, tries)
        self.assertIn('carregar a prova de vida', out.getvalue())

    def test_each_defect_of_the_image_lowers_the_score(self):
        good = quality.face_score(self.good, self.face)
        self.assertGreater(good, quality.GOOD_PHOTO_SCORE)
        for name, frame in (('borrada', cv2.GaussianBlur(self.good, (31, 31), 0)), ('escura', self.good // 6),
                            ('estourada', np.full_like(self.good, 255))):
            with self.subTest(name):
                self.assertLess(quality.face_score(frame, self.face), good / 3)
        self.assertLess(quality.face_score(self.good, FakeFace(100, 100, 200, frontal=False)), good / 3)
        self.assertLess(quality.face_score(self.good, FakeFace(100, 100, 30)), good)
        self.assertEqual(quality.face_score(self.good, FakeFace(5000, 5000)), 0.0)

    def test_each_defect_of_the_person_lowers_the_photo_score(self):
        good = self.photo()
        for target, attr, value in ((self.pose, 'yaw', 50.0), (self.pose, 'pitch', 40.0), (self.score, 'score', 0.3),
                                    (self.state, 'left_eye_open', 0.1), (self.state, 'sunglasses', 0.9),
                                    (self.state, 'mask', 0.9)):
            with self.subTest(attr), mock.patch.object(target, attr, value):
                self.assertLess(self.photo(), good / 3)
        self.assertEqual(quality.gaze_factor(None, self.good, FakeFace(5000, 5000)), (0.0, 0.0, 0.0))

    def test_looking_down_with_the_head_straight_ruins_the_photo(self):
        good = self.photo()
        self.assertGreater(good, quality.GOOD_PHOTO_SCORE)
        self.points = eye_points(0.02)
        score, text = self.models.photo_score(self.good, self.face, 0.0)
        self.assertAlmostEqual(score, good * quality.LOOKING_DOWN, places=3)
        self.assertLess(score, quality.MIN_PHOTO_SCORE)
        self.assertIn('olhar 10%', text)

    def test_iris_height_follows_the_head_tilt_in_both_eyes(self):
        for iris in (-0.06, 0.0, 0.05):
            for angle in (-40, 0, 40):
                self.assertAlmostEqual(quality.iris_height(eye_points(iris, angle)), iris, places=6)
        self.assertEqual([quality.looking_factor(h) for h in (-0.2, quality.IRIS_AHEAD, quality.IRIS_DOWN, 0.3)],
                         [1.0, 1.0, quality.LOOKING_DOWN, quality.LOOKING_DOWN])

    def test_extra_models_stop_when_the_photo_cannot_win(self):
        good = self.photo()
        self.head.return_value.estimate.reset_mock()
        self.assertEqual(self.models.photo_score(self.good, self.face, good * 10)[1], '')
        self.head.return_value.estimate.assert_not_called()
        self.pose.yaw = 60.0
        self.assertNotIn('qualidade', self.models.photo_score(self.good, self.face, good / 2)[1])
        self.pose.yaw, self.score.score = 0.0, 0.3
        self.assertNotIn('olhos', self.models.photo_score(self.good, self.face, good / 2)[1])
        self.head.assert_called_once()  # carregado uma vez só
        self.score.score, self.state.left_eye_open = 0.8, 0.1
        self.mesh.reset_mock()
        self.assertNotIn('olhar', self.models.photo_score(self.good, self.face, good / 2)[1])
        self.mesh.return_value.get_landmarks.assert_not_called()

    def test_only_good_faces_are_learned(self):
        self.assertEqual(self.models.learn_check(self.good, self.face), (True, ''))
        for target, attr, value, reason in ((self.state, 'mask', 0.9, 'coberto'), (self.state, 'sunglasses', 0.9, 'escuros'),
                                            (self.score, 'score', 0.2, 'mínimo')):
            with mock.patch.object(target, attr, value):
                ok, why = self.models.learn_check(self.good, self.face)
            self.assertFalse(ok)
            self.assertIn(reason, why)
        self.assertEqual((self.models.covered(self.good, self.face), self.models.face_quality(self.good, self.face)), (0.0, 0.8))

    def test_labels(self):
        self.assertEqual([quality.photo_label(s) for s in (500, quality.MIN_PHOTO_SCORE, 0)], ['boa', 'aceitável', 'ruim'])


class CropTest(unittest.TestCase):
    """O recorte quadrado comum dá o mesmo que as três contas separadas que ele substituiu."""

    def test_same_crop_as_before(self):
        for _ in range(500):
            h, w = (int(v) for v in RNG.integers(100, 1100, 2))
            x1, y1 = RNG.uniform(-100, 1000, 2)
            face = np.array([x1, y1, x1 + RNG.uniform(5, 900), y1 + RNG.uniform(5, 900)], np.float32)
            for factor in (1.6, 1.7):
                side = int(min(max(face[2] - face[0], face[3] - face[1]) * factor, h, w))
                x0 = int(np.clip((face[0] + face[2]) / 2 - side / 2, 0, w - side))
                y0 = int(np.clip((face[1] + face[3]) / 2 - side / 2, 0, h - side))
                self.assertEqual(render.square_crop(face, (h, w, 3), factor), (x0, y0, side))


class VideoStub:
    def __init__(self, source, max_fps=5.0, compact=False):
        self.source, self.connected, self.seq, self.frame_time, self.stopped = source, True, 0, 0.0, False

    def read(self):
        self.seq += 1
        return np.zeros((480, 640, 3), np.uint8), self.seq

    def wait(self, _last, _timeout):
        return self.read()

    def stop(self):
        self.stopped = True

    def ffmpeg_cpu(self):
        return 12.0

    def take_delay(self):
        return 0.5, 2.0


class RoomTest(PatchedTest):
    def setUp(self):
        super().setUp()
        self.logged = []
        mock.patch('facerec.log.log', self.logged.append).start()
        mock.patch.object(room_module, 'Camera', VideoStub).start()
        self.engine = mock.Mock(**{'detail_stuck.return_value': None, 'wants_detail.return_value': True,
                                   'stats_report.return_value': '[Sala] resumo', 'minute_row': {}})
        self.engine.process.return_value = types.SimpleNamespace(detected=True, faces=[], marks=[])

    def room(self, detect='rtsp://sub', **kwargs):
        room = room_module.RoomVideo(CameraConfig('Sala', 'rtsp://main', detect_source=detect), self.engine, 4, **kwargs)
        room.open()
        return room

    def test_main_stream_opens_reopens_and_closes(self):
        room = self.room()
        self.assertIsNone(room.step())  # sem o tamanho do principal
        room.sync_detail()
        first = room.video
        self.assertIsNotNone(room.step())
        self.engine.detail_stuck.return_value = 'recorte sem rosto'
        room.sync_detail()
        self.assertTrue(first.stopped and room.video is not first)
        self.engine.detail_stuck.return_value, self.engine.wants_detail.return_value = None, False
        second = room.video
        room.sync_detail()
        self.assertTrue(second.stopped and room.video is None)
        self.assertEqual(room.live_faces(np.zeros((480, 640, 3)), None, True, (1080, 1920), [])[0].shape[:2], (480, 853))
        room.close()
        self.assertIsNone(room.step())
        room.sync_detail()
        self.assertFalse(room.connected)

    def test_webcam_is_mirrored(self):
        room = self.room(detect='', mirror=True)
        with mock.patch.object(room_module.cv2, 'flip', return_value=np.ones((480, 640, 3))) as flip:
            room.step()
        flip.assert_called_once()
        self.assertEqual(self.engine.process.call_args.args[0].max(), 1)

    def test_waiting_for_an_image(self):
        room = self.room()
        self.assertTrue(room.wait(0.1))
        room.close()
        with mock.patch.object(room_module.time, 'sleep') as sleep:
            self.assertFalse(room.wait(0.1))
        sleep.assert_called_once_with(0.1)

    def test_minute_report(self):
        room, report = self.room(), room_module.MinuteReport()
        room.sync_detail()
        with mock.patch.object(room_module, 'process_cpu_seconds', side_effect=[10.0, 40.0]), \
                mock.patch.object(room_module.time, 'time', side_effect=[0, 0, 60, 60]):
            report.run([room])
            self.logged.clear()
            report.run([room])
        self.assertEqual(self.logged, [
            '[Sala] resumo', '[CPU 1 min, % de um núcleo] App 50%, ffmpeg Sala 12%, ffmpeg Sala secundário 12%',
            '[Atraso do vídeo 1 min] Sala médio 0.5 s, máximo 2.0 s; Sala secundário médio 0.5 s, máximo 2.0 s'])
        room.on = False
        self.logged.clear()
        with mock.patch.object(room_module, 'process_cpu_seconds', return_value=1.0):
            report.run([room])
        self.assertEqual(self.logged, [])


class OpenCvCameraTest(PatchedTest):
    """Webcam e câmera sem ffmpeg: leitura pelo OpenCV."""

    def setUp(self):
        super().setUp()
        self.logged, self.waits = [], []
        mock.patch.object(camera, 'log', self.logged.append).start()
        mock.patch('facerec.log.log', self.logged.append).start()
        mock.patch.object(camera.time, 'sleep', self.waits.append).start()
        mock.patch.object(camera.threading.Thread, 'start').start()

    def test_reconnects_when_the_video_stops(self):
        cam, image = camera.Camera('0'), np.ones((2, 2, 3), np.uint8)
        good = mock.Mock(**{'isOpened.return_value': True})
        good.read.side_effect = [(True, image)] + [(False, None)] * camera.MAX_FAILED_READS

        def last():
            cam.running = False
            return True, image
        ending = mock.Mock(**{'isOpened.return_value': True, 'read.side_effect': last})
        closed = mock.Mock(**{'isOpened.return_value': False})
        with mock.patch.object(camera.cv2, 'VideoCapture', side_effect=[closed, closed, good, ending]):
            cam._loop()
        self.assertEqual(self.waits[:2], [camera.FIRST_RETRY, 2 * camera.FIRST_RETRY])  # espera cada vez mais
        self.assertEqual(sum('Câmera conectada' in line for line in self.logged), 2)
        self.assertTrue(any('Vídeo parou' in line for line in self.logged))
        self.assertEqual((cam.seq, cam.frame, cam.connected), (2, None, False))
        self.assertTrue(good.release.called and closed.release.called)

    def test_network_camera_has_a_time_limit(self):
        with mock.patch.object(camera.shutil, 'which', return_value=None):
            cam = camera.Camera('rtsp://cam/x')
        with mock.patch.object(camera.cv2, 'VideoCapture') as capture:
            self.assertIsNotNone(cam._open())
        self.assertIn(camera.OPEN_TIMEOUT_MS, capture.call_args.args[2])

    def test_waiting_and_stopping(self):
        cam = camera.Camera('0')
        cam.frame, cam.seq = 'imagem', 3
        self.assertEqual(cam.wait(2, 0.01), ('imagem', 3))
        self.assertEqual(cam.wait(3, 0.01), ('imagem', 3))
        cam.stop()
        self.assertFalse(cam.running)


class FfmpegLoopTest(PatchedTest):
    def setUp(self):
        super().setUp()
        self.logged, self.waits = [], []
        mock.patch.object(camera, 'log', self.logged.append).start()
        mock.patch('facerec.log.log', self.logged.append).start()
        mock.patch.object(camera.time, 'sleep', self.waits.append).start()

    def test_video_card_failure_falls_back_step_by_step(self):
        cam = camera_without_thread()
        cam.use_ffmpeg, cam.hardware, cam.scale_driver = True, True, 'i965'
        seen = []

        def run():
            seen.append((cam.hardware, cam.scale_driver))
            if len(seen) < 3:
                return 0, ['Failed to create VAAPI hwaccel device']
            if len(seen) == 3:
                return 0, ['Connection refused']
            cam.running = len(seen) < 5
            return 9, ['fim']
        with mock.patch.object(cam, '_run_ffmpeg', run), \
                mock.patch.object(camera, 'hardware_failed', lambda m: 'VAAPI' in m[0]):
            cam._loop()
        self.assertEqual(seen[:3], [(True, 'i965'), (True, None), (False, None)])
        self.assertEqual(self.waits, [camera.FIRST_RETRY, camera.FIRST_RETRY])
        self.assertTrue(any('indisponível' in line and 'Connection refused' in line for line in self.logged))

    def test_cpu_of_ffmpeg(self):
        cam = camera_without_thread()
        self.assertIsNone(cam.ffmpeg_cpu())
        cam._proc = FakeProcess([], [])
        cam._proc.pid = 7
        with mock.patch.object(camera, 'process_cpu_seconds', side_effect=[1.0, 4.0, None]), \
                mock.patch.object(camera.time, 'time', side_effect=[100.0, 110.0, 120.0]):
            self.assertEqual([cam.ffmpeg_cpu() for _ in range(3)], [None, 30.0, None])

    def test_cpu_of_a_process(self):
        fields = ' '.join(['0'] * 11 + ['150', '50', '0'])
        with mock.patch('builtins.open', mock.mock_open(read_data=f'7 (ff (x) mpeg) {fields}')), \
                mock.patch.object(camera.os, 'sysconf', lambda _n: 100, create=True):
            self.assertEqual(camera.process_cpu_seconds(7), 2.0)
        with mock.patch('builtins.open', side_effect=FileNotFoundError):
            self.assertIsNone(camera.process_cpu_seconds(7))


class DriversTest(PatchedTest):
    def setUp(self):
        super().setUp()
        camera.video_card_drivers.cache_clear()
        self.addCleanup(camera.video_card_drivers.cache_clear)
        mock.patch.object(camera.os.path, 'exists', return_value=True).start()
        self.which = mock.patch.object(camera.shutil, 'which', return_value='/usr/bin/vainfo').start()

    def test_driver_that_scales_is_found(self):
        full = ('vainfo: Driver version: Intel i965\nVAProfileHEVCMain : VAEntrypointVLD\n'
                'VAProfileH264High : VAEntrypointVLD\nVAProfileNone : VAEntrypointVideoProc\n')
        answers = [types.SimpleNamespace(stdout='', stderr='vaInitialize failed\n'),
                   subprocess.TimeoutExpired('vainfo', 15), types.SimpleNamespace(stdout=full, stderr='')]
        with mock.patch.object(camera.subprocess, 'run', side_effect=answers):
            report = camera.video_card_report()
        self.assertIn('padrão: não abriu (vaInitialize failed)', report[0])
        self.assertIn('timed out', report[1])
        self.assertEqual(report[2], 'i965: Driver version: Intel i965; decodifica HEVC sim, H.264 sim; redimensiona sim')
        self.assertEqual(camera.scaling_driver(), 'i965')

    def test_without_vainfo(self):
        self.which.return_value = None
        self.assertIsNone(camera.scaling_driver())


class LogTest(unittest.TestCase):
    def test_console_without_the_character(self):
        raw = io.BytesIO()
        console = io.TextIOWrapper(raw, encoding='ascii', write_through=True)
        with redirect_stdout(console):
            log_module.log('Ana 🙂')
        self.assertIn(b'Ana ?', raw.getvalue())
        self.assertIsNotNone(sys.stdout)

    def test_same_error_is_written_once_a_minute(self):
        with mock.patch.dict(log_module._reported, clear=True), \
                mock.patch.object(log_module.time, 'monotonic', side_effect=[0.0, 10.0, 70.0]):
            texts = [log_module.error_text('x', ValueError('y')) for _ in range(3)]
        self.assertEqual([t is not None for t in texts], [True, False, True])


if __name__ == '__main__':
    unittest.main()
