"""Dois streams: detecção no secundário, reconhecimento no recorte do principal."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from facerec.config import Settings
from facerec.gallery import Gallery, GalleryStore, PhotoStore
from facerec.hub import Hub
from facerec.render import face_boxes
from facerec.vision import dual
from facerec.vision.compact import CompactImage

from tests.helpers import FakeDetector, FakeFace, FakeQuality, FakeRecognizer, random_person, sample_of

SUB = np.zeros((480, 640, 3), np.uint8)  # secundário: 640x480 com a imagem 16:9 achatada
SUB[:] = (90, 140, 200)
MAIN = np.zeros((1080, 1920, 3), np.uint8)  # principal
MAIN[:] = (90, 140, 200)


class OffsetDetector:
    """Detector do recorte: devolve o rosto nas coordenadas do recorte que recebeu."""

    def __init__(self, face_in_main=None) -> None:
        self.face_in_main = face_in_main
        self.crops = []
        self.origin = (0, 0)

    def detect(self, crop):
        self.crops.append(crop.shape[:2])
        if self.face_in_main is None:
            return []
        x, y, side = self.face_in_main
        ox, oy = self.origin
        return [FakeFace(x - ox, y - oy, side)]


class HelpersTest(unittest.TestCase):
    def test_sub_is_stretched_to_the_main_proportion(self):
        self.assertEqual(dual.stretch(SUB, 1920 / 1080).shape[:2], (480, 853))
        self.assertIs(dual.stretch(MAIN, 1920 / 1080), MAIN)  # já está na proporção: não copia

    def test_scaled_face_keeps_the_original(self):
        face = FakeFace(100, 100, 50)
        big = dual.scale_face(face, 2.25, 2.25)
        self.assertEqual(list(big.bbox), [225, 225, 337.5, 337.5])
        self.assertAlmostEqual(float(big.landmarks[0][0]), (100 + 15) * 2.25, places=3)
        self.assertEqual(float(face.bbox[0]), 100)  # o rosto do secundário não muda

    def test_refined_face_comes_back_in_main_coordinates(self):
        expected = FakeFace(900, 400, 120)  # caixa do secundário já levada ao principal
        refiner = OffsetDetector((910, 405, 118))  # onde o rosto está de fato no principal
        x1, y1 = 900 - 120, 400 - 120  # o recorte começa uma caixa antes (REFINE_MARGIN = 1)
        refiner.origin = (x1, y1)
        found = dual.refine_face(MAIN, expected, refiner)
        self.assertIsNotNone(found)
        self.assertEqual([round(float(v)) for v in found.bbox], [910, 405, 1028, 523])
        self.assertEqual(refiner.crops, [(360, 360)])  # só o recorte, não a imagem inteira

    def test_face_elsewhere_in_the_crop_is_not_taken(self):
        expected = FakeFace(900, 400, 120)
        refiner = OffsetDetector((1100, 600, 60))  # outro rosto no canto do recorte
        refiner.origin = (780, 280)
        self.assertIsNone(dual.refine_face(MAIN, expected, refiner))

    def test_marks_accept_plain_faces(self):
        self.assertEqual(face_boxes([FakeFace(192, 108, 192)], 1920, 1080), [[10.0, 10.0, 10.0, 17.8]])


class DualEngineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        directory = Path(self.tmp.name)
        self.gallery = Gallery(GalleryStore(directory / 'gallery.json'), PhotoStore(directory / 'photos'))
        self.ana = random_person()
        self.gallery.enroll([sample_of(self.ana) for _ in range(8)], 'Ana')
        self.gallery.enroll([sample_of(random_person()) for _ in range(8)], 'Bia')
        self.detector, self.recognizer = FakeDetector(), FakeRecognizer()
        self.refiner = OffsetDetector()
        settings = Settings(recheck_interval=0.0, steady_interval=0.0)
        settings.cameras[0].detect_source = 'rtsp://cam/sub'
        self.hub = Hub(settings, self.gallery, self.detector, self.recognizer, FakeQuality(), refiner=self.refiner)
        self.engine = self.hub.engines[0]
        self.now = 1000.0

    def tearDown(self):
        self.tmp.cleanup()

    def step(self, synced=True, main=(722, 362, 140)):
        # no secundário esticado (853x480) o rosto está em 320,160 com 64 px; no principal, 720,360 com 144
        self.now += 0.25
        self.detector.faces = [FakeFace(320, 160, 64)]
        self.refiner.face_in_main = main
        self.refiner.origin = (int(720 - 144), int(360 - 144))
        self.recognizer.embeddings = {722 + 140 * 0.3: sample_of(self.ana)}
        return self.engine.process(SUB, self.now, detail=MAIN, detail_synced=synced)

    def test_recognizes_on_the_main_stream(self):
        result = self.step()
        self.assertEqual(result.faces[0].title, 'Ana')
        x1 = float(result.faces[0].face.bbox[0])
        self.assertAlmostEqual(x1, 722, delta=1)  # caixa do principal, achada no recorte
        self.assertEqual(len(result.marks), 1)

    def test_recognizes_on_the_compact_image_converting_only_the_face(self):
        self.step()
        compact = CompactImage(bytes([120]) * (1920 * 1080) + bytes([128]) * (1920 * 540), 1920, 1080)
        self.now += 0.25
        with mock.patch.object(CompactImage, 'full', side_effect=AssertionError('converteu a imagem inteira')):
            result = self.engine.process(SUB, self.now, detail=compact, detail_synced=True)
        self.assertEqual(result.faces[0].title, 'Ana')

    def test_out_of_sync_still_recognizes_when_the_face_is_in_the_same_place(self):
        result = self.step(synced=False)
        self.assertEqual(result.faces[0].title, 'Ana')  # o recorte achou o rosto no mesmo lugar
        self.assertEqual(len(result.marks), 1)
        self.assertEqual(self.engine.stats['unsynced'], 1)

    def miss(self):
        self.now += 0.25
        self.detector.faces = [FakeFace(322, 160, 64)]
        self.refiner.face_in_main = None  # o recorte do principal não acha o rosto
        return self.engine.process(SUB, self.now, detail=MAIN, detail_synced=False)

    def test_recognized_track_keeps_the_name_while_the_crop_misses(self):
        first = self.step().faces[0]
        for _ in range(12):  # 3 s sem achar no recorte: antes, em 2 s a trilha virava outra pessoa
            result = self.miss()
        self.assertEqual(result.faces[0].title, 'Ana')
        self.assertEqual(result.faces[0].track_id, first.track_id)
        x1 = float(result.marks[0].bbox[0])
        self.assertAlmostEqual(x1, 322 * 2.25, delta=2)  # o quadrado segue o secundário

    def test_face_missing_in_the_crop_waits_for_the_next_frame(self):
        self.now += 0.25
        self.detector.faces = [FakeFace(320, 160, 64)]
        self.refiner.face_in_main = None
        result = self.engine.process(SUB, self.now, detail=MAIN)
        self.assertEqual(result.faces, [])
        self.assertEqual(len(result.marks), 1)
        self.assertEqual(self.engine.stats['refine_miss'], 1)

    def test_unknown_face_track_stays_alive_without_a_name(self):
        result = self.miss()
        self.assertEqual(result.faces, [])
        self.assertEqual(len(result.marks), 1)

    def closed(self):
        self.now += 0.25
        self.detector.faces = [FakeFace(320, 160, 64)]
        return self.engine.process(SUB, self.now, detail_size=(1080, 1920))

    def test_with_the_main_stream_closed_faces_are_followed_but_not_recognized(self):
        result = self.closed()
        self.assertEqual(result.faces, [])  # rosto novo: espera o principal abrir
        self.assertAlmostEqual(float(result.marks[0].bbox[0]), 720, delta=2)  # na escala do principal
        self.assertEqual(self.engine.stats['no_detail'], 1)
        self.assertEqual(self.refiner.crops, [])

    def test_recognized_person_keeps_the_name_while_the_main_stream_is_closed(self):
        first = self.step().faces[0]
        view = self.closed().faces[0]
        self.assertEqual((view.title, view.track_id), ('Ana', first.track_id))

    def test_main_stream_is_wanted_with_motion_or_people_and_released_after_idle(self):
        from facerec.engine import DETAIL_IDLE
        engine = self.engine
        start = engine._detail_wanted_at
        self.assertTrue(engine.wants_detail(start + 1))  # começa aberto
        self.assertFalse(engine.wants_detail(start + DETAIL_IDLE + 1))  # ninguém, nada se mexendo
        engine.set_camera_motion(True, start + DETAIL_IDLE + 2)
        self.assertTrue(engine.wants_detail(start + DETAIL_IDLE + 2))  # o sensor da câmera ligou
        engine.set_camera_motion(False, start + DETAIL_IDLE + 3)
        self.assertTrue(engine.wants_detail(start + 2 * DETAIL_IDLE))  # ainda dentro dos 2 min
        self.assertFalse(engine.wants_detail(start + 3 * DETAIL_IDLE + 10))

    def test_recognized_face_is_then_only_followed(self):
        # a caixa do recorte (140 px) é diferente da do secundário (144): mesmo assim só acompanha
        self.engine.settings.recheck_interval = 2.0
        self.step(main=(700, 340, 205))  # o recorte acha uma caixa bem maior que a do secundário
        for _ in range(4):
            self.step(main=(700, 340, 205))
        self.assertEqual(self.engine.stats['followed'], 4)

    def synced_miss(self, confidence=0.95):
        self.now += 0.25
        self.detector.faces = [FakeFace(320, 160, 64, confidence=confidence)]
        self.refiner.face_in_main = None  # o principal manda imagem, mas sem o rosto (leitor travado)
        return self.engine.process(SUB, self.now, detail=MAIN, detail_synced=True)

    def test_main_stream_that_never_shows_the_face_is_flagged_as_stuck(self):
        for _ in range(130):  # 32 s com o rosto nítido no secundário e nunca no recorte
            self.synced_miss()
        self.assertIn('quadros seguidos', self.engine.detail_stuck(self.now))
        self.engine.forget_detail_misses()  # reaberto: recomeça a contagem
        self.assertIsNone(self.engine.detail_stuck(self.now))

    def test_crop_hit_in_between_means_the_main_stream_is_fine(self):
        for i in range(130):  # a pessoa se mexendo: o recorte erra muito, mas acerta de vez em quando
            self.step() if i % 20 == 0 else self.synced_miss()
        self.assertIsNone(self.engine.detail_stuck(self.now))

    def test_weak_or_out_of_sync_faces_do_not_count_as_stuck(self):
        for _ in range(130):
            self.synced_miss(confidence=0.75)  # rosto fraco no secundário: pode não ser rosto
            self.miss()  # principal fora de sincronia: o recorte pode errar de verdade
        self.assertIsNone(self.engine.detail_stuck(self.now))

    def test_minute_report_shows_the_sync(self):
        self.step(synced=False)
        report = self.engine.stats_report(self.engine._stats_since + 61)
        self.assertIn('sem_sincronia=1', report)



class MainStreamTest(unittest.TestCase):
    """O stream principal abre e fecha sem travar o ambiente."""

    def setUp(self):
        from unittest import mock
        from facerec.room import RoomVideo
        self.engine = mock.Mock()
        self.engine.wants_detail.return_value = False  # nada se mexendo, ninguém no ambiente
        self.engine.detail_stuck.return_value = None  # principal entregando imagem boa
        camera = mock.Mock(detect_source='rtsp://sub', source='rtsp://main', of_room='do ambiente Escritório')
        self.room = RoomVideo(camera, self.engine, fps=4)
        self.room.on, self.room.detect = True, mock.Mock()
        mock.patch('facerec.room.Camera', side_effect=lambda *a, **k: mock.Mock()).start()  # sem ffmpeg
        mock.patch('facerec.room.log').start()
        self.addCleanup(mock.patch.stopall)

    def test_stuck_main_stream_is_reopened(self):
        from facerec import room as room_module
        self.room.main_size = (1080, 1920)
        old = self.room.video = room_module.Camera('rtsp://main')
        self.engine.detail_stuck.return_value = 'o recorte não achou o rosto em 120 quadros seguidos'
        self.room.sync_detail()
        old.stop.assert_called_once()
        self.assertIsNotNone(self.room.video)
        self.assertIsNot(self.room.video, old)
        self.engine.detail_reopened.assert_called()

    def test_healthy_main_stream_is_left_alone(self):
        from facerec import room as room_module
        self.room.main_size = (1080, 1920)
        self.engine.wants_detail.return_value = True
        video = self.room.video = room_module.Camera('rtsp://main')
        self.engine.detail_stuck.return_value = None
        self.room.sync_detail()
        self.assertIs(self.room.video, video)
        video.stop.assert_not_called()

    def test_main_stream_stays_open_until_it_sends_an_image(self):
        # o principal nunca chegou (câmera fora do ar quando o App abriu): sem o tamanho dele o
        # ambiente não analisa nada, então ele não pode fechar por falta de movimento
        self.room.sync_detail()
        self.assertIsNotNone(self.room.video)
        self.room.main_size = (1080, 1920)  # chegou a primeira imagem
        self.room.sync_detail()
        self.assertIsNone(self.room.video)  # agora fecha normalmente

    def test_turning_on_long_after_the_start_keeps_the_main_stream_open_for_the_usual_time(self):
        # o tempo desligado contava como tempo sem movimento: o principal fechava ao chegar a primeira imagem
        from unittest import mock
        from facerec.detail_watch import DETAIL_IDLE, DetailWatch
        self.engine.detail_watch = watch = DetailWatch(1000.0)
        self.engine.wants_detail.side_effect = lambda: watch.wanted(now)
        for now, known in ((2000.0, None), (9000.0, (1080, 1920))):  # primeira vez e depois de desligar e ligar
            with self.subTest(main_size=known), mock.patch('facerec.room.time.time', lambda now=now: now):
                self.room.video, self.room.main_size = None, known
                self.room.open()
                self.room.sync_detail()
                video, self.room.main_size = self.room.video, (1080, 1920)
                now += DETAIL_IDLE - 1
                self.room.sync_detail()
                self.assertIsNotNone(video)
                self.assertIs(self.room.video, video)
                now += 2
                self.room.sync_detail()
                self.assertIsNone(self.room.video)


class LiveFacesTest(unittest.TestCase):
    """Lista e malha: imagem e rostos sempre do mesmo momento."""

    def setUp(self):
        import types
        from facerec.engine import FaceView
        from facerec.room import RoomVideo
        self.room = types.SimpleNamespace(detect=object())
        self.live = lambda room, *a: RoomVideo.live_faces(room, *a)
        self.view = FaceView(FakeFace(720, 360, 144), 'Ana', '', 0.6, True, 1)

    def test_synced_main_stream_gives_the_detail(self):
        image, faces = self.live(self.room, SUB, MAIN, True, (1080, 1920), [self.view])
        self.assertIs(image, MAIN)
        self.assertIs(faces[0], self.view)

    def test_late_or_closed_main_stream_uses_the_substream(self):
        for detail in (MAIN, None):  # atrasado ou fechado
            image, faces = self.live(self.room, SUB, detail, False, (1080, 1920), [self.view])
            self.assertEqual(image.shape[:2], (480, 853))  # secundário na proporção do principal
            self.assertEqual([round(float(v)) for v in faces[0].face.bbox], [320, 160, 384, 224])
        self.assertEqual(float(self.view.face.bbox[0]), 720)  # o rosto original não muda


if __name__ == '__main__':
    unittest.main()
