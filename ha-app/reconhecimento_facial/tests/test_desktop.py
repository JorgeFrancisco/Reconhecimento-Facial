"""Programa do computador, sem janela, câmera nem modelos de verdade."""

import io
import json
import sys
import tempfile
import time
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

from adapters.desktop import __main__ as desktop
from adapters.desktop import lab as lab_module
from adapters.desktop import overlay, sources
from adapters.homeassistant import __main__ as app_module
from adapters.desktop.sources import Source, WebcamFinder
from facerec import engine as engine_module
from facerec import hub as hub_module
from facerec import room as room_module
from facerec.engine import FaceView
from facerec.gallery import Gallery, PeopleStore
from facerec.gallery.suspects import Strong
from facerec.hub import Hub
from facerec.render import square_crop
from facerec.vision.quality import COVERED, QualityModels

from tests.helpers import FakeDetector, FakeFace, FakeLiveness, FakeQuality, FakeRecognizer, random_person, sample_of

NET = 'rtsp://cam/principal'
SUB = 'rtsp://cam/secundario'
ENTER, ESC, BACKSPACE, NO_KEY = 13, 27, 8, 255


class FakeCamera:
    """Câmera que tem sempre uma imagem nova (640x480) e lembra se foi fechada."""

    opened: list = []

    def __init__(self, source, max_fps=5.0, compact=False):
        self.source, self.max_fps, self.connected, self.status = source, max_fps, True, 'Conectado'
        self.seq, self.frame_time, self.stopped, self.image = 0, 0.0, False, np.full((480, 640, 3), (90, 140, 200), np.uint8)
        self.image[:, :100] = 30  # um lado mais escuro: dá para ver se foi espelhada
        FakeCamera.opened.append(self)

    def read(self):
        self.seq += 1
        return self.image, self.seq

    def wait(self, last_seq, timeout):
        return self.read()

    def stop(self):
        self.stopped = True

    def ffmpeg_cpu(self):
        return None

    take_delay = ffmpeg_cpu


class Clock:
    """Relógio do teste: anda só quando a janela espera uma tecla. `system` também pode voltar."""

    def __init__(self):
        self.now, self.system = 1000.0, 1_790_000_000.0
        self.module = types.SimpleNamespace(
            time=lambda: self.system, monotonic=lambda: self.now, perf_counter=lambda: self.now,
            sleep=self.advance, strftime=time.strftime, localtime=time.localtime)

    def advance(self, seconds):
        self.now += seconds
        self.system += seconds


def face_view(x=100.0, y=100.0, side=120.0, title='Ana', known=True, ident='FACE-AAAA0001', sim=0.8):
    return FaceView(FakeFace(x, y, side), title, 'reconhecido', sim, known, 1, ident)


