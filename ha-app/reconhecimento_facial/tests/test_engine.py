"""Motor: trilhas que não trocam de pessoa e aprendizado só com rosto bom."""

import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

from facerec.config import CameraConfig, Settings
from facerec.enrollment import Candidate
from facerec.hub import Hub
from facerec.gallery import Gallery, normalize
from facerec.gallery.sample import SampleInfo, info_of, side_of, with_info
from facerec.guided import ENOUGH_SAMPLES
from facerec.presence import Presence
from facerec.tracking import Tracker

from tests.helpers import (
    open_gallery,
    FakeDetector, FakeFace, FakeLiveness, FakeQuality, FakeRecognizer, random_person, sample_of, with_similarity,
)
from tests.helpers import taken

FRAME = np.zeros((480, 640, 3), np.uint8)
FRAME[:] = (90, 140, 200)  # imagem colorida e clara: luz normal
MOVED = np.zeros_like(FRAME)
MOVED[:] = (30, 230, 250)  # quadro todo diferente (claro e colorido): conta como movimento
DARK = np.full_like(FRAME, 70)  # sem cor: câmera no infravermelho (pouca luz)


class TrackerTest(unittest.TestCase):
    def test_different_good_face_in_same_place_gets_new_track(self):
        tracker, ana, bia = Tracker(), random_person(), random_person()
        tracker.begin_frame(0.0)
        first = tracker.assign(FakeFace(100, 100), ana, True, 0.0)
        first.add_embedding(ana, True)
        tracker.begin_frame(0.25)
        second = tracker.assign(FakeFace(105, 100), bia, True, 0.25)
        self.assertIsNot(first, second)

    def test_same_person_keeps_track(self):
        tracker, ana = Tracker(), random_person()
        tracker.begin_frame(0.0)
        first = tracker.assign(FakeFace(100, 100), ana, True, 0.0)
        first.add_embedding(ana, True)
        tracker.begin_frame(0.25)
        self.assertIs(tracker.assign(FakeFace(105, 100), sample_of(ana), True, 0.25), first)

    def test_bad_face_follows_position(self):
        # quadro ruim (de lado): o embedding não é confiável, vale a posição
        tracker, ana = Tracker(), random_person()
        tracker.begin_frame(0.0)
        first = tracker.assign(FakeFace(100, 100), ana, True, 0.0)
        first.add_embedding(ana, True)
        tracker.begin_frame(0.25)
        self.assertIs(tracker.assign(FakeFace(105, 100, frontal=False), random_person(), False, 0.25), first)

    def test_new_track_says_why_it_did_not_continue_another(self):
        ana, tracker = random_person(), Tracker()
        first = tracker.assign(FakeFace(100, 100), ana, True, 0.0)
        self.assertEqual(first.passage.started, 'nenhum outro rosto há pouco')
        first.add_embedding(ana, True)
        tracker.begin_frame(0.25)
        other = tracker.assign(FakeFace(105, 100), with_similarity(ana, 0.1), True, 0.25)
        self.assertEqual(other.passage.started, 'diferente do rosto que estava ali (semelhança 0.10)')
        far = tracker.assign(FakeFace(900, 100), random_person(), False, 0.5)
        self.assertIn('longe do último rosto (', far.passage.started)


class EngineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        directory = Path(self.tmp.name)
        self.gallery = open_gallery(directory)
        self.ana, self.bia = random_person(), random_person()
        self.gallery.enroll([sample_of(self.ana) for _ in range(8)], 'Ana')
        self.gallery.enroll([sample_of(self.bia) for _ in range(8)], 'Bia')
        self.detector, self.recognizer, self.quality, self.liveness = FakeDetector(), FakeRecognizer(), FakeQuality(), FakeLiveness()
        self.hub = Hub(self.settings(), self.gallery, self.detector, self.recognizer, self.quality, self.liveness)
        self.engine = self.hub.engines[0]
        self.now = 1000.0

    def settings(self):
        # reconhece e detecta em todo quadro (o ritmo econômico tem testes próprios); com o ambiente vazio, a cada 2 quadros
        return Settings(recheck_interval=0.0, steady_interval=0.0, idle_interval=0.5)

    def tearDown(self):
        self.tmp.cleanup()

    def step(self, face, emb, seconds=0.25):
        self.now += seconds
        self.detector.faces = [face]
        self.recognizer.embeddings = {float(face.landmarks[0][0]): emb}
        return self.engine.process(FRAME, self.now).faces[0]

    def test_ana_is_recognized(self):
        view = self.step(FakeFace(100, 100), sample_of(self.ana))
        self.assertEqual(view.title, 'Ana')
        self.assertTrue(view.known)

    def test_passage_tells_the_angle_of_the_face(self):
        self.engine.measure_angle = True
        # só um registro: mede no máximo a cada 0,5 s; o sinal é o do lado em que ficou mais tempo
        for pitch, yaw in ((12, -10), (12, -40), (-5, 40), (12, -70), (20, 80)):
            for _ in range(2):  # dois quadros em 0,5 s: uma medida
                self.quality.pose = (float(pitch), float(yaw))
                self.step(FakeFace(100, 100, frontal=False), random_person())
        with mock.patch('facerec.log.log') as log:
            self.engine.pause()
        passage = taken(self.engine)[0]
        self.assertEqual(passage['angulo_rosto'], {
            'lateral': -40, 'lateral_min': -70, 'lateral_max': 80, 'vertical': 12, 'vertical_min': -5, 'vertical_max': 20,
            'ate_25': 1, 'de_25_a_50': 2, 'mais_de_50': 2})
        self.assertIn('ângulo: lateral -40°, vertical +12° (até 25°: 1, 25 a 50°: 2, mais de 50°: 2)',
                      next(c.args[0] for c in log.call_args_list if 'Passagem:' in c.args[0]))
        self.assertNotIn('ângulo', passage['texto'])

    def test_angle_of_who_is_in_the_image_now(self):
        self.engine.measure_angle = True
        self.quality.pose = (0.0, -62.0)
        self.step(FakeFace(100, 100), sample_of(self.ana))
        self.assertEqual(self.engine.angles_now(self.now), ['Ana, de perfil (lateral -62°, vertical 0°)'])
        self.quality.pose = (0.0, 31.0)
        self.step(FakeFace(100, 100), sample_of(self.ana), seconds=0.6)
        self.assertEqual(self.engine.angles_now(self.now), ['Ana, de frente (lateral -16°, vertical 0°)'])  # média: não pula
        for _ in range(2):
            self.step(FakeFace(100, 100), sample_of(self.ana), seconds=0.6)
        self.assertEqual(self.engine.angles_now(self.now), ['Ana, virado (lateral +31°, vertical 0°)'])
        self.assertEqual(self.engine.angles_now(self.now + 5), [])  # saiu da imagem
        self.quality.pose = (-16.0, -0.3)
        for _ in range(3):
            self.step(FakeFace(100, 100), sample_of(self.ana), seconds=0.6)
        self.assertEqual(self.engine.angles_now(self.now), ['Ana, de frente (lateral 0°, vertical -16°)'])  # nunca '-0'
        self.quality.pose = (0.0, 31.0)
        self.step(FakeFace(500, 100), random_person(), seconds=20)
        self.assertEqual(self.engine.angles_now(self.now), ['Desconhecido, virado (lateral +31°, vertical 0°)'])

    def test_angle_shows_each_person_once(self):
        self.engine.measure_angle = True
        self.quality.pose = (0.0, 20.0)
        self.step(FakeFace(100, 100), sample_of(self.ana))
        self.step(FakeFace(500, 100), sample_of(self.ana), seconds=0.6)  # perdeu o rosto e recomeçou
        self.assertEqual(len(self.engine.tracker.tracks), 2)
        self.assertEqual(self.engine.angles_now(self.now), ['Ana, de frente (lateral +20°, vertical 0°)'])
        self.step(FakeFace(900, 100), random_person(), seconds=0.6)
        self.assertEqual(self.engine.angles_now(self.now), ['Desconhecido, de frente (lateral +20°, vertical 0°)'])

    def test_angle_of_two_people_together(self):
        self.engine.measure_angle = True
        self.step(FakeFace(100, 100), sample_of(self.ana))
        self.step(FakeFace(500, 100), random_person())
        for track in self.engine.tracker.tracks:
            track.seen = track.created = track.angle_at = self.now
        self.assertEqual(len(self.engine.angles_now(self.now)), 2)

    def test_angle_is_not_measured_with_the_switch_off(self):
        with mock.patch.object(self.quality, 'angles') as angles:
            for _ in range(4):
                self.step(FakeFace(100, 100), sample_of(self.ana))
        angles.assert_not_called()  # é o padrão: nem o modelo é carregado

    def test_error_in_the_angle_does_not_stop_the_recognition(self):
        self.engine.measure_angle = True
        with mock.patch.object(self.quality, 'angles', side_effect=RuntimeError('sem modelo')) as angles:
            for _ in range(8):
                view = self.step(FakeFace(100, 100), sample_of(self.ana))
        self.assertEqual(view.title, 'Ana')
        self.assertEqual(angles.call_count, 1)  # só tenta de novo depois de 10 min
        self.engine.pause()
        self.assertIsNone(taken(self.engine)[0]['angulo_rosto'])

    def test_last_recognition_is_kept_in_the_gallery(self):
        self.step(FakeFace(100, 100), sample_of(self.ana))
        ana = self.gallery.by_name('Ana')
        self.assertEqual((ana.last_seen, ana.last_room), (self.now, 'Sala'))
        self.assertIsNone(self.gallery.by_name('Bia').last_seen)
        self.gallery.store.save_activity(self.gallery.activity())
        again = Gallery(self.gallery.store, self.gallery.photos)
        self.assertEqual(again.by_name('Ana').last_room, 'Sala')

    def test_stranger_in_anas_place_does_not_inherit_her_name(self):
        for _ in range(5):
            self.step(FakeFace(100, 100), sample_of(self.ana))
        view = self.step(FakeFace(104, 100), random_person())  # outra pessoa, rosto bom, mesmo lugar
        self.assertNotEqual(view.title, 'Ana')
        self.assertFalse(view.known)

    def test_bad_frame_of_ana_keeps_her_name(self):
        for _ in range(5):
            self.step(FakeFace(100, 100), sample_of(self.ana))
        # de lado: embedding ruim, mas é a mesma trilha
        view = self.step(FakeFace(104, 100, frontal=False), sample_of(self.ana, 0.25))
        self.assertEqual(view.title, 'Ana')

    def learnable(self):
        """Rosto da Ana seguro para reconhecer e diferente o bastante para valer uma amostra nova."""
        return with_similarity(self.gallery.by_name('Ana').prototypes[0], 0.7)

    def test_learns_only_when_quality_check_passes(self):
        ana, emb = self.gallery.by_name('Ana'), self.learnable()
        before = len(ana.prototypes)
        self.quality.learn_ok = False
        for _ in range(8):
            self.assertEqual(self.step(FakeFace(100, 100), emb).title, 'Ana')
        self.assertEqual(len(ana.prototypes), before)
        self.assertEqual(self.quality.learn_checks, 1)
        self.quality.learn_ok = True
        for _ in range(64):  # 16 s depois, a próxima tentativa passa no filtro
            self.step(FakeFace(100, 100), emb)
        self.assertEqual(self.quality.learn_checks, 2)
        self.assertEqual(len(ana.prototypes), before + 1)

    def test_photo_or_screen_is_recognized_but_never_learned(self):
        ana, emb = self.gallery.by_name('Ana'), self.learnable()
        before = len(ana.prototypes)
        for self.liveness.alive, reason in ((0.0, 'foto_ou_tela'), (0.7, 'foto_ou_tela'), (None, 'sem_prova_de_vida')):
            for _ in range(80):
                self.assertEqual(self.step(FakeFace(100, 100), emb).title, 'Ana')
            self.assertIn(reason, self.engine.stats['learn_refused'])
        self.assertEqual(len(ana.prototypes), before)
        self.liveness.alive = 0.95  # o rosto de verdade volta a ser aprendido
        for _ in range(80):
            self.step(FakeFace(100, 100), emb)
        self.assertEqual(len(ana.prototypes), before + 1)

    def test_frames_of_a_photo_never_enter_the_sample_of_the_real_face(self):
        ana = self.gallery.by_name('Ana')
        first = ana.prototypes[0]
        photo, real = self.learnable(), self.learnable()
        self.liveness.alive = 0.0
        for _ in range(20):
            self.step(FakeFace(100, 100), photo)
        track = self.engine.tracker.tracks[0]
        self.assertEqual(track.good_embs, [])
        self.liveness.alive = 0.95
        for _ in range(3):  # a mesma trilha: a pessoa entra no lugar da foto
            self.step(FakeFace(100, 100), real)
        self.assertEqual(len(track.good_embs), 3)
        before = len(ana.prototypes)
        for _ in range(80):
            self.step(FakeFace(100, 100), real)
        self.assertEqual(len(ana.prototypes), before + 1)
        self.assertGreater(float(ana.prototypes[-1] @ real), 0.999)
        self.assertGreater(float(ana.prototypes[0] @ first), 0.999)

    def test_face_filling_the_image_is_recognized_but_not_learned(self):
        ana, emb = self.gallery.by_name('Ana'), self.learnable()
        before = len(ana.prototypes)
        for _ in range(80):  # 330 px em 480 de altura: não sobra espaço em volta
            self.assertEqual(self.step(FakeFace(100, 100, 330), emb).title, 'Ana')
        self.assertEqual(len(ana.prototypes), before)
        self.assertIn('perto_demais', self.engine.stats['learn_refused'])

    def test_photo_does_not_open_the_offer(self):
        for alive, side in ((0.0, 120), (0.95, 330)):
            self.liveness.alive, stranger = alive, random_person()
            for _ in range(40 if alive else 15):  # a foto parada é ignorada a partir de 20 leituras
                view = self.step(FakeFace(100, 100, side), stranger)
                self.hub.tick()
            self.assertEqual((view.title, view.new_person), ('Desconhecido', False))
            self.assertIsNone(self.hub.enrollment.candidate)
            self.now += 10
        self.detector.faces = []
        self.engine.process(FRAME, self.now)
        self.assertIn('perto demais', self.engine.passages[-1]['motivo'])

    def test_photo_of_a_visitor_does_not_reopen_the_offer(self):
        visitor = random_person()
        self.gallery.enroll([sample_of(visitor) for _ in range(8)])
        self.liveness.alive = 0.0
        for _ in range(10):
            self.assertTrue(self.step(FakeFace(100, 100), sample_of(visitor)).known)
        self.assertIsNone(self.hub.enrollment.candidate)
        self.liveness.alive = 0.95
        self.step(FakeFace(100, 100), sample_of(visitor))
        self.assertIsNotNone(self.hub.enrollment.candidate)

    def test_one_bad_reading_does_not_undo_the_offer(self):
        stranger = random_person()
        self.stranger_offer(stranger)
        candidate = self.hub.enrollment.candidate
        before = len(candidate.samples)
        self.liveness.alive = 0.0
        self.step(FakeFace(100, 100), stranger)
        self.assertEqual(len(candidate.samples), before)
        self.liveness.alive = 0.95
        self.step(FakeFace(100, 100), stranger)
        self.assertIs(self.hub.enrollment.candidate, candidate)
        self.assertEqual(len(candidate.samples), before + 1)

    def test_without_the_liveness_model_the_offer_still_works(self):
        self.liveness.alive = None
        self.stranger_offer(random_person())
        self.assertTrue(self.hub.enrollment.active)

    def test_failing_liveness_does_not_stop_the_presence(self):
        ana, emb = self.gallery.by_name('Ana'), self.learnable()
        before = len(ana.prototypes)
        with mock.patch.object(self.liveness, 'score', side_effect=RuntimeError('modelo')), \
                mock.patch('facerec.engine.log') as logged:
            for _ in range(20):
                self.assertEqual(self.step(FakeFace(100, 100), emb).title, 'Ana')
        self.assertEqual(sum('prova de vida' in str(c) for c in logged.call_args_list), 1)
        self.assertEqual(len(ana.prototypes), before)

    def test_infrared_learns_without_the_liveness_check(self):
        ana, emb = self.gallery.by_name('Ana'), self.learnable()
        before, self.liveness.alive = len(ana.all_prototypes), 0.0
        with mock.patch('facerec.room_light.RoomLight.infrared', new_callable=mock.PropertyMock, return_value=True):
            for _ in range(8):
                self.step(FakeFace(100, 100), emb)
        self.assertEqual(len(ana.all_prototypes), before + 1)

    def test_side_face_is_never_learned(self):
        ana, emb = self.gallery.by_name('Ana'), self.learnable()
        before = len(ana.prototypes)
        for _ in range(80):
            self.step(FakeFace(100, 100, frontal=False), emb)
        self.assertEqual(len(ana.prototypes), before)
        self.assertEqual(self.quality.learn_checks, 0)


    def stranger_offer(self, emb):
        """Rosto desconhecido acompanhado por 5 s: vira candidato a pessoa nova."""
        for _ in range(20):
            self.step(FakeFace(100, 100), emb)
            self.hub.tick()

    def test_offer_appears_even_with_a_poor_photo(self):
        self.stranger_offer(random_person())
        enrollment = self.hub.enrollment
        self.assertTrue(enrollment.active)  # sem foto aceitável, mas a oferta aparece
        self.assertIn('Pessoa nova', enrollment.status)
        self.assertIn('foto ruim: confira quem é antes de cadastrar', enrollment.status)
        enrollment.candidate.photo, enrollment.candidate.photo_score = b'jpeg', 300.0
        self.hub.tick()
        self.assertNotIn('foto ruim', enrollment.status)
        self.assertTrue(self.hub.enroll('Duda'), enrollment.status)
        self.assertIn('Duda cadastrado(a)', enrollment.status)

    def stored_photo(self, score):
        ana = self.gallery.by_name('Ana')
        jpeg = cv2.imencode('.jpg', np.full((240, 240, 3), 128, np.uint8))[1].tobytes()
        self.assertTrue(self.gallery.save_photo(ana, jpeg, score))
        self.detector.faces = [FakeFace(60, 60)]
        return ana, jpeg

    def test_broken_photo_loses_its_score_after_the_start(self):
        ana, jpeg = self.stored_photo(800.0)
        path = self.gallery.photos.path(ana.id)
        for content, score in ((jpeg, 800.0), (jpeg[:-40], 0.0), (b'', 0.0), (None, 0.0)):
            with self.subTest(size=content and len(content)):
                ana.photo_score = 800.0
                path.unlink(missing_ok=True) if content is None else path.write_bytes(content)
                hub = Hub(self.settings(), self.gallery, self.detector, self.recognizer, self.quality, self.liveness)
                self.assertEqual(ana.photo_score, 800.0)  # a partida não espera por isso
                hub.tick(1000.0)
                self.assertEqual(ana.photo_score, score)
        self.assertTrue(self.gallery.save_photo(ana, b'de-frente', 200.0))

    def test_photos_are_checked_a_few_at_a_time(self):
        for n in range(3):
            self.gallery.enroll([sample_of(random_person())], f'Pessoa {n}').photo_score = 500.0
        hub = Hub(self.settings(), self.gallery, self.detector, self.recognizer, self.quality, self.liveness)
        gone = self.gallery.by_name('Pessoa 1')
        self.gallery.delete([gone.id])
        with mock.patch('facerec.hub.PHOTOS_PER_TICK', 0.0):
            hub.tick(1000.0)
            self.assertEqual(self.gallery.by_name('Pessoa 2').photo_score, 500.0)
        hub.tick(1000.2)
        self.assertEqual([i.photo_score for i in self.gallery.identities if i.name != 'Ana'], [0.0] * (len(self.gallery.identities) - 1))
        self.assertEqual((gone.photo_score, hub._photos_left), (500.0, []))

    def test_photo_swap_takes_an_acceptable_photo_within_the_time(self):
        ana, jpeg = self.stored_photo(800.0)
        swap = self.hub.photo_swap
        self.assertIn('Trocando a foto de Ana', self.hub.swap_photo(ana.id, now=0.0))
        self.assertEqual(swap.remaining(0.0), '120 s')
        self.assertEqual(self.gallery.photo(ana), jpeg)  # a atual aparece enquanto isso
        self.assertFalse(self.gallery.save_photo(ana, b'ruim', 50.0))  # abaixo da aceitável: fica a atual
        self.assertTrue(self.gallery.save_photo(ana, b'de-frente', 200.0))
        self.assertIn('Foto de Ana trocada', swap.tick(10.0))
        self.assertIsNone(swap.tick(11.0))  # mensagem repetida não é publicada de novo
        self.assertIn('Foto de Ana trocada (foto aceitável)', swap.tick(120.0))
        self.assertEqual(swap.remaining(121.0), '—')
        self.assertEqual(ana.photo_score, 200.0)

    def test_photo_swap_without_an_acceptable_photo_keeps_the_old_one(self):
        ana, jpeg = self.stored_photo(800.0)
        self.hub.photo_swap.set_duration(30)
        self.hub.swap_photo(ana.id, now=0.0)
        self.assertIn('Nenhuma foto aceitável de Ana em 30 s', self.hub.photo_swap.tick(30.0))
        self.assertEqual((self.gallery.photo(ana), ana.photo_score), (jpeg, 800.0))

    def test_photo_swap_only_takes_photos_from_the_chosen_camera(self):
        ana, _ = self.stored_photo(800.0)
        swap = self.hub.photo_swap
        self.assertIn('de frente para a câmera Sala', self.hub.swap_photo(ana.id, now=0.0, room='Sala'))
        self.assertTrue(swap.allows(ana, 'Sala'))
        self.assertFalse(swap.allows(ana, 'Escritório'))
        self.assertTrue(swap.allows(self.gallery.by_name('Bia'), 'Escritório'))  # outra pessoa: normal
        self.assertIn('não existe', self.hub.swap_photo(ana.id, room='Cozinha'))

    def test_photo_swap_can_be_stopped(self):
        ana, jpeg = self.stored_photo(800.0)
        swap = self.hub.photo_swap
        self.assertEqual(swap.stop(), 'Nenhuma troca de foto em andamento')
        self.hub.swap_photo(ana.id, now=0.0)
        self.assertIn('Nenhuma foto aceitável de Ana até parar', swap.stop())  # sem foto nova: volta a anterior
        self.assertEqual((self.gallery.photo(ana), ana.photo_score), (jpeg, 800.0))
        self.hub.swap_photo(ana.id, now=0.0)
        self.assertTrue(self.gallery.save_photo(ana, b'de-frente', 200.0))
        self.assertIn('Foto de Ana trocada', swap.stop())
        self.assertFalse(swap.active)
        self.assertIsNone(swap.tick(500.0))
        self.assertEqual(self.gallery.photo(ana), b'de-frente')

    def test_photo_swap_can_be_cancelled_bringing_the_old_photo_back(self):
        ana, jpeg = self.stored_photo(800.0)
        self.assertEqual(self.hub.cancel_photo_swap(), 'Nenhuma troca de foto em andamento')
        self.hub.swap_photo(ana.id, now=0.0)
        self.assertTrue(self.gallery.save_photo(ana, b'de-frente', 200.0))
        self.assertIn('voltou para a foto anterior', self.hub.cancel_photo_swap())
        self.assertEqual((self.gallery.photo(ana), ana.photo_score), (jpeg, 800.0))
        self.assertFalse(self.hub.photo_swap.active)

    def test_photo_swap_needs_an_id(self):
        self.assertIn('Escolha um ID', self.hub.swap_photo(''))
        self.assertFalse(self.hub.photo_swap.active)

    def test_poor_photo_is_stored_until_a_better_one_appears(self):
        self.stranger_offer(random_person())
        enrollment = self.hub.enrollment
        enrollment.candidate.photo, enrollment.candidate.photo_score = b'jpeg-ruim', 6.0
        self.assertTrue(self.hub.enroll('Duda'), enrollment.status)
        self.assertIn('com foto ruim (substituída automaticamente quando houver uma boa)', enrollment.status)
        duda = self.gallery.by_name('Duda')
        self.assertEqual(self.gallery.photo(duda), b'jpeg-ruim')
        self.assertTrue(self.gallery.save_photo(duda, b'jpeg-boa', 300.0))  # a primeira aceitável troca

    def test_only_samples_with_quality_enter_the_enrollment(self):
        self.quality.face_q = 0.2  # rosto de longe e escuro: amostras com ruído
        self.stranger_offer(random_person())
        enrollment = self.hub.enrollment
        self.assertIsNotNone(enrollment.candidate)  # junta amostras em silêncio
        self.assertFalse(enrollment.active)  # sem aviso: ainda não dá para cadastrar
        self.assertFalse(self.hub.enroll('Duda'))
        self.assertIn('Não cadastrado: só 0 de', enrollment.status)
        self.assertIsNone(self.gallery.by_name('Duda'))
        self.quality.face_q = 0.5  # chegou perto da câmera
        self.stranger_offer(sample_of(enrollment.candidate.samples[0], 0.01))
        self.assertTrue(enrollment.active)  # agora com amostras para cadastrar: o aviso aparece
        self.assertTrue(self.hub.enroll('Duda'), enrollment.status)
        self.assertIn('Duda cadastrado(a) com', enrollment.status)

    def test_stranger_with_poor_photo_is_kept_as_visitor_to_be_named_later(self):
        self.stranger_offer(random_person())
        self.stranger_offer(sample_of(self.hub.enrollment.candidate.samples[0], 0.01))  # mais amostras (16+)
        self.hub.enrollment.candidate.photo, self.hub.enrollment.candidate.photo_score = b'jpeg-ruim', 6.0
        self.now += 60
        self.step(FakeFace(300, 100), sample_of(self.ana))  # outra pessoa apareceu depois
        [visitor] = self.visitors()
        self.assertEqual(self.gallery.photo(visitor), b'jpeg-ruim')
        self.assertEqual(self.hub.rename(visitor.id, 'Duda'), f'{visitor.id} agora se chama Duda')  # sem ela presente

    def test_stranger_without_quality_is_not_kept_as_visitor(self):
        self.quality.face_q = 0.2
        self.stranger_offer(random_person())
        self.stranger_offer(sample_of(self.hub.enrollment.candidate.samples[0], 0.01))
        self.hub.enrollment.candidate.photo, self.hub.enrollment.candidate.photo_score = b'jpeg-ruim', 6.0
        self.now += 60
        self.step(FakeFace(300, 100), sample_of(self.ana))
        self.assertEqual(self.visitors(), [])

    def test_known_person_in_the_room_cancels_a_lookalike_offer(self):
        # Ana num quadro ruim (escuro): pouco parecida, vira "pessoa nova"; depois aparece reconhecida
        dark_ana = with_similarity(self.gallery.by_name('Ana').prototypes[0], 0.3)
        self.stranger_offer(dark_ana)
        self.assertIsNotNone(self.hub.enrollment.candidate)
        self.hub.enrollment.candidate.photo, self.hub.enrollment.candidate.photo_score = b'jpeg', 300.0
        self.now += 5  # saiu de vista e voltou: trilha nova
        self.step(FakeFace(300, 100), sample_of(self.ana))
        self.assertIsNone(self.hub.enrollment.candidate)
        self.assertEqual(self.visitors(), [])  # era a Ana: não vira visitante

    def visitors(self):
        return [i for i in self.gallery.identities if i.name is None]

    def test_known_person_with_the_stranger_keeps_the_offer(self):
        self.stranger_offer(random_person())
        self.step(FakeFace(300, 100), sample_of(self.ana))  # Ana estava junto
        self.assertIsNotNone(self.hub.enrollment.candidate)

    def test_offer_stays_until_someone_else_appears(self):
        self.stranger_offer(random_person())
        enrollment = self.hub.enrollment
        enrollment.candidate.photo, enrollment.candidate.photo_score = b'jpeg', 300.0
        self.now += 3600  # passou sem ninguém ver: a oferta continua
        self.hub.tick()
        self.assertTrue(enrollment.active)
        self.assertIn('Pessoa nova vista às', enrollment.status)
        self.step(FakeFace(300, 100), sample_of(self.ana))  # outra pessoa apareceu
        self.assertIsNone(enrollment.candidate)
        self.assertFalse(enrollment.active)
        self.assertEqual(len(self.visitors()), 1)  # a pessoa nova ficou guardada como visitante

    def glimpse(self, person, frames=4, wait=20.0):
        """Passa pela câmera: poucas imagens boas, e sai de vista."""
        for _ in range(frames):
            self.step(FakeFace(100, 100), sample_of(person, 0.01))
            self.hub.tick(now=self.now)
        self.now += wait
        self.detector.faces = []
        self.engine.process(FRAME, self.now)
        self.now += 1

    def test_short_passages_of_the_same_stranger_add_up_to_an_offer(self):
        duda = random_person()
        self.glimpse(duda, 3)
        self.glimpse(random_person(), 3)  # outra pessoa no meio não entra na conta
        self.assertIsNone(self.hub.enrollment.candidate)
        self.glimpse(duda, 5)
        self.assertTrue(self.hub.enrollment.active)
        self.assertEqual(len(self.hub.enrollment.candidate.samples), 8)
        self.assertTrue(self.hub.enroll('Duda'), self.hub.enrollment.status)
        self.assertGreater(float(self.gallery.similarity(self.gallery.by_name('Duda'), duda)), 0.9)

    def test_different_strangers_never_add_up(self):
        for _ in range(6):
            self.glimpse(random_person(), 5)
        self.assertIsNone(self.hub.enrollment.candidate)

    def test_old_blurred_or_lookalike_passages_do_not_add_up(self):
        duda = random_person()
        self.glimpse(duda, 5, wait=301)  # faz tempo
        self.glimpse(duda, 5, wait=301)
        self.assertIsNone(self.hub.enrollment.candidate)
        dark_ana = with_similarity(self.gallery.by_name('Ana').prototypes[0], 0.32)
        self.glimpse(dark_ana, 5)  # lembra a Ana: deve ser ela num quadro ruim
        self.glimpse(dark_ana, 5)
        self.assertIsNone(self.hub.enrollment.candidate)
        self.quality.face_q = 0.2  # sem qualidade
        blurred = random_person()
        self.glimpse(blurred, 5)
        self.glimpse(blurred, 5)
        self.assertIsNone(self.hub.enrollment.candidate)

    def test_short_passage_completes_a_candidate_still_without_enough_quality(self):
        duda = random_person()
        self.quality.face_q = 0.2
        self.stranger_offer(sample_of(duda, 0.01))
        self.assertIsNotNone(self.hub.enrollment.candidate)
        self.assertFalse(self.hub.enrollment.active)
        self.quality.face_q = 0.5
        self.now += 20
        self.glimpse(duda, 4)
        self.assertFalse(self.hub.enrollment.active)
        self.glimpse(duda, 4)
        self.assertTrue(self.hub.enrollment.active)

    def test_another_stranger_takes_over_and_keeps_the_first_as_visitor(self):
        self.stranger_offer(random_person())
        self.hub.enrollment.candidate.photo, self.hub.enrollment.candidate.photo_score = b'jpeg', 300.0
        first = self.hub.enrollment.candidate
        self.now += 60
        self.stranger_offer(random_person())
        self.assertIsNot(self.hub.enrollment.candidate, first)
        self.assertEqual(len(self.visitors()), 1)

    # ------------------------------------------------------- passagens ---
    def leave(self):
        """O rosto sai de vista: no próximo quadro (vazio) a trilha vira passagem."""
        self.now += 6
        self.detector.faces = []
        self.engine.process(FRAME, self.now)
        return taken(self.engine)

    def test_recognized_passage_tells_who_and_how_similar(self):
        for _ in range(6):
            self.step(FakeFace(100, 100), sample_of(self.ana))
        [passage] = self.leave()
        self.assertEqual(passage['resultado'], 'Ana')
        self.assertIsNone(passage['motivo'])
        self.assertEqual(passage['quadros'], 6)
        self.assertGreater(passage['semelhanca']['Ana'], 0.5)
        self.assertIn('Ana (semelhança: Ana', passage['texto'])

    def test_passage_of_bad_faces_says_why_it_was_not_recognized(self):
        for _ in range(5):
            self.step(FakeFace(100, 100, frontal=False), random_person())
        [passage] = self.leave()
        self.assertEqual(passage['resultado'], 'Desconhecido')
        self.assertIn('rosto pequeno, borrado ou de lado em 5 de 5 quadros', passage['motivo'])

    def test_lookalike_passage_names_who_it_resembles(self):
        ana = self.gallery.by_name('Ana')
        ana.prototypes = [ana.prototypes[0]] * 8  # cadastro completo: o fraco junta amostras e muda o texto
        near_ana = with_similarity(ana.prototypes[0], 0.45)
        for _ in range(5):
            self.assertEqual(self.step(FakeFace(100, 100), near_ana).detail, 'parecido com Ana')
        [passage] = self.leave()
        self.assertIn('parecido com Ana', passage['motivo'])

    def test_pause_ends_open_passage_and_empties_the_room(self):
        for _ in range(6):
            self.step(FakeFace(100, 100), sample_of(self.ana))
        self.engine.pause()  # câmera desligada com a Ana ainda na imagem
        [passage] = taken(self.engine)
        self.assertEqual(passage['resultado'], 'Ana')
        self.assertEqual(self.engine.presence.update(self.now).text, 'Ninguém')
        self.assertEqual(self.engine.tracker.tracks, [])

    def room_text(self) -> str:
        return self.engine.presence.update(self.now).text

    def test_face_without_a_name_is_someone_not_identified(self):
        self.step(FakeFace(100, 100), random_person())
        self.assertEqual(self.room_text(), 'Ninguém')  # um quadro só pode ser engano do detector
        for _ in range(2):
            self.step(FakeFace(100, 100), sample_of(self.engine.tracker.tracks[0].embs[0], 0.01))
        state = self.engine.presence.update(self.now)
        self.assertEqual((state.text, state.countdown), ('Alguém não identificado', 'agora'))
        self.assertTrue(state.unidentified)
        self.assertEqual((state.known, state.unknown), ([], []))  # quem lê os nomes não vê diferença
        self.assertFalse(self.engine.presence)  # e a análise não acelera por causa dele
        self.now += 5
        self.assertRegex(self.engine.presence.update(self.now).countdown, r'^\d\d:\d\d$')
        self.now += self.engine.presence.timeout
        self.assertEqual(self.room_text(), 'Ninguém')

    def test_name_wins_over_the_face_without_a_name(self):
        for _ in range(3):
            self.step(FakeFace(100, 100), sample_of(self.ana))
        self.engine.presence.mark_unidentified(self.now)
        state = self.engine.presence.update(self.now)
        self.assertEqual((state.text, state.unidentified), ('Ana', False))
        self.now += self.engine.presence.timeout - 1
        self.engine.presence.mark_unidentified(self.now)  # rosto da própria Ana, num quadro ruim
        self.assertEqual(self.room_text(), 'Ana')
        self.now += 2
        self.assertEqual(self.room_text(), 'Ninguém')  # o nome dela venceu: aquele rosto não vira outra pessoa
        self.engine.presence.mark_unidentified(self.now)
        self.assertEqual(self.room_text(), 'Alguém não identificado')

    def test_bad_face_like_nobody_is_not_someone(self):
        for _ in range(5):  # bicho ou objeto que o detector confunde com rosto
            self.step(FakeFace(100, 100, frontal=False), random_person())
        self.assertLess(max(self.engine.tracker.tracks[0].passage.best.values()), 0.3)
        self.assertEqual(self.room_text(), 'Ninguém')

    def test_bad_face_a_bit_like_someone_is_someone(self):
        face = with_similarity(self.gallery.by_name('Ana').prototypes[0], 0.36)
        for _ in range(3):
            self.step(FakeFace(100, 100, frontal=False), face)
        self.assertEqual(self.room_text(), 'Alguém não identificado')

    def test_pause_forgets_the_face_without_a_name(self):
        self.engine.presence.mark_unidentified(self.now)
        self.engine.pause()
        self.assertEqual(self.room_text(), 'Ninguém')

    def test_time_without_seeing_the_room_does_not_count_for_the_face_without_a_name(self):
        presence = Presence(20)
        presence.mark_unidentified(100.0)
        presence.extend(30, 135.0)
        self.assertFalse(presence.expired(135.0))
        self.assertEqual(presence.update(135.0).text, 'Alguém não identificado')
        self.assertTrue(presence.expired(151.0))

    def test_log_shows_the_readings_of_the_passage(self):
        self.step(FakeFace(100, 100), sample_of(self.ana))
        with mock.patch('facerec.log.log') as log:
            self.leave_after_one_more()
        [line] = [c.args[0] for c in log.call_args_list if 'Leituras da passagem' in c.args[0]]
        self.assertIn('começou: nenhum outro rosto há pouco', line)
        self.assertRegex(line, r'0\.0s \d+px nit \d\.\d\d vet \d+\.\d vel - sem 0\.\d\d; ')
        self.assertRegex(line, r' vel \d+\.\d sem')  # da segunda leitura em diante há velocidade

    def leave_after_one_more(self):
        for x in (110, 120):  # sem nome ainda não há só acompanhamento: cada quadro é uma leitura
            self.engine.tracker.tracks[0].confirmed_at = 0.0
            self.step(FakeFace(x, 100), sample_of(self.ana))
        return self.leave()

    def test_single_frame_is_not_a_passage(self):
        self.step(FakeFace(100, 100), random_person())
        self.assertEqual(self.leave(), [])

    def test_learning_refusal_reason_goes_to_the_passage(self):
        # reconhecida (>= 0,5), mas abaixo do limiar de aprender (0,6)
        emb = with_similarity(self.gallery.by_name('Ana').prototypes[0], 0.55)
        for _ in range(6):
            self.assertEqual(self.step(FakeFace(100, 100), emb).title, 'Ana')
        [passage] = self.leave()
        self.assertIn('não aprendeu: semelhança_baixa (0.55', passage['aprendizado'])
        self.assertEqual(self.engine.stats['learn_refused']['semelhança_baixa'], 1)

    # ------------------------------------------------ rosto ignorado ---
    def frame_with(self, face, emb, seconds=0.25):
        """Um quadro com esse rosto; devolve os rostos que o motor mostra (os ignorados ficam de fora)."""
        self.now += seconds
        self.detector.faces = [face]
        self.recognizer.embeddings = {float(face.landmarks[0][0]): emb}
        return self.engine.process(FRAME, self.now).faces

    def watch_pet(self, frames=25):
        pet = random_person()  # não parece ninguém da galeria
        shown = [self.frame_with(FakeFace(300, 200, 70, frontal=False), sample_of(pet, 0.2)) for _ in range(frames)]
        return pet, shown

    def test_face_always_bad_and_like_nobody_is_ignored(self):
        _pet, shown = self.watch_pet()
        self.assertTrue(all(shown[:19]))  # nos primeiros quadros ainda aparece (pode ser uma pessoa)
        self.assertEqual(shown[-1], [])  # depois de 20 quadros ruins, fica de fora
        recognized = self.engine.stats['faces']
        for _ in range(4):  # 1 s, antes da próxima conferência: não calcula o reconhecimento
            self.frame_with(FakeFace(302, 200, 70, frontal=False), random_person())
        self.assertEqual(self.engine.stats['faces'], recognized)
        self.assertGreaterEqual(self.engine.stats['ignored'], 4)
        self.assertEqual(self.leave(), [])  # não vira passagem no histórico

    def test_ignored_face_does_not_keep_detection_fast(self):
        self.watch_pet()
        active_until = self.engine._active_until  # dos quadros antes de o rosto ser ignorado
        for _ in range(40):  # 10 s só com o rosto ignorado (com conferências no meio)
            self.frame_with(FakeFace(300, 200, 70, frontal=False), random_person())
        self.assertEqual(self.engine._active_until, active_until)

    def test_ignored_spot_starts_ignored_when_the_face_comes_back(self):
        pet, _shown = self.watch_pet()
        self.leave()
        self.assertEqual(self.frame_with(FakeFace(305, 200, 70, frontal=False), sample_of(pet, 0.2)), [])

    def walk(self, start, frames=12, step=60):
        """Alguém sem cadastro andando de lado; devolve quantos quadros foram analisados."""
        person, before = random_person(), self.engine.stats['faces']
        for n in range(frames):
            self.frame_with(FakeFace(start + n * step, 200, 70, frontal=False), sample_of(person, 0.02))
        return self.engine.stats['faces'] - before

    def test_who_walks_past_an_ignored_spot_is_still_analyzed(self):
        self.watch_pet()
        self.leave()
        self.walk(300, 1)  # com o ambiente vazio, o ritmo pula o primeiro quadro
        self.assertGreaterEqual(self.walk(300, 8), 7)  # ainda no lugar, uma busca espera o ritmo calmo
        self.assertFalse(self.engine.tracker.tracks[-1].ignored)

    def test_ignored_spots_do_not_spread(self):
        self.watch_pet()
        self.leave()
        [(spot, _until)] = self.engine._ignored_spots
        for _ in range(5):  # rostos que aparecem ali e somem
            before, stranger = self.engine.stats['faces'], random_person()
            for x in (320, 320, 320, 380, 440):  # começa ali e sai andando
                self.frame_with(FakeFace(x, 200, 70, frontal=False), sample_of(stranger, 0.02))
            self.assertGreater(self.engine.stats['faces'], before)
            self.leave()
        self.assertEqual([b for b, _until in self.engine._ignored_spots], [spot])

    def test_ignored_face_that_moves_is_checked_at_once(self):
        self.watch_pet()
        self.assertGreaterEqual(self.walk(360, 5), 5)  # sem esperar os 3 s

    def test_person_turning_to_the_camera_is_recognized_again(self):
        self.watch_pet()
        view = None
        for _ in range(16):  # até a próxima conferência (3 s)
            faces = self.frame_with(FakeFace(300, 200, 70), sample_of(self.ana))
            view = faces[0] if faces else view
        self.assertIsNotNone(view)
        self.assertEqual(view.title, 'Ana')

    def test_far_person_like_someone_is_not_ignored(self):
        far = with_similarity(self.ana, 0.35)  # longe e de lado, mas parecida com a Ana
        shown = [self.frame_with(FakeFace(300, 200, 38, frontal=False), sample_of(far, 0.01)) for _ in range(30)]
        self.assertTrue(all(shown))

    # ------------------------------------------------ foto numa tela ---
    def watch_photo(self, frames=30, alive=0.0, step=0):
        """Rosto bom e desconhecido que não passa na prova de vida; `step`: quanto ele anda por quadro."""
        face, self.liveness.alive = random_person(), alive
        return face, [self.frame_with(FakeFace(300 + n * step, 200, 40), sample_of(face, 0.02)) for n in range(frames)]

    def test_still_photo_is_ignored_and_leaves_the_room_empty(self):
        _photo, shown = self.watch_photo()
        self.assertTrue(all(shown[:19]))
        self.assertEqual(shown[-1], [])
        recognized, active_until = self.engine.stats['faces'], self.engine._active_until
        for _ in range(40):  # 10 s: só as conferências, uma a cada 3 s
            self.frame_with(FakeFace(300, 200, 40), sample_of(_photo, 0.02))
        self.assertLessEqual(self.engine.stats['faces'] - recognized, 4)
        self.assertEqual(self.engine._active_until, active_until)
        self.assertEqual(self.leave(), [])

    def test_real_or_moving_face_is_not_taken_for_a_photo(self):
        for alive, step in ((0.6, 0), (None, 0), (0.0, 8)):  # vida incerta, sem o modelo, um vídeo ou alguém andando
            with self.subTest(alive=alive, step=step):
                _face, shown = self.watch_photo(40, alive, step)
                self.assertTrue(all(shown[2:]))
                self.leave()

    def test_one_live_reading_starts_the_count_again(self):
        face, _shown = self.watch_photo(15)
        self.liveness.alive = 0.9
        self.frame_with(FakeFace(300, 200, 40), sample_of(face, 0.02))
        self.liveness.alive = 0.0
        for _ in range(15):
            self.assertTrue(self.frame_with(FakeFace(300, 200, 40), sample_of(face, 0.02)))

    def test_person_in_the_place_of_the_photo_is_seen_again(self):
        self.watch_photo()
        self.liveness.alive, view = 0.95, None
        for _ in range(16):  # até a próxima conferência (3 s)
            faces = self.frame_with(FakeFace(300, 200, 40), sample_of(self.ana))
            view = faces[0] if faces else view
        self.assertIsNotNone(view)
        self.assertEqual(view.title, 'Ana')

    def test_recognized_person_who_fails_the_liveness_keeps_the_name(self):
        self.liveness.alive = 0.0
        shown = [self.frame_with(FakeFace(300, 200, 40), sample_of(self.ana)) for _ in range(40)]
        self.assertTrue(all(faces and faces[0].title == 'Ana' for faces in shown[2:]))

    def test_photo_that_comes_back_is_ignored_sooner(self):
        photo, _shown = self.watch_photo()
        self.leave()
        shown = [self.frame_with(FakeFace(300, 200, 40), sample_of(photo, 0.02)) for _ in range(15)]
        self.assertEqual(shown[-1], [])

    def test_photo_seen_in_short_pieces_is_recognized_by_its_place(self):
        for _ in range(3):  # a tela some da busca antes das 20 leituras, e cada volta é uma trilha nova
            photo, _shown = self.watch_photo(8)
            self.now += 600
            self.leave()
        self.assertTrue(self.engine.photo_places.is_photo((300, 200, 340, 240)))
        _photo, shown = self.watch_photo(4)  # horas depois, nem chega a contar como pessoa
        self.assertEqual(shown[-1], [])
        self.assertEqual(self.leave(), [])

    def test_place_is_forgotten_when_a_real_face_is_there(self):
        self.watch_photo(24)
        self.leave()
        read = self.engine.stats['faces']
        while self.engine.stats['faces'] == read:  # com o ambiente calmo, nem todo quadro procura rosto
            self.watch_photo(1, alive=0.9)
        self.assertFalse(self.engine.photo_places.is_photo((300, 200, 340, 240)))

    def test_person_walking_past_the_place_of_the_photo_is_not_ignored(self):
        self.watch_photo(24)
        self.leave()
        self.now += 600
        _face, shown = self.watch_photo(12, step=12)  # sai do lugar da foto, reprovado na prova de vida
        self.assertTrue(all(shown[2:]))

    def test_passage_tells_where_the_face_was(self):
        self.watch_photo(6)
        [still] = self.leave()
        self.assertEqual((still['posicao']['x'], still['posicao']['y'], still['posicao']['parado']), (320, 220, True))
        self.assertIn('não passou na prova de vida', still['motivo'])
        self.now += 600
        self.watch_photo(6, step=20)
        [walking] = self.leave()
        self.assertFalse(walking['posicao']['parado'])
        self.assertEqual(walking['posicao']['x_final'], 420)

    def test_photo_on_a_screen_does_not_stop_the_guided_capture(self):
        weak, seen_here = self.guided_setup()
        photo, self.liveness.alive_at = random_person(), {400.0: 0.0}
        for n in range(170):
            if n == 40:  # a foto já estava na tela
                self.hub.start_guided(weak.id, self.now)
            self.now += 0.25
            faces = [FakeFace(100, 100), FakeFace(400, 100, 40)][0 if n >= 40 else 1:]
            self.detector.faces = faces
            self.recognizer.embeddings = {float(FakeFace(100, 100).landmarks[0][0]): sample_of(seen_here, 0.02),
                                          float(FakeFace(400, 100, 40).landmarks[0][0]): sample_of(photo, 0.02)}
            self.engine.process(FRAME, self.now)
            self.hub.tick(self.now)
        self.assertGreater(len(weak.prototypes), 1)

    # ------------------------------------------------ cadastro fraco ---
    def test_weak_enrollment_is_completed_through_the_new_person_offer(self):
        cleo = random_person()
        weak = self.gallery.enroll([cleo], 'Cleo')  # uma amostra só, de outra câmera
        self.gallery.save_photo(weak, b'jpeg-da-cleo', 500.0)
        self.assertTrue(self.gallery.weak(weak))
        seen_here = with_similarity(weak.prototypes[0], 0.45)  # parecida, mas sem dar o nome
        for _ in range(20):
            view = self.step(FakeFace(100, 100), sample_of(seen_here, 0.01))
            self.hub.tick()
        self.assertIn('parecido com Cleo', view.detail)
        enrollment = self.hub.enrollment
        self.assertTrue(enrollment.active)  # sem foto boa agora, mas parece alguém com foto
        self.assertIn('informe "Cleo"', enrollment.status)
        self.assertTrue(self.hub.enroll('Cleo'), enrollment.status)
        self.assertEqual([i.id for i in self.gallery.identities if i.name == 'Cleo'], [weak.id])
        self.assertGreater(len(weak.prototypes), 1)
        self.assertIn('Cadastro de Cleo completado', enrollment.status)
        [passage] = self.leave()
        self.assertEqual((passage['resultado'], passage['motivo']), ('Pessoa nova', 'cadastrado(a) como Cleo'))
        # volta: agora é reconhecida
        self.assertEqual(self.step(FakeFace(100, 100), sample_of(seen_here, 0.01)).title, 'Cleo')

    def test_lookalike_of_a_strong_enrollment_with_poor_photo_does_not_complete_it(self):
        ana = random_person()
        strong = self.gallery.enroll([sample_of(ana, 0.05) for _ in range(6)], 'Ana')
        self.gallery.save_photo(strong, b'jpeg-da-ana', 500.0)
        self.assertFalse(self.gallery.weak(strong))
        before = len(strong.all_prototypes)
        seen_here = with_similarity(strong.prototypes[0], 0.37)  # a própria Ana de lado: parecida, sem dar o nome
        for _ in range(20):
            self.step(FakeFace(100, 100), sample_of(seen_here, 0.01))
            self.hub.tick()
        enrollment = self.hub.enrollment
        self.assertTrue(enrollment.active)  # a oferta aparece, com o aviso na frente
        self.assertTrue(enrollment.status.startswith('ATENÇÃO, parece Ana'), enrollment.status)
        self.assertEqual(self.hub.suggested_name(''), 'Ana')  # o nome já vem no campo
        self.assertFalse(self.hub.enroll('Ana'))  # foto ruim: não completa um cadastro bom
        self.hub.tick()  # a volta seguinte do laço não apaga a recusa
        self.assertIn('Ana já tem cadastro completo', enrollment.status)
        self.assertEqual(len(strong.all_prototypes), before)

    def test_suggested_name_fills_only_an_empty_field_and_leaves_with_the_offer(self):
        ana = random_person()
        self.gallery.enroll([sample_of(ana, 0.05) for _ in range(6)], 'Ana')
        seen_here = with_similarity(ana, 0.37)
        for _ in range(20):
            self.step(FakeFace(100, 100), sample_of(seen_here, 0.01))
            self.hub.tick()
        self.assertEqual(self.hub.suggested_name('Bia'), None)  # o que foi digitado fica
        self.hub.enrollment.close('Pronto para cadastrar')
        self.assertEqual(self.hub.suggested_name('Bia'), None)
        # campo vazio: recebe a sugestão; quando a oferta encerra, a sugestão sai
        self.hub.enrollment.name_outbox.append('Ana')
        self.assertEqual(self.hub.suggested_name(''), 'Ana')
        self.hub.enrollment.close('Pronto para cadastrar')
        self.assertEqual(self.hub.suggested_name('Ana'), '')

    # ------------------------------------------------ cadastro guiado ---
    def guided_setup(self):
        cleo = random_person()
        weak = self.gallery.enroll([cleo], 'Cleo')
        seen_here = with_similarity(weak.prototypes[0], 0.3)  # nem "parecido" ela fica nesta câmera
        return weak, seen_here

    def test_dark_face_in_a_bright_room_learns_into_the_low_light_samples(self):
        ana = self.gallery.by_name('Ana')
        ana.face_light = {'sala': [140.0] * 40}  # o rosto da Ana com boa luz nesta câmera
        normal = list(ana.prototypes)
        dark_face = FRAME.copy()
        dark_face[100:220, 100:220] = 50  # ambiente claro, rosto no escuro (só o rosto conta)
        emb = self.learnable()
        for _ in range(400):
            self.now += 0.25
            face = FakeFace(100, 100)
            self.detector.faces = [face]
            self.recognizer.embeddings = {float(face.landmarks[0][0]): emb}
            self.engine.process(dark_face, self.now)
        self.assertEqual(self.engine.light, 'Luminosidade normal')
        self.assertGreaterEqual(len(ana.night_prototypes), 1)
        self.assertEqual(len(ana.prototypes), len(normal))
        notes = [t for track in self.engine.tracker.tracks for t in track.passage.learn]
        self.assertIn('aprendeu (luminosidade baixa pelo rosto; ambiente: Luminosidade normal)', notes)

    def test_recognized_good_faces_build_the_persons_face_reference(self):
        ana = self.gallery.by_name('Ana')
        self.assertIsNone(ana.face_reference('sala'))
        for _ in range(200):
            self.step(FakeFace(100, 100), sample_of(self.ana))
        self.assertGreaterEqual(len(ana.face_light['sala']), 1)
        self.assertAlmostEqual(ana.face_light['sala'][-1], float(FRAME.mean()), 0)
        self.assertIsNone(ana.face_reference('escritorio'))  # cada câmera tem a sua

    def test_passage_records_the_light_on_the_face(self):
        stranger = random_person()
        for _ in range(12):  # 3 s: duas notas de qualidade (uma a cada 2 s)
            self.step(FakeFace(100, 100), sample_of(stranger))
        self.now += 60
        self.engine.process(FRAME, self.now)  # o rosto saiu de vista: vira passagem
        self.detector.faces = []
        for _ in range(4):
            self.now += 0.25
            self.engine.process(FRAME, self.now)
        [passage] = taken(self.engine)
        light = passage['luz_rosto']
        self.assertEqual(light['brilho'], round(FRAME.mean()))
        self.assertEqual((light['lados'], light['contraste']), (0.0, 0.0))  # imagem lisa
        self.assertEqual((light['qualidade'], light['luz']), (0.5, 'Luminosidade normal'))

    def test_guided_capture_adds_samples_to_the_chosen_id(self):
        weak, seen_here = self.guided_setup()
        self.assertIn('Juntando amostras de Cleo', self.hub.start_guided(weak.id, self.now))
        messages = []
        for _ in range(130):  # 32 s
            self.step(FakeFace(100, 100), sample_of(seen_here, 0.02))
            msg = self.hub.tick(self.now)
            if msg:
                messages.append(msg)
        self.assertFalse(self.hub.guided.active)
        self.assertRegex(messages[-1], r'Cleo: \d+ rostos bons em \d+ s\. Luminosidade normal: \d+ amostras? aceitas?')
        self.assertGreater(len(weak.prototypes), 1)
        self.assertIsNone(self.hub.enrollment.candidate)  # não virou oferta de pessoa nova
        self.now += 6
        self.assertEqual(self.step(FakeFace(100, 100), sample_of(seen_here, 0.02)).title, 'Cleo')

    def test_guided_capture_in_the_dark_goes_to_the_low_light_samples(self):
        weak, seen_here = self.guided_setup()
        day = list(weak.prototypes)
        self.hub.start_guided(weak.id, self.now)
        for _ in range(130):
            self.now += 0.25
            face = FakeFace(100, 100)
            self.detector.faces = [face]
            self.recognizer.embeddings = {float(face.landmarks[0][0]): sample_of(seen_here, 0.02)}
            self.engine.process(DARK, self.now)
            self.hub.tick(self.now)
        self.assertGreaterEqual(len(weak.night_prototypes), 1)
        self.assertEqual(len(weak.prototypes), len(day))  # as de luz normal ficam como estavam
        self.assertTrue(all(any(p is d for d in day) for p in weak.prototypes))
        self.assertIn('Luminosidade baixa: ', self.hub.guided.status)

    def test_learning_in_the_dark_never_replaces_normal_light_samples(self):
        ana = self.gallery.by_name('Ana')
        normal = list(ana.prototypes)
        emb = self.learnable()
        for _ in range(400):  # 100 s aprendendo no escuro
            self.now += 0.25
            face = FakeFace(100, 100)
            self.detector.faces = [face]
            self.recognizer.embeddings = {float(face.landmarks[0][0]): emb}
            self.engine.process(DARK, self.now)
        self.assertGreaterEqual(len(ana.night_prototypes), 1)
        self.assertEqual(len(ana.prototypes), len(normal))
        self.assertGreater(self.engine.stats['night_frames'], 0)
        self.assertIn('pouca_luz=', self.engine.stats_report(self.engine._stats_since + 61))

    def test_room_light_changes_only_after_10_stable_seconds(self):
        self.detector.faces = []
        dim = np.zeros_like(FRAME)
        dim[:] = (30, 50, 80)  # colorida, mas escura
        def run(image, seconds):
            for _ in range(int(seconds / 0.25)):
                self.now += 0.25
                self.engine.process(image, self.now)
        run(DARK, 1)
        self.assertEqual(self.engine.light, 'Infravermelho ligado')  # a primeira luz vale na hora
        run(FRAME, 3)
        run(DARK, 1)  # tentou sair do infravermelho por 3 s e voltou: não conta
        self.assertEqual(self.engine.light, 'Infravermelho ligado')
        run(FRAME, 9)
        self.assertEqual(self.engine.light, 'Infravermelho ligado')
        run(FRAME, 2)
        self.assertEqual(self.engine.light, 'Luminosidade normal')
        run(dim, 11)
        self.assertEqual(self.engine.light, 'Luminosidade baixa')

    def test_minute_log_shows_the_bright_part_and_the_faces_brightness(self):
        half_dark = np.zeros_like(FRAME)
        half_dark[:] = (30, 42, 54)  # corredor apagado
        half_dark[:, half_dark.shape[1] // 2:] = (144, 156, 168)  # sala clara
        self.detector.faces = []
        self.now += 0.25
        self.engine.process(half_dark, self.now)
        report = self.engine.stats_report(self.engine._stats_since + 61)
        self.assertIn('brilho=97 ', report)  # a média mistura as duas metades
        self.assertIn('brilho_claro=156 ', report)  # a parte clara, esteja onde estiver
        self.assertIn('brilho_rosto=- ', report)  # sem rosto no minuto
        face = FakeFace(100, 100)
        self.detector.faces = [face]
        self.recognizer.embeddings = {float(face.landmarks[0][0]): self.learnable()}
        self.now += 0.25
        self.engine.process(half_dark, self.now)
        report = self.engine.stats_report(self.engine._stats_since + 61)
        self.assertIn('brilho_rosto=42 ', report)  # o rosto está no corredor apagado

    def test_brightness_around_100_does_not_flip_the_light(self):
        self.detector.faces = []
        def frame(brightness):
            image = np.zeros_like(FRAME)
            image[:] = (brightness - 12, brightness, brightness + 12)  # colorida, com esse brilho
            return image
        def run(brightness, seconds):
            for _ in range(int(seconds / 0.25)):
                self.now += 0.25
                self.engine.process(frame(brightness), self.now)
        run(110, 2)
        self.assertEqual(self.engine.light, 'Luminosidade normal')
        for b in (99, 102, 98, 101, 97, 103) * 3:  # manhã oscilando em volta de 100, 15 s de cada lado
            run(b, 15)
            self.assertEqual(self.engine.light, 'Luminosidade normal')
            self.assertFalse(self.engine.night)  # amostras continuam no conjunto de luz normal
        run(90, 11)  # escureceu de verdade
        self.assertEqual(self.engine.light, 'Luminosidade baixa')
        for b in (99, 102, 98, 104):
            run(b, 15)
            self.assertEqual(self.engine.light, 'Luminosidade baixa')
        run(108, 11)
        self.assertEqual(self.engine.light, 'Luminosidade normal')

    def test_with_a_day_reference_the_light_follows_the_bright_part(self):
        self.detector.faces = []
        self.engine.light_reference.days = {'2026-11-30': [150.0] * 60}  # parte clara de dia: 150
        def frame(value):
            image = np.zeros_like(FRAME)
            image[:] = (value - 12, value, value + 12)  # colorida, uniforme: média = parte clara
            return image
        def run(value, seconds):
            for _ in range(int(seconds / 0.25)):
                self.now += 0.25
                self.engine.process(frame(value), self.now)
        run(100, 11)  # 67% da referência: com a média fixa (abaixo de 105) isso oscilava
        self.assertEqual(self.engine.light, 'Luminosidade normal')
        run(135, 11)  # fim de tarde, ~90% da referência
        self.assertEqual(self.engine.light, 'Luminosidade normal')
        run(85, 11)  # 57%: escureceu de verdade
        self.assertEqual(self.engine.light, 'Luminosidade baixa')
        run(100, 11)  # 67%: no meio da faixa, fica como estava
        self.assertEqual(self.engine.light, 'Luminosidade baixa')
        run(110, 11)  # 73%
        self.assertEqual(self.engine.light, 'Luminosidade normal')

    def test_the_minute_log_feeds_the_day_reference_without_infrared(self):
        self.detector.faces = []
        self.assertIsNone(self.engine.light_reference.value)
        # meio-dia: com a hora de agora, os 31 minutos passavam da meia-noite e se dividiam em dois dias
        self.engine._stats_since = time.mktime((2026, 6, 15, 12, 0, 0, 0, 0, -1))
        for minute in range(31):
            for _ in range(4):
                self.now += 0.25
                self.engine.process(FRAME, self.now)
                self.engine.process(DARK, self.now)  # infravermelho: fica fora da referência
            report = self.engine.stats_report(self.engine._stats_since + 61)
        self.assertAlmostEqual(self.engine.light_reference.value, float(np.percentile(FRAME.mean(axis=2), 75)), 0)
        self.assertIn('referencia=', report)

    def test_guided_capture_ignores_frames_with_two_faces(self):
        weak, seen_here = self.guided_setup()
        self.hub.start_guided(weak.id, self.now)
        stranger = random_person()
        for _ in range(130):
            self.now += 0.25
            faces = [FakeFace(100, 100), FakeFace(400, 100)]
            self.detector.faces = faces
            self.recognizer.embeddings = {float(faces[0].landmarks[0][0]): sample_of(seen_here, 0.02),
                                          float(faces[1].landmarks[0][0]): sample_of(stranger, 0.02)}
            self.engine.process(FRAME, self.now)
            self.hub.tick(self.now)
        self.assertEqual(len(weak.prototypes), 1)
        self.assertIn('nada guardado', self.hub.guided.status)

    def test_guided_capture_ignores_another_known_person(self):
        weak, _seen_here = self.guided_setup()
        self.hub.start_guided(weak.id, self.now)
        for _ in range(130):
            self.step(FakeFace(100, 100), sample_of(self.ana))
            self.hub.tick(self.now)
        self.assertEqual(len(weak.prototypes), 1)

    def test_guided_capture_needs_an_id(self):
        self.assertIn('Escolha um ID', self.hub.start_guided('', self.now))

    def test_guided_capture_can_be_cancelled(self):
        weak, seen_here = self.guided_setup()
        self.hub.start_guided(weak.id, self.now)
        for _ in range(20):
            self.step(FakeFace(100, 100), sample_of(seen_here, 0.02))
            self.hub.tick(self.now)
        self.assertIn('rostos descartados, nada guardado', self.hub.cancel_guided())
        self.assertFalse(self.hub.guided.active)
        self.assertEqual(len(weak.prototypes), 1)
        self.assertIn('Nenhum', self.hub.cancel_guided())

    def test_guided_capture_can_be_stopped_keeping_what_was_collected(self):
        weak, seen_here = self.guided_setup()
        self.hub.start_guided(weak.id, self.now)
        for _ in range(20):  # 5 s de 30 (40 amostras encerrariam sozinho)
            self.step(FakeFace(100, 100), sample_of(seen_here, 0.02))
            self.hub.tick(self.now)
        self.assertTrue(self.hub.guided.active)
        self.assertRegex(self.hub.stop_guided(), r'Cleo: \d+ rostos bons em \d+ s\. Luminosidade normal: \d+ amostras? aceitas?')
        self.assertFalse(self.hub.guided.active)
        self.assertGreater(len(weak.prototypes), 1)
        self.assertIn('Nenhum', self.hub.stop_guided())

    def test_guided_capture_counts_down_every_second(self):
        weak, _seen_here = self.guided_setup()
        guided = self.hub.guided
        self.assertEqual(guided.remaining(self.now), '—')
        self.hub.start_guided(weak.id, self.now)
        self.assertEqual([guided.remaining(self.now + s) for s in (0, 1, 2.5)], ['30 s', '29 s', '28 s'])
        self.assertNotIn('faltam', self.hub.tick(self.now))  # o resultado fica curto (cabe no celular)

    def guided_track(self, track_id):
        return type('T', (), {'id': track_id})()

    def test_guided_capture_follows_the_person_when_the_track_is_lost(self):
        weak, _seen_here = self.guided_setup()
        guided = self.hub.guided
        guided.start(weak, self.now)
        emb = random_person()
        self.assertTrue(guided.offer(self.guided_track(1), emb, True, 1, None, 'no ambiente Sala', now=self.now))
        # outra trilha logo em seguida, com a da pessoa ainda à vista: não entra
        self.assertFalse(guided.offer(self.guided_track(2), emb, True, 1, None, 'no ambiente Sala', now=self.now + 1))
        # a trilha da pessoa sumiu (câmera girou): o próximo rosto bom sozinho vira a trilha
        self.assertTrue(guided.offer(self.guided_track(2), emb, True, 1, None, 'no ambiente Sala', now=self.now + 5))
        self.assertFalse(guided.offer(self.guided_track(1), emb, True, 1, None, 'no ambiente Sala', now=self.now + 5.5))
        self.assertEqual(len(guided.capture.samples), 2)

    def guided_with(self, qualities, already, night=False):
        """Junta um rosto por nota numa pessoa que já tem `already` amostras de luz normal; devolve (pessoa, resultado)."""
        weak, _seen_here = self.guided_setup()
        cleo = weak.prototypes[0]
        weak.prototypes = [cleo] + [sample_of(cleo, 0.04) for _ in range(already - 1)]
        weak.night_prototypes = []
        self.hub.guided.start(weak, self.now)
        for q in qualities:
            face = with_info(sample_of(cleo, 0.04), SampleInfo('Sala', 1e9, yaw=0.0, quality=q))
            self.hub.guided.offer(self.guided_track(1), face, True, 1, None, 'no ambiente Sala', night, self.now)
        return weak, self.hub.guided.stop()

    def test_guided_capture_refuses_very_low_quality_when_there_are_enough_samples(self):
        person, message = self.guided_with([0.0, 0.09, 0.10, 0.3, 0.5, None], ENOUGH_SAMPLES)
        self.assertIn('recusadas: 2 com nota abaixo de 0,10', message)
        kept = [i.quality for i in map(info_of, person.prototypes) if i is not None]
        self.assertTrue(kept)
        self.assertTrue(all(q is None or q >= 0.10 for q in kept), kept)

    def test_guided_message_tells_how_many_old_ones_gave_their_place(self):
        weak, _seen_here = self.guided_setup()
        # 0,7: com 0,8, um rosto às vezes ficava quase igual à média dos quatro e não entrava, como deve ser
        old = [with_similarity(weak.prototypes[0], 0.7) for _ in range(4)]
        weak.prototypes = [weak.prototypes[0], *old]
        self.hub.guided.start(weak, self.now)
        for e in old:
            face = with_info(with_similarity(e, 0.95), SampleInfo('Sala', 1e9, yaw=0.0, quality=0.3))
            self.hub.guided.offer(self.guided_track(1), face, True, 1, None, 'no ambiente Sala', False, self.now)
        self.assertIn('no lugar de piores ou repetidas (4 de formato antigo)', self.hub.guided.stop())

    def test_learning_renews_an_old_sample(self):
        ana = self.gallery.by_name('Ana')
        old = with_similarity(self.ana, 0.7)
        ana.prototypes = [ana.prototypes[0], old]
        near = with_similarity(old, 0.95)
        with mock.patch.object(self.quality, 'angles', return_value=(0.0, 0.0)):
            for _ in range(8):
                self.step(FakeFace(100, 100), near)
        self.assertFalse(any(p is old for p in ana.prototypes))
        self.engine.pause()
        self.assertIn('no lugar de 1 de formato antigo', str(taken(self.engine)))

    def test_guided_capture_takes_any_quality_when_there_are_few_samples(self):
        person, message = self.guided_with([0.0, 0.01, 0.02, 0.09], ENOUGH_SAMPLES - 1)
        self.assertNotIn('nota abaixo', message)
        self.assertGreater(len(person.prototypes), ENOUGH_SAMPLES - 1)
        # cada luz conta à parte: muitas de luz normal não fecham a porta para as primeiras de pouca luz
        person, message = self.guided_with([0.0, 0.01, 0.02, 0.09], ENOUGH_SAMPLES, night=True)
        self.assertNotIn('nota abaixo', message)
        self.assertTrue(person.night_prototypes)

    def test_guided_capture_stores_nothing_when_all_are_too_weak(self):
        for last, tail in ((0.05, 'recusadas: 4 com nota abaixo de 0,10.'),
                           (0.4, 'recusadas: 3 com nota abaixo de 0,10; 1 rosto restante, pouco para guardar.')):
            with self.subTest(last=last):
                person, message = self.guided_with([0.0, 0.01, 0.02, last], ENOUGH_SAMPLES)
                self.assertIn('Luminosidade normal: nada guardado; ' + tail, message)
                self.assertEqual(len(person.prototypes), ENOUGH_SAMPLES)

    def test_guided_capture_stores_each_face_in_the_set_of_its_own_light(self):
        weak, _seen_here = self.guided_setup()
        guided = self.hub.guided
        guided.start(weak, self.now)
        cleo = weak.prototypes[0]
        for i in range(12):  # metade na parte clara, metade no corredor escuro
            guided.offer(self.guided_track(1), sample_of(cleo, 0.04), True, 1, None, 'no ambiente Sala', i % 2 == 1, self.now)
        message = guided.stop()
        self.assertIn('Luminosidade normal: 6 amostras aceitas (6 sem ângulo)', message)
        self.assertIn('Luminosidade baixa: 6 amostras aceitas', message)
        self.assertGreater(len(weak.prototypes), 1)
        self.assertGreaterEqual(len(weak.night_prototypes), 1)

    def guided_turned(self, poses, qualities=None, start=0.0):
        """Juntar amostras vendo primeiro 4 rostos com `start` graus e depois um de lado para cada pose."""
        weak, _ = self.guided_setup()
        cleo = weak.prototypes[0]
        self.hub.start_guided(weak.id, self.now)
        for yaw, q in [(start, 0.5)] * 4 + list(zip(poses, qualities or [0.5] * len(poses), strict=True)):
            self.quality.pose, self.quality.face_q = (0.0, float(yaw)), q
            self.step(FakeFace(100, 100, frontal=abs(yaw) <= 25), sample_of(cleo, 0.04))
        return weak, self.hub.stop_guided()

    def test_guided_capture_takes_turned_faces_of_both_sides(self):
        weak, message = self.guided_turned([-50, -35, 35, 58])
        sides = [side_of(p) for p in weak.prototypes]
        self.assertGreaterEqual(sides.count('virado para a direita'), 2)
        self.assertGreaterEqual(sides.count('virado para a esquerda'), 2)
        self.assertIn('8 rostos bons', message)
        self.assertIn('Nenhum rosto descartado', message)

    def test_guided_capture_says_why_a_turned_face_was_refused(self):
        _weak, message = self.guided_turned([-75, 40, 70], [0.5, 0.2, 0.5])
        self.assertIn('4 rostos bons', message)
        self.assertIn('2 virados demais para o lado, 1 de lado e sem qualidade (borrados ou escuros)', message)

    def test_guided_capture_never_starts_with_a_turned_face(self):
        weak, _ = self.guided_setup()
        guided, face = self.hub.guided, random_person()
        guided.start(weak, self.now)
        offer = lambda track, reliable, known=None, after=0.0: guided.offer(  # noqa: E731
            self.guided_track(track), face, reliable, 1, known, 'no ambiente Sala', now=self.now + after, flaw=None)
        self.assertFalse(offer(1, False))
        self.assertTrue(offer(1, True))
        self.assertTrue(offer(1, False))  # a pessoa virou o rosto na mesma trilha
        self.assertFalse(offer(2, False, after=1))
        self.assertFalse(offer(2, False, after=9))  # a trilha se perdeu: só um rosto de frente a retoma
        self.assertTrue(offer(3, False, 'Cleo', after=9))  # o App já sabe que é ela
        self.assertEqual(len(guided.capture.samples), 3)
        self.assertEqual(guided.capture.refused['de lado antes do primeiro rosto de frente'], 2)

    def test_turned_faces_stay_out_of_everything_but_the_guided_capture(self):
        self.quality.pose = (0.0, 40.0)
        self.assertFalse(self.engine._reliable(FakeFace(100, 100, frontal=False)))
        with mock.patch.object(self.engine, '_measured') as measured:
            for _ in range(5):
                self.step(FakeFace(100, 100, frontal=False), random_person())
        measured.assert_not_called()

    def test_the_mean_uses_only_the_front_faces(self):
        a = random_person()
        front = [with_info(sample_of(a, 0.02), SampleInfo('Sala', 1.0, yaw=0.0, quality=0.5)) for _ in range(3)]
        turned = [with_info(with_similarity(a, 0.6), SampleInfo('Sala', 1.0, yaw=45.0, quality=0.5)) for _ in range(6)]
        chosen = self.gallery.select_prototypes(front + turned)
        self.assertGreater(float(chosen[0] @ a), 0.95)
        self.assertEqual(side_of(chosen[0]), 'de frente')
        self.assertTrue(all(side_of(e) == 'virado para a esquerda' for e in self.gallery.select_prototypes(turned)))

    def test_guided_capture_explains_the_time_and_what_was_refused(self):
        weak, _seen_here = self.guided_setup()
        guided, track = self.hub.guided, self.guided_track(1)
        guided.set_duration(120)
        guided.start(weak, self.now)
        guided.tick(self.now + 14)
        message = guided.stop()  # parou antes do tempo: vale o que passou, não os 120 s escolhidos
        self.assertIn('0 rostos bons em 14 s (mínimo 4), nada guardado. Nenhum rosto apareceu na câmera.', message)
        guided.start(weak, self.now)
        emb = random_person()
        guided.offer(track, emb, False, 1, None, 'no ambiente Sala', now=self.now)
        guided.offer(track, emb, True, 1, None, 'no ambiente Sala', now=self.now)
        guided.offer(track, emb, False, 1, None, 'no ambiente Sala', now=self.now)
        guided.offer(track, emb, True, 2, None, 'no ambiente Sala', now=self.now)
        guided.offer(track, emb, True, 1, 'Ana', 'no ambiente Sala', now=self.now)
        guided.offer(track, emb, True, 1, None, 'no ambiente Escritório', now=self.now)  # outra câmera não conta
        message = guided.stop()
        self.assertIn('1 rosto bom em', message)
        self.assertIn('Rostos descartados: 2 pequenos ou incertos, 1 com mais de um rosto na imagem, '
                      '1 de outra pessoa cadastrada.', message)

    def test_guided_capture_takes_any_track_recognized_as_the_person(self):
        weak, _seen_here = self.guided_setup()
        guided = self.hub.guided
        guided.start(weak, self.now)
        emb = random_person()
        self.assertTrue(guided.offer(self.guided_track(1), emb, True, 1, None, 'no ambiente Sala', now=self.now))
        for t in range(2, 6):  # trilhas novas, todas reconhecidas como a Cleo
            self.assertTrue(guided.offer(self.guided_track(t), emb, True, 1, 'Cleo', 'no ambiente Sala', now=self.now + 0.5))
        self.assertFalse(guided.offer(self.guided_track(9), emb, True, 1, 'Ana', 'no ambiente Sala', now=self.now + 9))
        self.assertEqual(len(guided.capture.samples), 5)

    def test_guided_capture_uses_the_chosen_duration(self):
        weak, seen_here = self.guided_setup()
        self.hub.guided.set_duration(10)
        self.assertIn('por 10 s', self.hub.start_guided(weak.id, self.now))
        for _ in range(44):  # 11 s
            self.step(FakeFace(100, 100), sample_of(seen_here, 0.02))
            self.hub.tick(self.now)
        self.assertFalse(self.hub.guided.active)
        self.assertRegex(self.hub.guided.status, r'Cleo: \d+ rostos bons em \d+ s\. Luminosidade normal: \d+ amostras? aceitas?')
        self.hub.guided.set_duration(999)
        self.assertEqual(self.hub.guided.duration, 360)


class EconomyTest(unittest.TestCase):
    """Pessoa já reconhecida: reconhecimento só a cada 2 s e detecção calma sem movimento."""

    setUp = EngineTest.setUp
    tearDown = EngineTest.tearDown
    leave = EngineTest.leave

    def settings(self):
        return Settings()  # recheck_interval=2, steady_interval=1

    moving = False  # alterna a imagem a cada quadro: alguém se mexendo (detecção em todo quadro)

    def frame(self, faces_embs, seconds=0.25, image=None):
        """Um quadro com esses (rosto, embedding); devolve o resultado do motor."""
        if image is None:
            image = FRAME if not self.moving or self.engine.stats['frames'] % 2 else MOVED
        self.now += seconds
        self.detector.faces = [f for f, _ in faces_embs]
        self.recognizer.embeddings = {float(f.landmarks[0][0]): e for f, e in faces_embs}
        return self.engine.process(image, self.now)

    def recognitions(self):
        return self.engine.stats['faces']

    def test_recognized_person_is_rechecked_every_2_seconds(self):
        self.moving, ana = True, FakeFace(100, 100)
        self.frame([(ana, sample_of(self.ana))])
        self.assertEqual(self.recognitions(), 1)
        for _ in range(7):  # 1,75 s: só acompanha
            [view] = self.frame([(ana, sample_of(self.ana))]).faces
            self.assertEqual((view.title, view.known), ('Ana', True))
        self.assertEqual(self.recognitions(), 1)
        self.assertEqual(self.engine.stats['followed'], 7)
        self.frame([(ana, sample_of(self.ana))])  # 2 s: confere de novo
        self.assertEqual(self.recognitions(), 2)
        self.assertEqual(self.engine.presence.update(self.now).text, 'Ana')

    def test_open_new_person_offer_does_not_stop_following(self):
        # pessoa nova em aberto (de outra câmera): quem já foi reconhecido segue só acompanhado
        other_room = Presence(20)
        self.engine.enrollment.candidate = Candidate(track_id=-1, seen=self.now, presence=other_room)
        self.moving, ana = True, FakeFace(100, 100)
        self.frame([(ana, sample_of(self.ana))])
        for _ in range(7):
            self.frame([(ana, sample_of(self.ana))])
        self.assertEqual(self.recognitions(), 1)
        self.assertEqual(self.engine.stats['followed'], 7)
        self.engine.enrollment.candidate = None

    def test_guided_capture_in_another_room_does_not_stop_following(self):
        # Juntar amostras em outro ambiente: aqui quem já foi reconhecido segue só acompanhado
        guided = self.engine.guided
        guided.start(self.engine.gallery.identities[0], self.now, 'no outro ambiente')
        self.moving, ana = True, FakeFace(100, 100)
        for _ in range(8):
            self.frame([(ana, sample_of(self.ana))])
        self.assertEqual((self.recognitions(), self.engine.stats['followed']), (1, 7))
        guided.capture.where = self.engine.camera.in_room  # no ambiente desta câmera: reconhece sempre
        for _ in range(3):
            self.frame([(ana, sample_of(self.ana))])
        self.assertEqual(self.recognitions(), 4)
        guided.cancel()

    def test_followed_frames_count_in_the_passage(self):
        ana = FakeFace(100, 100)
        for _ in range(6):
            self.frame([(ana, sample_of(self.ana))])
        [passage] = self.leave()
        self.assertEqual((passage['resultado'], passage['quadros']), ('Ana', 6))

    def profile_reading(self):
        """Ana de perfil: sempre a mesma leitura (com um sorteio por quadro, a média dos quadros acertaria o nome)."""
        if not hasattr(self, 'reading'):
            self.reading = with_similarity(self.ana, 0.4)
        return self.reading

    def doubtful(self, quadros, x=lambda i: 100):
        """Quadros de perfil, sem certeza de quem é; devolve quantos foram reconhecidos."""
        before = self.recognitions()
        for i in range(quadros):
            self.frame([(FakeFace(x(i), 100, frontal=False), self.profile_reading())])
        return self.recognitions() - before

    def still_in_profile(self):
        """Ana reconhecida e depois parada de perfil, com as leituras já espaçadas."""
        self.moving = True
        self.frame([(FakeFace(100, 100), sample_of(self.ana))])
        for _ in range(200):  # o quadro de frente leva um tempo, que varia, para sair da média
            self.doubtful(1)
            if self.engine.stats['waited']:
                break
        self.assertGreater(self.engine.stats['waited'], 0)
        self.frame([(FakeFace(100, 100, frontal=False), self.profile_reading())], seconds=1.0)

    def test_recognized_person_still_in_profile_is_retried_once_a_second(self):
        self.still_in_profile()
        self.assertEqual(self.doubtful(40), 10)  # 10 s: antes eram 40
        self.assertEqual(self.engine.stats['detections'], self.engine.stats['frames'])  # a procura não diminui

    def test_person_walking_in_profile_is_never_delayed(self):
        # passa andando sem olhar para a câmera, ainda sem nome: toda detecção tenta reconhecer
        self.moving = True
        self.assertEqual(self.doubtful(24, x=lambda i: 100 + 40 * i), 24)
        self.assertEqual(self.engine.stats['waited'], 0)

    def test_unrecognized_person_still_in_profile_is_never_delayed(self):
        self.moving = True
        self.assertEqual(self.doubtful(24), 24)

    def test_recognized_person_who_starts_walking_is_not_delayed(self):
        self.still_in_profile()
        self.assertEqual(self.doubtful(12, x=lambda i: 130 + 30 * i), 12)

    def test_someone_else_walking_by_is_recognized_at_once(self):
        self.still_in_profile()
        ana, bia = FakeFace(100, 100, frontal=False), FakeFace(500, 100, frontal=False)
        result = self.frame([(ana, self.profile_reading()), (bia, sample_of(self.bia))])
        self.assertIn('Bia', [v.title for v in result.faces])

    def test_turning_to_the_camera_is_read_at_once(self):
        self.still_in_profile()
        for _ in range(12):  # a certeza vem da média com os quadros de perfil: pode levar alguns quadros
            before = self.recognitions()
            [view] = self.frame([(FakeFace(100, 100), sample_of(self.ana))]).faces
            self.assertEqual(self.recognitions() - before, 1)  # nenhum deles espera
            sure = [t.name for t in self.engine.tracker.tracks if t.confirmed_at]  # a mesma trilha ou uma nova
            if sure:
                break
        self.assertEqual((view.title, view.known, sure), ('Ana', True, ['Ana']))

    def test_waiting_does_not_keep_the_person_in_the_room(self):
        self.still_in_profile()
        self.doubtful(40)  # passa o prazo do nome herdado (10 s)
        seen = dict(self.engine.presence.seen)
        self.doubtful(12)
        self.assertGreater(self.engine.stats['waited'], 0)
        self.assertEqual(self.engine.presence.seen, seen)

    def test_guided_capture_never_waits(self):
        self.still_in_profile()
        self.engine.guided.start(self.gallery.identities[0], self.now, self.engine.camera.in_room)
        self.assertEqual(self.doubtful(8), 8)
        self.engine.guided.cancel()

    def test_new_person_beside_a_recognized_one_is_recognized_at_once(self):
        ana, bia = FakeFace(100, 100), FakeFace(400, 100)
        self.frame([(ana, sample_of(self.ana))])
        result = self.frame([(ana, sample_of(self.ana)), (bia, sample_of(self.bia))])
        self.assertEqual(sorted(v.title for v in result.faces), ['Ana', 'Bia'])
        self.assertEqual(self.recognitions(), 2)  # Ana acompanhada, Bia reconhecida

    def test_stranger_in_front_of_a_recognized_person_is_recognized_at_once(self):
        self.frame([(FakeFace(100, 100), sample_of(self.ana))])
        # outra pessoa no mesmo lugar, mais perto da câmera (rosto bem maior)
        [view] = self.frame([(FakeFace(90, 90, 180), random_person())]).faces
        self.assertNotEqual(view.title, 'Ana')
        self.assertFalse(view.known)

    def test_stranger_taking_the_same_place_is_caught_at_the_next_check(self):
        self.moving = True
        self.frame([(FakeFace(100, 100), sample_of(self.ana))])
        stranger, titles = random_person(), []
        for _ in range(8):  # mesmo lugar e mesmo tamanho: herda o nome até a próxima conferência
            titles.append(self.frame([(FakeFace(104, 100), stranger)]).faces[0].title)
        self.assertEqual(titles[0], 'Ana')
        self.assertNotEqual(titles[-1], 'Ana')

    def test_detection_slows_down_with_everyone_recognized_and_nothing_moving(self):
        ana = FakeFace(100, 100)
        for _ in range(12):  # 3 s: o primeiro quadro conta como movimento
            self.frame([(ana, sample_of(self.ana))])
        before = self.engine.stats['detections']
        for _ in range(16):  # 4 s parados: uma detecção por segundo
            self.frame([(ana, sample_of(self.ana))])
        self.assertEqual(self.engine.stats['detections'] - before, 4)
        self.assertEqual(self.engine.presence.update(self.now).text, 'Ana')
        self.assertTrue(self.frame([(ana, sample_of(self.ana))], image=MOVED).detected)  # mexeu: na hora
        self.assertTrue(self.frame([(ana, sample_of(self.ana))]).detected)

    def test_unrecognized_face_keeps_detection_fast(self):
        stranger = FakeFace(100, 100)
        for _ in range(12):
            self.frame([(stranger, random_person())])
        before = self.engine.stats['detections']
        for _ in range(8):
            self.frame([(stranger, random_person())])
        self.assertEqual(self.engine.stats['detections'] - before, 8)


class TwoRoomsTest(unittest.TestCase):
    """Duas câmeras com a galeria e o cadastro em comum."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        directory = Path(self.tmp.name)
        self.gallery = open_gallery(directory)
        self.ana = random_person()
        self.gallery.enroll([sample_of(self.ana) for _ in range(8)], 'Ana')
        self.detector, self.recognizer = FakeDetector(), FakeRecognizer()
        settings = Settings(cameras=[CameraConfig('Sala', 'a'), CameraConfig('Escritório', 'b')])
        self.hub = Hub(settings, self.gallery, self.detector, self.recognizer, FakeQuality(), FakeLiveness())
        self.sala, self.escritorio = self.hub.engines
        self.now = 1000.0

    def tearDown(self):
        self.tmp.cleanup()

    def step(self, engine, emb, seconds=0.25):
        self.now += seconds
        face = FakeFace(100, 100)
        self.detector.faces = [face]
        self.recognizer.embeddings = {float(face.landmarks[0][0]): emb}
        view = engine.process(FRAME, self.now).faces[0]
        self.hub.tick()
        return view

    def test_presence_is_per_room(self):
        self.step(self.escritorio, sample_of(self.ana))
        self.assertEqual(self.escritorio.presence.update(self.now).text, 'Ana')
        self.assertEqual(self.sala.presence.update(self.now).text, 'Ninguém')

    def test_new_person_seen_in_one_room_is_enrolled_once_for_all(self):
        bia = random_person()
        for _ in range(16):  # 4 s no escritório: abre a oferta
            self.step(self.escritorio, sample_of(bia))
        self.assertIsNotNone(self.hub.enrollment.candidate)
        self.assertEqual(self.escritorio.presence.update(self.now).text, 'Desconhecido')
        self.hub.enrollment.candidate.photo, self.hub.enrollment.candidate.photo_score = b'jpeg', 300.0
        self.assertTrue(self.hub.enroll('Bia'), self.hub.enrollment.status)
        self.assertEqual(self.escritorio.presence.update(self.now).text, 'Bia')
        self.now += 30  # Bia sai do escritório e entra na sala: já é conhecida lá
        self.assertEqual(self.step(self.sala, sample_of(bia)).title, 'Bia')

    def test_track_numbers_are_unique_between_rooms(self):
        self.step(self.sala, random_person())
        self.step(self.escritorio, random_person())
        ids = [t.id for e in self.hub.engines for t in e.tracker.tracks]
        self.assertEqual(len(ids), len(set(ids)))

    def test_known_person_in_another_room_does_not_cancel(self):
        dark_ana = with_similarity(self.gallery.by_name('Ana').prototypes[0], 0.3)
        for _ in range(20):
            self.step(self.escritorio, dark_ana)
        self.assertIsNotNone(self.hub.enrollment.candidate)
        self.step(self.sala, sample_of(self.ana))
        self.assertIsNotNone(self.hub.enrollment.candidate)

    def offer_in_sala(self):
        for _ in range(16):
            self.step(self.sala, sample_of(self.bia, 0.01))
        self.hub.enrollment.candidate.photo, self.hub.enrollment.candidate.photo_score = b'jpeg', 300.0

    def test_known_person_seen_again_in_another_room_keeps_the_offer(self):
        self.bia = random_person()
        self.offer_in_sala()
        for _ in range(3):  # Ana trabalha no escritório: vira o rosto, some e volta
            self.now += 60
            self.step(self.escritorio, sample_of(self.ana))
        self.assertTrue(self.hub.enrollment.active)
        self.assertTrue(self.hub.enroll('Bia'), self.hub.enrollment.status)
        self.assertEqual(self.gallery.by_name('Bia').name, 'Bia')

    def test_known_person_arriving_in_the_same_room_still_closes_the_offer(self):
        self.bia = random_person()
        self.offer_in_sala()
        self.now += 60
        self.step(self.sala, sample_of(self.ana))
        self.assertIsNone(self.hub.enrollment.candidate)

    def test_offer_speeds_up_only_its_room_and_not_for_long(self):
        self.bia = random_person()
        self.offer_in_sala()
        enrollment = self.hub.enrollment
        self.assertTrue(enrollment.awaited_in(self.sala.presence, self.now + 59))
        self.assertFalse(enrollment.awaited_in(self.escritorio.presence, self.now))
        self.assertFalse(enrollment.awaited_in(self.sala.presence, self.now + 61))
        self.assertIsNotNone(enrollment.candidate)  # e a oferta continua

    def test_lookalike_arriving_in_another_room_later_cancels(self):
        dark_ana = with_similarity(self.gallery.by_name('Ana').prototypes[0], 0.3)
        for _ in range(20):
            self.step(self.escritorio, dark_ana)
        self.hub.enrollment.candidate.photo, self.hub.enrollment.candidate.photo_score = b'jpeg', 300.0
        self.now += 60
        self.step(self.sala, sample_of(self.ana))
        self.assertIsNone(self.hub.enrollment.candidate)
        self.assertEqual([i for i in self.gallery.identities if i.name is None], [])

    def test_guided_capture_only_watches_the_chosen_camera(self):
        cleo = self.gallery.enroll([random_person()], 'Cleo')
        stranger = random_person()  # sozinho no escritório, antes da Cleo aparecer na sala
        seen_here = with_similarity(cleo.prototypes[0], 0.3)
        def frame(engine, emb):
            self.now += 0.25
            face = FakeFace(100, 100)
            self.detector.faces = [face]
            self.recognizer.embeddings = {float(face.landmarks[0][0]): emb}
            engine.process(FRAME, self.now)
            self.hub.tick(self.now)
        self.assertIn('no ambiente Sala', self.hub.start_guided(cleo.id, self.now, room='Sala'))
        for _ in range(8):
            frame(self.escritorio, sample_of(stranger, 0.02))
        self.assertTrue(self.hub.guided.active)
        self.assertEqual(self.hub.guided.capture.samples, [])
        for _ in range(130):
            frame(self.sala, sample_of(seen_here, 0.02))
        self.assertRegex(self.hub.guided.status, r'Cleo: \d+ rostos bons em \d+ s\. Luminosidade normal: \d+ amostras? aceitas?')
        self.assertTrue(all(float(normalize(p) @ normalize(stranger)) < 0.5 for p in cleo.prototypes))

    def test_guided_capture_refuses_an_unknown_camera(self):
        self.assertIn('não existe', self.hub.start_guided(self.gallery.by_name('Ana').id, self.now, room='Cozinha'))
        self.assertFalse(self.hub.guided.active)

    def test_rename_reaches_every_room(self):
        self.step(self.sala, sample_of(self.ana))
        self.step(self.escritorio, sample_of(self.ana))
        ana = self.gallery.by_name('Ana')
        self.assertIn('agora se chama', self.hub.rename(ana.id, 'Ana Paula'))
        self.assertEqual(self.sala.presence.update(self.now).text, 'Ana Paula')
        self.assertEqual(self.escritorio.presence.update(self.now).text, 'Ana Paula')


if __name__ == '__main__':
    unittest.main()


class CameraMotionTest(unittest.TestCase):
    """Sensor de movimento da própria câmera (do HA): acelera e economiza."""

    setUp = EngineTest.setUp
    tearDown = EngineTest.tearDown

    def settings(self):
        return Settings(cameras=[CameraConfig('Sala', 'a', motion_entity='binary_sensor.sala_motion_alarm')], idle_interval=0.5)

    def empty_frames(self, seconds):
        self.detector.faces = []
        before = self.engine.stats['detections']
        for _ in range(int(seconds / 0.25)):
            self.now += 0.25
            self.engine.process(FRAME, self.now)
        return self.engine.stats['detections'] - before

    def test_without_the_sensor_the_app_saves_by_itself_in_a_still_image(self):
        self.empty_frames(7)  # 6 s no modo rápido depois do primeiro quadro
        self.assertEqual(self.empty_frames(2), 4)  # ainda não está parada há 10 s: a cada 0,5 s
        self.empty_frames(6)
        self.assertEqual(self.empty_frames(20), 4)
        self.assertIn('economia=', self.engine.stats_report(self.engine._stats_since + 61))

    def test_without_the_sensor_a_small_change_searches_at_once(self):
        self.empty_frames(15)
        while not self.empty_frames(0.25):
            pass
        self.empty_frames(1)
        changed = FRAME.copy()
        changed[200:240, 300:340] = 255 - changed[200:240, 300:340]
        before = self.engine.stats['detections']
        self.now += 0.25
        self.engine.process(changed, self.now)
        self.assertEqual(self.engine.stats['detections'], before + 1)
        self.assertGreaterEqual(self.empty_frames(5), 9)  # e segue a cada 0,5 s até a imagem parar de novo

    def test_quiet_camera_saves_detections(self):
        self.engine.set_camera_motion(False, self.now)
        self.empty_frames(15)  # 5 s até começar a economizar, 10 s até a imagem contar como parada
        self.assertEqual(self.empty_frames(20), 4)  # uma a cada 5 s
        self.assertIn('economia=', self.engine.stats_report(self.engine._stats_since + 61))

    def test_small_change_in_a_still_image_searches_at_once(self):
        self.engine.set_camera_motion(False, self.now)
        self.empty_frames(15)
        while not self.empty_frames(0.25):  # até logo depois de uma procura
            pass
        self.empty_frames(1)
        changed = FRAME.copy()
        changed[200:240, 300:340] = 255 - changed[200:240, 300:340]  # menos de 1%: não conta como movimento
        before = self.engine.stats['detections']
        self.now += 0.25
        self.engine.process(changed, self.now)
        self.assertEqual(self.engine.stats['detections'], before + 1)
        for _ in range(20):  # 5 s mudando sem parar: volta ao intervalo de 2,5 s, não a todo quadro
            self.now += 0.25
            self.engine.process(FRAME if _ % 2 else changed, self.now)
        self.assertEqual(self.engine.stats['detections'], before + 3)

    def test_light_is_measured_once_a_second_while_nothing_changes(self):
        self.empty_frames(10)
        with mock.patch.object(self.engine.room_light, 'measure', wraps=self.engine.room_light.measure) as measure:
            self.empty_frames(10)
            self.assertEqual(measure.call_count, 10)
            measure.reset_mock()
            self.now += 0.25
            self.engine.process(DARK, self.now)  # a câmera passou para o infravermelho: vale neste quadro
            measure.assert_called_once()
        self.assertTrue(self.engine.night)

    def test_camera_motion_speeds_up_at_once(self):
        self.engine.set_camera_motion(False, self.now)
        self.empty_frames(10)
        self.engine.set_camera_motion(True, self.now)  # alguém vindo pelo corredor, ainda pequeno
        self.assertEqual(self.empty_frames(2), 8)  # todo quadro, mesmo sem a imagem mudar 4%
        self.assertEqual(self.engine.stats['camera_motion'], 1)

    def blink(self, seconds, x=300):
        """Rosto falso: duas imagens boas a cada 5 s, sempre no mesmo lugar, e nada se mexe."""
        thing, before, seen = random_person(), self.engine.stats['detections'], set()
        for n in range(int(seconds / 0.25)):
            self.now += 0.25
            face = FakeFace(x, 200, 72)
            self.detector.faces = [face] if n % 20 < 6 else []
            self.recognizer.embeddings = {float(face.landmarks[0][0]): sample_of(thing, 0.02)}
            self.engine.process(FRAME, self.now)
            seen.add(self.engine.presence.update(self.now).text)
        return self.engine.stats['detections'] - before, seen

    def test_false_face_in_a_still_empty_room_does_not_speed_up_nor_occupy_it(self):
        self.engine.set_camera_motion(False, self.now)
        self.empty_frames(12)
        self.blink(10)  # a primeira vez ali acelera: pode ser alguém
        searches, seen = self.blink(60)
        self.assertLessEqual(searches, 65)  # uma por segundo, no lugar de quatro
        self.assertEqual(seen, {'Ninguém'})
        self.assertIsNone(self.hub.enrollment.candidate)  # nem soma as aparições até virar oferta

    def test_face_in_a_new_place_speeds_up_even_in_a_still_image(self):
        self.engine.set_camera_motion(False, self.now)
        self.empty_frames(12)
        self.blink(30)
        self.now += 10
        self.blink(3, x=30)  # de noite, quem passa quase não muda a imagem
        self.assertGreater(self.engine.pace.hurry_until, self.now)

    def test_unknown_person_who_stays_keeps_the_search_fast(self):
        self.engine.set_camera_motion(False, self.now)
        self.empty_frames(12)
        person = random_person()

        def stay(seconds):
            before = self.engine.stats['detections']
            for _ in range(int(seconds / 0.25)):
                self.now += 0.25
                face = FakeFace(300, 200, 72)
                self.detector.faces, self.recognizer.embeddings = [face], {float(face.landmarks[0][0]): sample_of(person, 0.02)}
                self.engine.process(FRAME, self.now)
                self.hub.tick(now=self.now)
            return self.engine.stats['detections'] - before

        stay(20)
        self.assertNotEqual(self.engine.presence.update(self.now).text, 'Ninguém')
        self.assertIsNotNone(self.hub.enrollment.candidate)  # e dá para cadastrar
        self.assertEqual(stay(10), 40)

    def test_unnamed_person_already_in_the_room_is_kept_by_a_quick_look(self):
        self.engine.set_camera_motion(False, self.now)
        self.empty_frames(12)
        self.engine.presence.mark_unidentified(self.now)  # já estava ali, sem nome
        _searches, seen = self.blink(60)
        self.assertEqual(seen, {'Alguém não identificado'})

    def test_small_change_in_the_image_is_not_a_still_room(self):
        self.engine.set_camera_motion(False, self.now)
        self.empty_frames(12)
        self.assertTrue(self.engine.pace.calm(self.now))
        self.engine.pace.image_change(0.003, self.now)
        self.assertFalse(self.engine.pace.calm(self.now + 9))
        self.assertTrue(self.engine.pace.calm(self.now + 10))
        self.engine.set_camera_motion(True, self.now + 20)
        self.assertFalse(self.engine.pace.calm(self.now + 60))

    def test_sensor_unavailable_leaves_the_app_deciding_by_itself(self):
        self.engine.set_camera_motion(False, self.now)
        self.empty_frames(15)
        self.engine.set_camera_motion(None, self.now)
        self.assertEqual(self.empty_frames(20), 4)  # a imagem continua parada: segue economizando
