"""Relógio que anda para trás, foto estragada, nomes reservados e textos de tela."""

import dataclasses
import io
import re
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from adapters.homeassistant import mqtt as mqtt_module
from adapters.homeassistant import storage
from facerec.config import Settings
from facerec.enrollment import Candidate
from facerec.gallery import Gallery, GalleryStore, PhotoStore
from facerec.hub import Hub
from facerec.gallery.gallery import WEAK_PROTOTYPES
from facerec.passages import GOOD_UNKNOWN, LOOKALIKE, UNCERTAIN
from facerec.presence import Presence
from facerec.vision import camera as camera_module

from tests.helpers import (
    FakeDetector, FakeFace, FakeQuality, FakeRecognizer, random_person, sample_of, unit, with_similarity,
)

FRAME = np.full((480, 640, 3), (90, 140, 200), np.uint8)
APP = Path(__file__).resolve().parents[1]


class HubTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.gallery = Gallery(GalleryStore(self.dir / 'gallery.json'), PhotoStore(self.dir / 'photos'))
        self.ana = random_person()
        # longe da média (~0,79) para nenhuma sair como repetida: sobrando 1 ou 2, o cadastro seria fraco
        self.gallery.enroll([with_similarity(self.ana, 0.75) for _ in range(8)], 'Ana')
        bia = random_person()
        self.gallery.enroll([with_similarity(bia, 0.75) for _ in range(8)], 'Bia')
        self.detector, self.recognizer = FakeDetector(), FakeRecognizer()
        self.hub = self.new_hub()
        self.engine = self.hub.engines[0]

    def new_hub(self) -> Hub:
        return Hub(Settings(), self.gallery, self.detector, self.recognizer, FakeQuality())

    def visitor(self, name=None):
        """Oferta aberta de um visitante já guardado, ou de uma pessoa nova."""
        person = random_person()
        samples = [sample_of(person) for _ in range(10)]
        identity = self.gallery.enroll(samples) if name is None else None
        self.hub.enrollment.candidate = Candidate(1, 1.0, Presence(20), samples=samples, qualities=[0.6] * 10,
                                                  identity=identity, photo=b'j', photo_score=500.0)
        return identity


class ClockTest(HubTest):
    def test_detection_goes_on_when_the_clock_goes_back(self):
        self.detector.faces = [FakeFace(100, 100)]
        self.recognizer.embeddings = {136: sample_of(self.ana)}
        self.engine.process(FRAME, 10_000.0)
        results = [self.engine.process(FRAME, 6400.0 + n * 0.25) for n in range(20)]
        self.assertTrue(any(r.detected for r in results))
        self.assertIn('Ana', self.engine.presence.seen)
        self.assertLess(self.engine.presence.seen['Ana'], 6500)  # não fica presente por mais uma hora

    def test_running_timers_follow_the_clock(self):
        ana = self.gallery.by_name('Ana')
        self.gallery.photos.write(ana.id, b'j')
        self.hub.tick(10_000.0)
        self.hub.start_guided(ana.id, now=10_000.0)  # 30 s
        self.hub.swap_photo(ana.id, now=10_000.0)  # 120 s
        self.gallery._saved_at = 10_000.0
        self.hub.tick(6400.0)
        self.assertEqual(self.hub.guided.remaining(6400.0), '30 s')
        self.assertEqual(self.hub.photo_swap.remaining(6400.0), '120 s')
        self.assertLessEqual(self.gallery._saved_at, 6400.0)

    def test_image_time_ignores_changes_of_the_system_clock(self):
        # o relógio adianta (NTP depois de ligar) no meio do vídeo: um stream aberto depois ficava fora de
        # sincronia com o que já estava aberto
        lines = ["Output #0, rawvideo, to 'pipe:1':", '  Stream #0:0: Video: rawvideo (BGR[24]), bgr24, 4x2, q=2-31']
        lines += [f'[Parsed_showinfo_4 @ 0x55] n: {n} pts: {n} pts_time:{n * 0.2:g} x' for n in range(2)]
        frame = bytes(range(0, 240, 10))
        proc = types.SimpleNamespace(stderr=io.BytesIO('\n'.join(lines).encode()), kill=lambda: None,
                                     stdout=io.BufferedReader(io.BytesIO(frame * 2)), poll=lambda: 0, wait=lambda: 0)
        with mock.patch.object(camera_module.threading.Thread, 'start'):
            cam = camera_module.Camera('rtsp://cam/x')
        wall = iter([1000.0, 1000.0] + [4600.0] * 50)
        drain = camera_module._FfmpegMessages.drain
        clock = types.SimpleNamespace(time=lambda: next(wall), monotonic=lambda: 50.0, sleep=lambda s: None)
        run = lambda *a, target=None, args=(), **k: types.SimpleNamespace(  # noqa: E731 - lê o stderr na hora
            start=lambda: target(*args) if target.__name__ == drain.__name__ else None)
        with mock.patch.object(camera_module.subprocess, 'Popen', return_value=proc), \
                mock.patch.object(camera_module, 'log'), mock.patch.object(camera_module, 'time', clock), \
                mock.patch.object(camera_module.threading, 'Thread', run):
            cam._run_ffmpeg()
        self.assertLess(cam.take_delay()[1], 1.0)