class DesktopTest(unittest.TestCase):
    """Programa montado com câmera, modelos e janela falsos, numa pasta de dados temporária."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(mock.patch.stopall)
        self.data = Path(self.tmp.name) / 'data'
        FakeCamera.opened = []
        self.clock = Clock()
        for module in (desktop, room_module, engine_module, hub_module):
            mock.patch.object(module, 'time', self.clock.module).start()
        mock.patch.object(room_module, 'Camera', FakeCamera).start()
        mock.patch('facerec.log.log', lambda msg: None).start()
        mock.patch.object(sources, '_webcam_works', lambda i: i == 1).start()
        mock.patch.object(WebcamFinder, 'search', lambda finder, in_use=None: finder._run(in_use)).start()  # sem thread
        self.ana, self.detector, self.recognizer = random_person(), FakeDetector(), FakeRecognizer()
        self.recognizer.embeddings = {100 + 120 * 0.3: self.ana}
        self.load_detector = mock.patch.object(desktop, 'load_detector', side_effect=lambda *a, **k: self.detector).start()
        self.shown, self.keys, self.visible = [], [], True
        self.show = mock.patch.object(cv2, 'imshow', lambda name, img: self.shown.append(img.copy())).start()
        mock.patch.object(cv2, 'waitKey', self.wait_key).start()
        mock.patch.object(cv2, 'getWindowProperty', lambda *a: 1.0 if self.visible else 0.0).start()
        self.destroyed = mock.patch.object(cv2, 'destroyAllWindows').start()

    def wait_key(self, ms):
        self.clock.advance(ms / 1000)
        return self.keys.pop(0) if self.keys else ord('q')

    def args(self, *argv):
        with mock.patch.object(sys, 'argv', ['app.py', '--data', str(self.data), *argv]):
            return desktop.parse_args()

    def app(self, *argv, source=Source('Webcam 0', '0')) -> desktop.DesktopApp:
        args = self.args(*argv)
        settings = desktop.load_settings(args, source)
        store = PeopleStore(self.data / 'gallery.json')
        gallery = Gallery(store, store.photos)
        gallery.enroll([sample_of(self.ana) for _ in range(8)], 'Ana')
        cache = {}
        detector, refiner = desktop.load_detectors(settings, source, cache)
        hub = Hub(settings, gallery, detector, self.recognizer, FakeQuality(), FakeLiveness(), refiner=refiner)
        return desktop.DesktopApp(args, settings, hub, cache, source)

    def type(self, app, *keys, views=()):
        for key in keys:
            self.assertTrue(app.handle_key(ord(key) if isinstance(key, str) else key, list(views)))


class SettingsTest(DesktopTest):
    def test_webcam_uses_the_small_square_detector(self):
        settings = desktop.load_settings(self.args(), Source('Webcam 0', '0'))
        self.assertEqual(settings.detector_size, 320)
        desktop.load_detectors(settings, Source('Webcam 0', '0'), {})
        self.load_detector.assert_called_once_with(320, 1.0, 'scrfd')

    def test_app_options_are_used_and_the_command_line_wins(self):
        self.data.mkdir()
        (self.data / 'options.json').write_text(json.dumps(
            {'threshold': 0.41, 'margin': 0.09, 'detector_size': 640, 'cameras': [{'room': 'Sala', 'source': 'x'}]}))
        source = Source('Sala', NET, SUB)
        settings = desktop.load_settings(self.args('--threshold', '0.6', '--threads', '3', '--detector', 'retinaface'), source)
        self.assertEqual((settings.threshold, settings.margin, settings.threads), (0.6, 0.09, 3))
        self.assertEqual((settings.detector_size, settings.detector), (640, 'retinaface'))
        self.assertEqual([(c.source, c.detect_source) for c in settings.cameras], [(NET, SUB)])  # não as do HA

    def test_two_streams_load_the_crop_detector_only_once(self):
        source, cache = Source('Sala', NET, SUB), {}
        settings = desktop.load_settings(self.args(), source)
        self.assertIsNotNone(desktop.load_detectors(settings, source, cache)[1])
        desktop.load_detectors(settings, source, cache)
        self.assertEqual(self.load_detector.call_count, 2)  # o do quadro e o do recorte
        self.assertIsNone(desktop.load_detectors(settings, Source('Sala', NET), cache)[1])


class EventLogTest(DesktopTest):
    def lines(self):
        return (self.data / 'eventos.csv').read_text(encoding='utf-8').splitlines()

    def test_one_line_per_second_and_quoted_names(self):
        events = desktop.EventLog(self.data)
        events.log(face_view(title='Ana; "a" mesma'))
        events.log(face_view())  # menos de 1 s depois
        self.clock.advance(1.5)
        events.log(face_view())
        self.assertEqual(len(self.lines()), 3)
        self.assertIn('"Ana; ""a"" mesma";reconhecido;0.800;0.95;120', self.lines()[1])
        desktop.EventLog(self.data)  # abre de novo: o cabeçalho não se repete
        self.assertEqual(sum('horario' in line for line in self.lines()), 1)

    def test_goes_on_when_the_clock_goes_back(self):
        events = desktop.EventLog(self.data)
        events.log(face_view())
        self.clock.advance(5)
        self.clock.system -= 3600
        events.log(face_view())
        self.assertEqual(len(self.lines()), 3)


class MainTest(DesktopTest):
    def main(self, *argv) -> str:
        out = io.StringIO()
        with mock.patch.object(sys, 'argv', ['app.py', '--data', str(self.data), *argv]), redirect_stdout(out), \
                mock.patch.object(desktop, 'limit_cpu'), \
                mock.patch.object(desktop, 'load_recognizer', lambda: self.recognizer), \
                mock.patch.object(desktop, 'QualityModels', FakeQuality), mock.patch.object(desktop, 'Liveness', FakeLiveness):
            desktop.main()
        return out.getvalue()

    def saved_gallery(self) -> Gallery:
        store = PeopleStore(self.data / 'gallery.json')
        return Gallery(store, store.photos)

    def enroll(self) -> str:
        gallery = self.saved_gallery()
        ident = gallery.enroll([sample_of(self.ana) for _ in range(8)], 'Ana').id
        gallery.save(force=True)
        return ident

    def test_snapshot_recognizes_and_saves_the_window(self):
        self.enroll()
        self.detector.faces = [FakeFace(100, 100)]
        path = self.data / 'teste' / 'janela.png'
        self.keys = [NO_KEY] * 5000
        out = self.main('--snapshot', str(path), '--video', '--face')
        self.assertIn("rostos: ['Ana']", out)
        self.assertEqual(cv2.imread(str(path)).shape, (480, 640 + 480 + 480, 3))
        self.assertEqual(self.shown, [])  # sem abrir janela
        self.assertFalse((self.data / 'eventos.csv').exists())

    def test_rename_and_delete_from_the_command_line(self):
        ident = self.enroll()
        self.main('--rename', ident, 'Bia')
        self.assertEqual([i.name for i in self.saved_gallery().identities], ['Bia'])
        self.main('--delete', ident)
        self.assertEqual(self.saved_gallery().identities, [])
        self.assertEqual(FakeCamera.opened, [])

    def test_suspects_only_reads_the_gallery(self):
        self.enroll()
        before = [i.to_dict() for i in self.saved_gallery().identities]
        self.main('--suspects')
        self.assertEqual([i.to_dict() for i in self.saved_gallery().identities], before)
        self.assertEqual(FakeCamera.opened, [])

    def test_different_people_from_the_command_line(self):
        ident = self.enroll()
        with self.assertRaises(SystemExit):
            self.main('--different', ident, ident)
        gallery = self.saved_gallery()
        other = gallery.enroll([random_person() for _ in range(3)], 'Bia')
        gallery.save(force=True)
        self.main('--different', ident, other.id)
        self.assertEqual(self.saved_gallery().quarantine.different, [sorted([ident, other.id])])
        self.main('--undo-different', ident, other.id)
        self.assertEqual(self.saved_gallery().quarantine.different, [])

    def test_restore_from_the_command_line(self):
        ident = self.enroll()
        gallery = self.saved_gallery()
        before = [i.to_dict() for i in gallery.identities]
        gallery.suspend([(ident, False, gallery.identities[0].prototypes[0], Strong('', 'Bia', ('teste',)))])
        code = gallery.quarantine.samples[0].code
        self.main('--restore', 'nenhuma')
        self.assertEqual(len(self.saved_gallery().quarantine.samples), 1)
        self.main('--restore', code)
        restored = self.saved_gallery()
        self.assertEqual((restored.quarantine.samples, [i.to_dict() for i in restored.identities]), ([], before))

    def test_camera_by_name(self):
        self.data.mkdir()
        (self.data / 'cameras.txt').write_text(f'Sala={NET} | {SUB}\n', encoding='utf-8')
        self.main('--camera', 'sala')
        self.assertEqual(FakeCamera.opened[0].source, SUB)
        with self.assertRaisesRegex(SystemExit, 'Porão'):
            self.main('--camera', 'Porão')

    def test_second_stream_and_notebook_mode_from_the_command_line(self):
        self.main('--source', NET, '--detect-source', SUB, '--notebook')
        first, notebook, *_ = [c for c in FakeCamera.opened if c.source == SUB]  # reaberto no ritmo do notebook
        self.assertTrue(first.stopped)
        self.assertEqual(notebook.max_fps, desktop.NOTEBOOK_FPS + 1)

    def test_last_camera_is_used_without_source(self):
        sources.save_last_source(self.data, NET)
        self.main()
        self.assertEqual(FakeCamera.opened[0].source, NET)


class LoopTest(DesktopTest):
    def test_q_closes_everything_and_saves(self):
        app = self.app()
        app.run()
        self.assertTrue(all(c.stopped for c in FakeCamera.opened))
        self.destroyed.assert_called_once()
        self.assertEqual(len(app.engine.gallery.store.database.rows('SELECT id FROM people')), 1)
        self.assertTrue((self.data / 'samples.db.bak').exists())

    def test_closing_the_window_ends_the_program(self):
        app = self.app()
        self.visible, self.keys = False, [NO_KEY] * 100
        app.run()
        self.assertGreater(len(self.keys), 90)

    def test_closing_the_window_between_two_analyses_ends_the_program(self):
        app = self.app()
        self.keys = [NO_KEY] * 100
        original = self.wait_key

        def close_soon(ms):
            self.visible = len(self.keys) > 97
            return original(ms)
        with mock.patch.object(cv2, 'waitKey', close_soon):
            app.run()
        self.assertGreater(len(self.keys), 90)

    def test_same_pace_as_the_app_with_the_video_flowing(self):
        app = self.app('--video')
        self.detector.faces = [FakeFace(100, 100)]
        process = mock.patch.object(app.engine, 'process', wraps=app.engine.process).start()
        self.keys = [NO_KEY] * 200  # ~3 s
        app.run()
        self.assertAlmostEqual(process.call_count, 3 * app.settings.fps, delta=2)
        self.assertGreater(len(self.shown), 150)  # entre as análises, o vídeo continua
        self.assertIn('Ana', (self.data / 'eventos.csv').read_text(encoding='utf-8'))

    def test_clock_going_back_does_not_stop_the_analysis(self):
        app = self.app()
        process = mock.patch.object(app.engine, 'process', wraps=app.engine.process).start()
        self.keys = [NO_KEY] * 100
        original = self.wait_key

        def back(ms):
            if len(self.keys) == 80:
                self.clock.system -= 3600
            return original(ms)
        with mock.patch.object(cv2, 'waitKey', back):
            app.run()
        self.assertGreater(process.call_count, 3)

    def test_notebook_mode_analyses_every_image(self):
        app = self.app()
        app.set_mode(1)
        process = mock.patch.object(app.engine, 'process', wraps=app.engine.process).start()
        self.keys = [NO_KEY] * 50
        app.run()
        self.assertEqual(process.call_count, 51)

    def test_waiting_screen_without_any_image(self):
        app = self.app()
        app.room.video.image, app.room.video.status = None, 'Conectando...'
        self.keys = [NO_KEY] * 30
        app.run()
        self.assertEqual(self.shown[0].shape, (overlay.PANEL, overlay.PANEL * 2, 3))
        app.room.close()
        self.assertFalse(np.array_equal(app.waiting(), self.shown[0]))  # "Câmera fechada" no lugar da situação

    def test_changing_the_camera_waits_for_the_new_one(self):
        self.data.mkdir()
        (self.data / 'cameras.txt').write_text(f'Sala={NET}\n', encoding='utf-8')
        app = self.app()
        self.keys = [ord('c'), ord('3')] + [NO_KEY] * 40  # 1 e 2 são as webcams
        app.run()
        self.assertEqual(app.source.source, NET)
        self.assertTrue(FakeCamera.opened[0].stopped)

    def test_the_old_camera_leaves_the_screen_at_once(self):
        self.data.mkdir()
        (self.data / 'cameras.txt').write_text(f'Sala={NET}\n', encoding='utf-8')
        app = self.app()
        original = room_module.Camera

        def without_image(source, max_fps, compact=False):
            camera = original(source, max_fps)
            camera.image, camera.status = None, 'Conectando...'
            return camera
        self.keys = [NO_KEY] * 5 + [ord('c'), ord('3')] + [NO_KEY] * 40
        with mock.patch.object(room_module, 'Camera', without_image):
            app.run()
        waiting = (overlay.PANEL, overlay.PANEL * 2, 3)
        self.assertNotEqual(self.shown[2].shape, waiting)  # controle: a primeira câmera aparecia
        self.assertEqual(self.shown[-1].shape, waiting)

    def test_suggested_name_fills_the_field(self):
        app = self.app()
        with mock.patch.object(app.hub, 'suggested_name', return_value='Ana'):
            app.run()
        self.assertEqual(app.hub.enroll_name, 'Ana')

    def test_renaming_with_the_keyboard_while_it_runs(self):
        app = self.app()
        self.detector.faces = [FakeFace(100, 100)]
        self.keys = [NO_KEY] * 40 + [ord('n')] + [BACKSPACE] * 3 + [ord(c) for c in 'Bia'] + [ENTER]
        app.run()
        self.assertEqual([i.name for i in app.engine.gallery.identities], ['Bia'])


class KeysTest(DesktopTest):
    def test_quit(self):
        app = self.app()
        self.assertFalse(app.handle_key(ord('q'), []))
        self.assertFalse(app.handle_key(ESC, []))
        self.assertTrue(app.handle_key(NO_KEY, []))

    def test_each_panel_has_its_key(self):
        app = self.app()
        for key, attr in (('v', 'show_video'), ('b', 'show_covered'), ('1', 'show_face'), ('2', 'show_mesh')):
            with self.subTest(key=key):
                self.type(app, key)
                self.assertTrue(getattr(app, attr))
                self.type(app, key)
                self.assertFalse(getattr(app, attr))
        self.assertEqual(app.message, 'Rosto coberto: desligado')

    def test_mesh_mode_key_needs_the_mesh(self):
        app = self.app()
        self.type(app, 'm')
        self.assertEqual(app.mesh_mode, 0)
        self.assertIn('ligue a malha com a tecla 2', app.message)
        self.type(app, '2')
        modes = []
        for _ in overlay.MESH_MODES:
            self.type(app, 'm')
            modes.append(app.mesh_mode)
        self.assertEqual(modes, [1, 2, 0])  # deu a volta

    def test_each_extra_model_has_its_key(self):
        app = self.app('--age')
        self.assertTrue(app.lab.enabled['age'])
        for key, option, _ in lab_module.LAB_KEYS:
            before = app.lab.enabled[option]
            self.type(app, key)
            self.assertEqual(app.lab.enabled[option], not before)

    def test_typing_takes_every_key(self):
        app = self.app()
        app.hub.enrollment.candidate = types.SimpleNamespace()
        self.type(app, 'n')
        self.assertEqual(app.typing['action'], 'enroll')
        self.type(app, 'q', '1', ' ', '-', ';', NO_KEY, 200, 'x', BACKSPACE)  # "q" não sai, "1" não liga painel
        self.assertEqual(app.typing['text'], 'q1 -')
        self.assertFalse(app.show_face)
        self.type(app, *'a' * 50)
        self.assertEqual(len(app.typing['text']), 30)
        self.type(app, ESC)
        self.assertIsNone(app.typing)

    def test_naming_the_new_person(self):
        app = self.app()
        app.hub.enrollment.candidate, app.hub.enroll_name = types.SimpleNamespace(), 'An'
        with mock.patch.object(app.hub, 'enroll') as enroll:
            self.type(app, 'n', 'a', ENTER)
        enroll.assert_called_once_with('Ana')
        self.assertEqual(app.message, app.hub.enrollment.status)

    def test_nothing_to_name(self):
        app = self.app()
        self.type(app, 'n', views=[face_view(known=False, ident=None)])
        self.assertIsNone(app.typing)
        self.assertIn('Nada para nomear', app.message)

    def test_name_of_an_id_that_left_the_gallery(self):
        app = self.app()
        self.type(app, 'n', views=[face_view(ident='FACE-SUMIU000')])
        self.assertEqual(app.typing['text'], '')

    def test_mode_list(self):
        app = self.app()
        canvas = app.waiting()
        self.assertIs(app.draw_picker(canvas), canvas)
        self.type(app, 'r')
        self.assertFalse(np.array_equal(app.draw_picker(canvas), canvas))
        self.type(app, '9')  # não existe: continua aberta
        self.assertTrue(app.mode_picker)
        self.type(app, '2')
        self.assertEqual((app.mode, app.settings.fps, app.settings.idle_interval), (1, desktop.NOTEBOOK_FPS, 0.0))
        self.type(app, 'r', ESC)
        self.assertEqual((app.mode_picker, app.mode), (False, 1))
        self.type(app, 'r', '1')
        self.assertEqual({k: getattr(app.settings, k) for k in app.ha_pace}, app.ha_pace)  # ritmo do HA de volta
        app.set_mode(0)
        self.assertEqual(app.message, 'Já está no modo HA')

    def test_camera_list(self):
        app = self.app()
        self.type(app, 'c')
        self.assertEqual([s.source for s in app.picker], ['0', '1'])  # a aberta e a encontrada
        canvas = app.waiting()
        self.assertFalse(np.array_equal(app.draw_picker(canvas), canvas))
        self.type(app, '7')  # não existe: continua aberta
        self.assertIsNotNone(app.picker)
        self.type(app, ESC)
        self.assertIsNone(app.picker)
        self.type(app, 'c', '1')
        self.assertEqual(app.message, 'Já está na câmera Webcam 0')
        app.finder.searching = True
        self.type(app, 'c')
        app.draw_picker(canvas)
        self.type(app, '2')
        self.assertEqual(sources.last_source(self.data), '1')

    def test_network_camera_gets_its_detector_and_is_not_mirrored(self):
        app = self.app()
        app.switch_camera(Source('Sala', NET, SUB))
        self.assertEqual(app.settings.detector_size, app.det_size)
        self.assertIsNotNone(app.engine.refiner)
        self.assertEqual((app.lab.mirrored, app.room.mirror), (False, False))
        self.assertEqual(app.room.detect.source, SUB)
        app.switch_camera(Source('Webcam 0', '0'))
        self.assertEqual((app.settings.detector_size, app.engine.refiner, app.lab.mirrored), (320, None, True))


class DrawTest(DesktopTest):
    FRAME = np.full((480, 640, 3), 120, np.uint8)

    def draw(self, app, views, marks=(), mark_views=(), video=None):
        return app.draw(self.FRAME, list(views), video, list(marks), list(mark_views), (480, 640))

    def test_only_the_information_panel_by_default(self):
        self.assertEqual(self.draw(self.app(), [face_view()]).shape, (480, 480, 3))

    def test_panels_without_any_face(self):
        app = self.app('--face', '--mesh')
        app.roi_smooth = np.zeros(3)
        self.assertEqual(self.draw(app, []).shape, (480, 3 * 480, 3))
        self.assertIsNone(app.roi_smooth)

    def test_panels_with_the_biggest_face(self):
        app = self.app('--face', '--mesh', '--video', '--covered')
        app.engine.quality.mask = 0.9
        mesher = mock.Mock(**{'predict.return_value': [types.SimpleNamespace(landmarks=np.full((478, 3), 160.0))]})
        draw_mesh = mock.Mock()
        views = [face_view(side=60), face_view(200, 100, 200, title='Bia')]
        with mock.patch.object(desktop, 'load_mesher', return_value=(mesher, draw_mesh)) as load:
            canvas = self.draw(app, views, [v.face for v in views], views, self.FRAME)
            self.draw(app, views, video=self.FRAME)
        load.assert_called_once()
        self.assertIs(mesher.predict.call_args.args[1][0], views[1].face)
        self.assertEqual(canvas.shape, (480, 640 + 3 * 480, 3))
        self.assertEqual(tuple(canvas[470, 640 + 470]), overlay.COVERED_COLOR)  # faixa "rosto coberto"
        events = (self.data / 'eventos.csv').read_text(encoding='utf-8')
        self.assertIn('Bia', events)
        self.assertNotIn('Ana', events)

    def test_extra_models_receive_the_open_panels(self):
        app = self.app('--face')
        with mock.patch.object(app.lab, 'run', return_value=['Idade']) as run:
            self.draw(app, [face_view()])
        self.assertEqual(len(run.call_args.args[2]), 1)

    def test_video_box_has_the_name_of_the_face_under_it(self):
        app = self.app()
        with mock.patch.object(overlay, 'video_panel', wraps=overlay.video_panel) as panel:
            app.video_panel(self.FRAME[::2, ::2], [FakeFace(100, 100), FakeFace(400, 100)], [face_view()], (480, 640))
        (known, name, is_known), (_, other, _) = panel.call_args.args[1]
        self.assertEqual((known, name, is_known, other), ([50, 50, 110, 110], 'Ana', True, ''))

    def test_video_of_each_kind_of_camera(self):
        app = self.app()
        self.assertEqual(app.video_frame((480, 640))[0, -1].tolist(), [30, 30, 30])  # webcam: espelhada
        app.switch_camera(Source('Sala', NET))
        self.assertEqual(app.video_frame((480, 640))[0, 0].tolist(), [30, 30, 30])
        app.switch_camera(Source('Quarto', NET + '2', SUB))
        height, width = app.video_frame((1080, 1920)).shape[:2]
        self.assertAlmostEqual(width / height, 1920 / 1080, places=2)  # na proporção do principal
        app.room.close()
        self.assertIsNone(app.video_frame((480, 640)))


class OverlayTest(unittest.TestCase):
    PRESENCE = types.SimpleNamespace(text='Ana', countdown='00:30')
    KEYS = overlay.BASE_KEYS + overlay.ACTION_KEYS

    def panel(self, views=(), status=overlay.READY, typing=None, message='', lab=(), keys=None, active=None, covered=None):
        return overlay.info_panel('', list(views), self.PRESENCE, status, 3, typing, message, list(lab),
                                  keys or self.KEYS, active or {}, covered)

    def test_each_information_changes_the_panel(self):
        base = self.panel()
        for name, options in {
            'rosto': {'views': [face_view(), face_view(known=False)]}, 'digitando': {'typing': {'prompt': 'Nome', 'text': 'An'}},
            'cadastro': {'status': 'Pessoa nova: digite o nome ' * 8}, 'mensagem': {'message': 'Câmera: Sala'},
            'extras': {'lab': ['Idade: 30']}, 'tecla ligada': {'active': {'video': True}}, 'coberto': {'covered': 0.8},
        }.items():
            with self.subTest(name):
                self.assertFalse(np.array_equal(self.panel(**options), base))
        self.assertTrue(np.array_equal(self.panel(covered=0.2), base))  # descoberto: sem selo

    def test_many_extra_lines_never_cover_the_keys(self):
        keys = self.KEYS * 4  # mais de uma linha de teclas
        top = overlay.PANEL - overlay.key_bar_height(keys) + 8
        few, many = self.panel(keys=keys), self.panel(keys=keys, lab=['MMMM'] * 60)
        self.assertTrue(np.array_equal(few[top:], many[top:]))

    def test_covered_bar_only_when_covered(self):
        for covered, drawn in ((None, False), (0.4, False), (0.7, True)):
            panel = np.zeros((overlay.PANEL, overlay.PANEL, 3), np.uint8)
            overlay.covered_bar(panel, covered)
            self.assertEqual(bool(panel.any()), drawn)

    def test_crop_never_leaves_the_image(self):
        for bbox in ((-50, -50, 100, 100), (600, 400, 700, 500), (0, 0, 2000, 2000)):
            x0, y0, side = square_crop(bbox, (480, 640), 1.7)
            self.assertTrue(x0 >= 0 and y0 >= 0 and x0 + side <= 640 and y0 + side <= 480)


class SourcesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name) / 'data'

    def test_file_is_created_with_an_example_that_is_ignored(self):
        self.assertEqual(sources.network_sources(self.data), [])
        self.assertIn('Nome=principal | secund', (self.data / 'cameras.txt').read_text(encoding='utf-8'))

    def test_lines_of_the_file(self):
        self.data.mkdir()
        (self.data / 'cameras.txt').write_text(
            f'# comentário\n\nsem igual\n=sem nome\nVazia=\nSala = {NET}?a=1 | {SUB}\nQuarto={NET}\n', encoding='utf-8')
        self.assertEqual(sources.network_sources(self.data), [Source('Sala', NET + '?a=1', SUB), Source('Quarto', NET)])
        self.assertEqual(sources.find_source(self.data, NET + '?a=1').detect_source, SUB)
        self.assertEqual(sources.find_source(self.data, '2').name, 'Webcam 2')
        self.assertEqual(sources.find_source(self.data, 'video.mp4').name, 'Câmera')

    def test_current_camera_is_always_in_the_list(self):
        finder = WebcamFinder()
        finder.found = [1]
        self.assertEqual([s.source for s in sources.choices(finder, self.data, '0')], ['0', '1'])
        self.assertEqual([s.source for s in sources.choices(finder, self.data, 'x.mp4')], ['1', 'x.mp4'])

    def test_last_camera(self):
        self.assertIsNone(sources.last_source(self.data))
        sources.save_last_source(self.data, NET)
        self.assertEqual(sources.last_source(self.data), NET)

    def test_only_webcams_that_give_an_image_are_found(self):
        opened = []

        def capture(index, _backend):
            opened.append(index)
            return mock.Mock(**{'isOpened.return_value': index != 0,
                                'read.return_value': (index != 2, None if index == 3 else np.zeros((2, 2, 3)))})
        finder = WebcamFinder()
        with mock.patch.object(cv2, 'VideoCapture', capture):
            finder.search(in_use=1)
            end = time.time() + 10
            while finder.searching and time.time() < end:
                time.sleep(0.01)
        self.assertEqual(finder.found, [1, 4])
        self.assertNotIn(1, opened)  # a que está em uso não é aberta de novo

    def test_a_search_in_progress_is_not_repeated(self):
        finder = WebcamFinder()
        finder.searching = True
        with mock.patch.object(sources.threading, 'Thread') as thread:
            finder.search()
        thread.assert_not_called()


class LabTest(unittest.TestCase):
    FRAME = np.full((480, 640, 3), 120, np.uint8)
    FACE = FakeFace(100, 100)

    def setUp(self):
        self.addCleanup(mock.patch.stopall)

    def lab(self, *on) -> lab_module.Lab:
        return lab_module.Lab({option: option in on for _, option, _ in lab_module.LAB_KEYS})

    def run_lab(self, lab, panels=(), mesh=None, face=None):
        return lab.run(self.FRAME, face or self.FACE, list(panels), 50, 50, 2.0, mesh)

    def model(self, name, method, result):
        model = mock.patch(f'uniface.{name}').start()
        getattr(model.return_value, method).return_value = result
        return model

    @staticmethod
    def mesh(left: float, right: float) -> np.ndarray:
        """Malha com a abertura (altura/largura) do olho da esquerda e do da direita da imagem."""
        points = np.zeros((478, 2))
        for idx, x, opening in ((lab_module.EYE_A, 100, left), (lab_module.EYE_B, 200, right)):
            for i, (dx, dy) in zip(idx, ((0, 0), (3, -1), (7, -1), (10, 0), (7, 1), (3, 1))):
                points[i] = (x + dx, 100 + dy * opening * 5)
        return points

    def test_nothing_on_does_nothing(self):
        self.assertEqual(self.run_lab(self.lab()), [])

    def test_gaze(self):
        model = self.model('MobileGaze', 'estimate', types.SimpleNamespace(pitch=np.radians(10), yaw=np.radians(-20)))
        draw = mock.patch('uniface.draw.draw_gaze').start()
        lab, panel = self.lab('gaze'), np.zeros((480, 480, 3), np.uint8)
        self.assertEqual(self.run_lab(lab, [panel]), ['Olhar: +10 vertical, -20 lateral'])
        self.assertEqual(draw.call_args.args[1].tolist(), [100, 100, 340, 340])  # já no painel
        self.run_lab(lab)
        model.assert_called_once()  # carregado uma vez só
        self.assertEqual(self.run_lab(lab, face=FakeFace(5000, 5000)), [])  # fora da imagem

    def state(self, lab, left, right, times=1):
        self.model('FaceAttribNet', 'predict', types.SimpleNamespace(
            left_eye_open=0.9, right_eye_open=0.2, eyeglasses=0.1, sunglasses=0.0, mask=0.0))
        for _ in range(times):
            lines = self.run_lab(lab, mesh=self.mesh(left, right))
        return lines

    def test_eyes_are_named_by_the_side_of_the_person(self):
        lab = self.lab('state')
        self.state(lab, 0.3, 0.3, times=12)
        lines = self.state(lab, 0.05, 0.3)
        self.assertIn('esq aberto 90% | dir fechado 20%', lines[0])
        self.assertIn('esq FECHADO 0.05/0.30 | dir aberto 0.30/0.30', lines[1])
        lab.set_mirrored(False)  # câmera de rede: o olho da esquerda da imagem é o direito da pessoa
        self.state(lab, 0.3, 0.3, times=12)
        lines = self.state(lab, 0.05, 0.3)
        self.assertIn('esq fechado 20% | dir aberto 90%', lines[0])
        self.assertIn('esq aberto 0.30/0.30 | dir FECHADO 0.05/0.30', lines[1])

    def test_closed_eye_needs_a_reference(self):
        self.assertNotIn('FECHADO', self.state(self.lab('state'), 0.3, 0.05)[1])

    def test_eyes_load_the_mesh_when_it_is_off(self):
        self.model('FaceAttribNet', 'predict', types.SimpleNamespace(
            left_eye_open=1, right_eye_open=1, eyeglasses=0, sunglasses=0, mask=0))
        mesher = mock.Mock(**{'predict.return_value': [types.SimpleNamespace(landmarks=self.mesh(0.3, 0.3))]})
        with mock.patch('facerec.models.load_mesher', return_value=(mesher, None)) as load:
            lab = self.lab('state')
            self.run_lab(lab)
            self.assertIn('0.30', self.run_lab(lab)[1])
        load.assert_called_once()
        self.assertEqual(lab_module.eye_opening(np.zeros((478, 2)), lab_module.EYE_A), 0.0)

    def test_points_are_drawn_on_the_panels(self):
        self.model('Landmark106', 'get_landmarks', np.full((106, 2), 100.0))
        self.model('PIPNet', 'get_landmarks', np.full((98, 2), 150.0))
        panel = np.zeros((480, 480, 3), np.uint8)
        self.assertEqual(self.run_lab(self.lab('landmark106', 'pipnet'), [panel]), ['Pontos: 106 (azul) | 98 (rosa)'])
        self.assertEqual((panel[100, 100].tolist(), panel[200, 200].tolist()), ([255, 220, 0], [255, 0, 255]))

    def test_emotion_with_and_without_pytorch(self):
        with mock.patch.dict(sys.modules, {'uniface.attribute.emotion': None}):
            self.assertIn('precisa do PyTorch', self.run_lab(self.lab('emotion'))[0])
        emotion = mock.Mock(**{'return_value.predict.return_value': types.SimpleNamespace(emotion='Happy', confidence=0.8)})
        with mock.patch.dict(sys.modules, {'uniface.attribute.emotion': types.SimpleNamespace(Emotion=emotion)}):
            self.assertEqual(self.run_lab(self.lab('emotion')), ['Emocao: feliz (80%)'])

    def test_age_and_ethnicity(self):
        self.model('AgeGender', 'predict', types.SimpleNamespace(age=31, sex='Female'))
        self.model('FairFace', 'predict', types.SimpleNamespace(age_group='30-39', sex='Male', race='White'))
        self.assertEqual(self.run_lab(self.lab('age', 'fairface')), [
            'Idade (AgeGender): ~31 anos | feminino', 'FairFace: 30-39 anos | masculino', 'FairFace etnia: branco'])


class SameAsTheAppTest(unittest.TestCase):
    def test_the_program_uses_the_same_pieces_as_the_app(self):
        self.assertIs(desktop.QualityModels, QualityModels)
        self.assertIs(overlay.COVERED, COVERED)
        self.assertEqual((desktop.REFINE_SIZE, desktop.WIDE), (app_module.REFINE_SIZE, app_module.WIDE))


if __name__ == '__main__':
    unittest.main()