class PhotoTest(HubTest):
    def test_broken_photo_gives_way_to_a_new_one(self):
        ana = self.gallery.by_name('Ana')
        for broken in (b'', b'pela metade'):
            with self.subTest(broken=broken):
                ana.photo_score = 600.0
                self.gallery.photos.directory.mkdir(exist_ok=True)
                self.gallery.photos.path(ana.id).write_bytes(broken)
                self.new_hub()  # o App abre de novo
                self.assertTrue(self.gallery.save_photo(ana, b'nova', 300.0))

    def test_interrupted_write_keeps_the_previous_photo(self):
        photos = self.gallery.photos
        photos.write('X', b'boa')
        real = Path.write_bytes

        def half(path, data):  # a energia cai no meio da gravação
            real(path, data[:1])
            raise OSError('energia')

        with mock.patch.object(Path, 'write_bytes', half), self.assertRaises(OSError):
            photos.write('X', b'nova')
        self.assertEqual(photos.read('X'), b'boa')


class NamesTest(HubTest):
    def test_reserved_name_cannot_be_enrolled(self):
        for name in ('Desconhecido', 'Desconhecido 2', 'Visitante'):
            with self.subTest(name=name):
                self.visitor('nova')
                self.assertFalse(self.hub.enroll(name))
                self.assertIsNone(self.gallery.by_name(name))

    def test_guided_and_photo_swap_follow_a_merged_visitor(self):
        visitor = self.visitor()
        self.gallery.photos.write(visitor.id, b'j')
        self.hub.start_guided(visitor.id, now=1.0)
        self.hub.swap_photo(visitor.id, now=1.0)
        self.assertTrue(self.hub.enroll('Ana'))  # o visitante era a Ana: o ID dele deixa de existir
        ana = self.gallery.by_name('Ana')
        self.assertIs(self.hub.guided.capture.identity, ana)
        self.assertIs(self.hub.photo_swap.swap.identity, ana)

    def test_password_with_a_slash_never_goes_to_the_log(self):
        self.assertEqual(camera_module.hide_password('rtsp://admin:ab/cd@cam:554/x'), 'rtsp://***@cam:554/x')


class ScreenTextTest(HubTest):
    """Mudar um texto da tela não pode mudar a estatística das passagens."""

    def outcomes(self, emb):
        real = self.engine._classify

        def other_words(*args):
            view, *rest = real(*args)
            return dataclasses.replace(view, title='Outro', detail='outro texto'), *rest

        self.recognizer.embeddings = {136: emb}
        self.detector.faces = [FakeFace(100, 100)]
        with mock.patch.object(self.engine, '_classify', other_words):
            self.engine.process(FRAME, 1000.0)
        return self.engine.tracker.tracks[0].passage

    def test_lookalike(self):
        passage = self.outcomes(with_similarity(self.gallery.by_name('Ana').prototypes[0], 0.45))
        self.assertEqual(dict(passage.outcomes), {LOOKALIKE: 1})

    def test_lookalike_of_a_weak_enrollment_gathers_samples(self):
        ana = self.gallery.by_name('Ana')
        ana.prototypes = ana.prototypes[:WEAK_PROTOTYPES - 1]
        passage = self.outcomes(with_similarity(ana.prototypes[0], 0.45))
        self.assertEqual(dict(passage.outcomes), {GOOD_UNKNOWN: 1})

    def test_uncertain(self):
        ana, bia = (self.gallery.by_name(n).prototypes[0] for n in ('Ana', 'Bia'))
        passage = self.outcomes(unit(ana + bia))
        self.assertEqual(dict(passage.outcomes), {UNCERTAIN: 1})
        self.assertIn(' ou ', next(iter(passage.uncertain)))


class MessagesTest(unittest.TestCase):
    def test_long_status_fits_the_sensor(self):
        pub = object.__new__(mqtt_module.Publisher)
        pub.base, pub.cli, pub._last_enroll_status = 'x', mock.Mock(), ''
        pub.enroll_status('a' * 300)
        pub.edit_status('b' * 300)
        for call in pub.cli.publish.call_args_list:
            self.assertLessEqual(len(call.args[1]), mqtt_module.STATE_MAX)


class RestoreTest(HubTest):
    def test_samples_of_another_model_are_refused(self):
        ana = self.gallery.by_name('Ana')
        ana.night_prototypes, ana.prototypes = ana.prototypes, []  # só amostras de pouca luz
        with mock.patch.object(storage, 'log'):
            try:
                storage._restore_item(self.gallery, {'id': ana.id, 'prototypes': [[1.0, 0.0]]})
            except ValueError:
                pass
        self.gallery.evaluate(self.ana)  # a galeria continua utilizável


class RequirementsTest(unittest.TestCase):
    @unittest.skipUnless((APP / 'Dockerfile').exists() and (APP.parents[1] / 'requirements.txt').exists(), 'fora do repo')
    def test_the_computer_uses_the_same_libraries_as_the_app(self):
        wanted = (APP.parents[1] / 'requirements.txt').read_text(encoding='utf-8').split()
        install = re.search(r'^RUN pip install (.+)$', (APP / 'Dockerfile').read_text(encoding='utf-8'), re.M).group(1)
        for package in install.replace('"', '').split():
            self.assertIn(package, wanted)


del HubTest  # só a base das outras


if __name__ == '__main__':
    unittest.main()
