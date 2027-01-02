"""Pessoa confirmada (rigorosa, desligada por padrão) e o prazo do nome herdado com dois streams."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from facerec import confirm
from facerec.config import OPTION_KEYS, Settings
from facerec.engine import NAME_INHERITANCE
from facerec.gallery import MAX_PROTOTYPES
from facerec.hub import Hub
from facerec.refusal_log import MAX_LINES, WINDOW, RefusalLog

from tests.helpers import open_gallery, FakeDetector, FakeFace, FakeLiveness, FakeQuality, FakeRecognizer, random_person, sample_of, with_similarity

STEP = 0.25


def image() -> np.ndarray:
    frame = np.zeros((480, 640, 3), np.uint8)
    frame[:] = (90, 140, 200)
    return frame


class StrictQuality(FakeQuality):
    """Um rosto de verdade, de frente, de adulto; cada teste muda uma coisa."""

    def __init__(self) -> None:
        super().__init__()
        self.pose, self.child = (0.0, 0.0), False

    def angles(self, _frame, _face):
        return self.pose

    def is_child(self, _frame, _face):
        return self.child


class ConfirmTest(unittest.TestCase):
    dual = False

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        directory = Path(tmp.name)
        self.gallery = open_gallery(directory)
        self.ana, self.bia, self.stranger = random_person(), random_person(), random_person()
        self.gallery.enroll([sample_of(self.ana) for _ in range(8)], 'Ana')
        self.gallery.enroll([sample_of(self.bia) for _ in range(8)], 'Bia')
        self.detector, self.recognizer, self.quality, self.liveness = FakeDetector(), FakeRecognizer(), StrictQuality(), FakeLiveness()
        self.settings = Settings(confirm_people=True)
        if self.dual:
            self.settings.cameras[0].detect_source = 'rtsp://cam/sub'
        self.hub = Hub(self.settings, self.gallery, self.detector, self.recognizer, self.quality, self.liveness)
        self.engine = self.hub.engines[0]
        self.now = 1000.0

    def play(self, seconds, person=None, emb=None, face=None, same_image=False, **process):
        """Passa um tempo com o rosto na imagem; devolve as confirmações que saíram."""
        fixed, out = image(), []
        for _ in range(round(seconds / STEP)):
            self.now += STEP
            self.detector.faces = [] if person is None and emb is None else [face or FakeFace(100, 100, 120)]
            if self.detector.faces:
                x = float(self.detector.faces[0].landmarks[0][0])
                self.recognizer.embeddings = {x: emb if emb is not None else sample_of(person)}
            self.engine.process(fixed if same_image else image(), self.now, **process)
            out += self.engine.confirmer.take()
        return out

    def test_confirms_once_per_visit(self):
        found = self.play(4, self.ana)
        self.assertEqual([(c.name, c.room, c.child) for c in found], [('Ana', 'Sala', False)])
        self.assertGreaterEqual(found[0].sim, self.settings.confirm_threshold)
        self.assertEqual(self.play(60, self.ana), [])  # continua ali: não repete
        self.play(confirm.REARM + 1)
        self.assertEqual(len(self.play(4, self.ana)), 1)  # saiu e voltou

    def test_needs_several_frames_and_some_time(self):
        self.assertEqual(self.play(1, self.ana), [])  # quatro quadros
        self.assertEqual(len(self.play(1, self.ana)), 1)

    def test_off_by_default_and_an_option_of_the_app(self):
        self.assertFalse(Settings().confirm_people)
        self.assertIn('confirm_people', OPTION_KEYS)
        self.assertTrue(Settings.from_options({'confirm_people': True}).confirm_people)
        self.settings.confirm_people = False
        self.assertEqual(self.play(5, self.ana), [])
        self.assertEqual(self.engine.confirmer.refused, {})

    def refused(self, reason, **play):
        self.assertEqual(self.play(5, **{'person': self.ana, **play}), [])
        self.assertIn(reason, self.engine.confirmer.refused)
        self.assertIn(f'nao_confirmou=({reason}', self.engine.stats_report(self.now + 1e10))

    def test_presence_accepts_what_the_confirmation_refuses(self):
        prototype = self.gallery.by_name('Ana').prototypes[0]
        self.gallery.by_name('Ana').prototypes = [prototype]
        for _ in range(3):
            self.assertEqual(self.play(2, emb=with_similarity(prototype, 0.56)), [])
        self.assertIn('Ana', self.engine.presence.seen)
        self.assertIn('semelhança', self.engine.confirmer.refused)

    def test_small_face(self):
        self.refused('rosto_pequeno', face=FakeFace(100, 100, 50))

    def test_side_face(self):
        self.refused('rosto_ruim', face=FakeFace(100, 100, 120, frontal=False))

    def test_head_turned(self):
        self.quality.pose = (0.0, 30.0)
        self.refused('ângulo')

    def test_head_down(self):
        self.quality.pose = (40.0, 0.0)
        self.refused('ângulo')

    def test_covered_or_bad_quality(self):
        self.quality.learn_ok = False
        self.refused('qualidade')

    def test_photo_or_screen(self):
        self.liveness.alive = 0.0
        self.refused('prova_de_vida')

    def test_phone_against_the_camera(self):
        self.refused('perto_demais', face=FakeFace(100, 100, 480 / 1.7))  # daí para perto, a tela já enganou

    def test_normal_distance_is_not_too_close(self):
        self.assertTrue(self.play(5, self.ana, face=FakeFace(100, 100, 480 / 2)))

    def test_model_still_loading(self):
        self.liveness.alive = None
        self.refused('sem_prova_de_vida')

    def test_infrared(self):
        with mock.patch('facerec.room_light.RoomLight.infrared', new_callable=mock.PropertyMock, return_value=True):
            self.refused('infravermelho')

    def test_close_second_person(self):
        self.settings.margin = 0.99
        self.refused('margem')

    def test_visitor_without_a_name(self):
        self.gallery.by_name('Ana').name = None
        self.refused('sem_nome')

    def test_child_is_told_not_refused(self):
        self.quality.child = True
        self.assertFalse(self.play(4, self.ana)[0].child)  # no HA, o modelo de idade (83 MB) nem é carregado
        self.play(confirm.REARM + 1)
        self.settings.confirm_age = True
        self.assertTrue(self.play(4, self.ana)[0].child)

    def names(self):
        return [c.name for c in self.engine.confirmer.current(self.now)]

    def test_confirmed_while_in_view_and_shortly_after(self):
        self.play(1, self.ana)
        self.assertEqual(self.names(), [])
        self.play(30, self.ana)
        self.assertEqual(self.names(), ['Ana'])
        self.play(confirm.REARM - 1)
        self.assertEqual(self.names(), ['Ana'])
        self.play(2)
        self.assertEqual(self.names(), [])
        self.assertEqual(self.engine.confirmer.last.name, 'Ana')

    def refusals(self, *args, **kwargs) -> list[str]:
        with mock.patch('facerec.log.log') as log:
            self.play(*args, **kwargs)
        return [c.args[0] for c in log.call_args_list if 'Não confirmou' in c.args[0]]

    def test_refusal_is_logged_with_what_was_measured(self):
        self.liveness.alive, self.quality.pose = 0.4, (-10.0, 5.0)
        lines = self.refusals(1, self.ana)
        self.assertTrue(lines)
        for part in ('prova_de_vida', 'rosto de verdade 40%', 'rosto 120 px em 25% x 33%',
                     'lateral 5° vertical -10°', 'brilho 143'):
            self.assertIn(part, lines[0])

    def test_fall_of_a_confirmation_is_logged(self):
        self.play(3, self.ana)
        self.liveness.alive = 0.0
        self.assertIn('rosto de verdade 0%', self.refusals(3, self.ana)[0])

    def test_logged_refusals_have_a_limit_per_minute(self):
        refusals = RefusalLog(self.quality, self.liveness, 'Sala')
        with mock.patch('facerec.log.log') as log:
            for i in range(MAX_LINES + 10):
                refusals.write(image(), FakeFace(100, 100), 'semelhança', 0.5, 1000.0 + i / 10)
            self.assertEqual(log.call_count, MAX_LINES)
            refusals.write(image(), FakeFace(100, 100), 'semelhança', 0.5, 1000.0 + WINDOW)
            self.assertEqual(log.call_count, MAX_LINES + 1)

    def test_error_in_the_log_does_not_change_the_confirmation(self):
        with mock.patch('facerec.refusal_log.face_brightness', side_effect=RuntimeError('x')):
            self.liveness.alive = 0.4
            self.play(1, self.ana)
            self.liveness.alive = 0.95
            self.assertEqual(len(self.play(3, self.ana)), 1)

    def test_expired_confirmation_does_not_fall_again_when_the_person_returns(self):
        # o primeiro quadro da volta chega à conferência antes de a presença reconhecer a pessoa
        self.assertEqual(len(self.play(4, self.ana)), 1)
        self.play(confirm.REARM + 1)
        confirmer, self.liveness.alive = self.engine.confirmer, 0.3
        with mock.patch('facerec.log.log') as log:
            confirmer.check(image(), FakeFace(100, 100, 120), sample_of(self.ana), 99, self.now, reliable=True,
                            synced=True, infrared=False)
        self.assertFalse([c for c in log.call_args_list if 'não está mais' in c.args[0]])
        self.liveness.alive = 0.95
        self.assertEqual(len(self.play(4, self.ana)), 1)

    def test_turned_off_in_this_camera(self):
        self.play(4, self.ana)
        self.engine.confirmer.turn(False)
        self.assertEqual((self.names(), self.play(5, self.ana)), ([], []))
        self.assertIn('Ana', self.engine.presence.seen)  # a presença não muda
        self.engine.confirmer.turn(True)
        self.assertEqual(len(self.play(4, self.ana)), 1)

    def test_photo_in_the_place_of_the_person_ends_the_confirmation(self):
        self.play(4, self.ana)
        self.liveness.alive = 0.0
        self.play(3, self.ana)  # a foto dela: a próxima conferência já recusa
        self.assertEqual(self.names(), [])
        self.assertIn('Ana', self.engine.presence.seen)  # a presença não muda
        self.assertEqual(self.play(5, self.ana), [])
        self.liveness.alive = 0.95
        self.assertEqual(len(self.play(4, self.ana)), 1)

    def test_frame_where_the_liveness_does_not_count_keeps_the_confirmation(self):
        self.play(4, self.ana)
        self.liveness.alive = 0.0
        self.play(3, self.ana, face=FakeFace(100, 100, 50))  # longe
        self.assertEqual(self.names(), ['Ana'])
        with mock.patch.object(self.liveness, 'score', side_effect=RuntimeError('falhou')):
            self.play(3, self.ana)
        self.assertEqual(self.names(), ['Ana'])

    def unconfirmed(self) -> dict[str, str]:
        return {self.gallery.get(i).name: str(why) for i, why in self.engine.confirmer.unconfirmed(self.now).items()}

    def judge(self, *scores) -> list[str]:
        """Um quadro novo para cada nota, com a Ana já confirmada: quem continua confirmado depois deles."""
        for self.liveness.alive in scores:
            self.now += STEP
            self.engine.confirmer.check(image(), FakeFace(100, 100, 120), sample_of(self.ana), 99, self.now, reliable=True, synced=True, infrared=False)
        return self.names()

    def test_doubtful_proof_does_not_confirm(self):
        self.liveness.alive = 0.7
        self.refused('prova_inconclusiva')
        self.assertEqual(self.unconfirmed(), {'Ana': 'prova de vida inconclusiva'})

    def test_bad_proofs_end_the_confirmation_only_when_they_repeat(self):
        for bad, why in ((0.0, 'possível foto ou tela'), (0.7, 'prova de vida inconclusiva')):
            with self.subTest(why=why):
                self.engine.confirmer.reset()
                self.liveness.alive = 1.0
                self.play(4, self.ana)
                self.assertEqual(self.judge(bad, 0.95, 0.95, bad, bad, 0.95, 0.95, bad), ['Ana'])  # duas aprovadas seguidas encerram a suspeita
                self.assertEqual(self.judge(0.95, bad), ['Ana'])  # uma só não encerra
                self.assertEqual(self.judge(bad), [])
                self.assertEqual(self.unconfirmed(), {'Ana': why})

    def test_one_approved_proof_does_not_renew_during_a_suspicion(self):
        self.play(4, self.ana)
        [visit] = self.engine.confirmer._confirmed.values()
        before = visit.proved
        self.judge(0.0, 0.95)
        self.assertEqual(visit.proved, before)
        self.judge(0.95)
        self.assertEqual((visit.proved, visit.bad), (self.now, 0))

    def test_the_suspicion_shows_for_a_moment_and_gives_place_to_the_next_reason(self):
        self.play(4, self.ana)
        self.judge(0.0, 0.0, 0.0)
        for wait, why in ((0.2, 'possível foto ou tela'), (confirm.ATTACK_SHOWN, 'longe da câmera')):
            self.now += wait
            self.engine.confirmer.check(image(), FakeFace(100, 100, 50), sample_of(self.ana), 99, self.now, reliable=True, synced=True, infrared=False)
            self.assertEqual(self.unconfirmed(), {'Ana': why})

    def test_every_image_is_checked_during_a_suspicion(self):
        self.play(4, self.ana)
        confirmer = self.engine.confirmer
        self.assertFalse(confirmer.running(self.now + confirm.MAX_GAP + 0.1))
        self.judge(0.0)
        self.assertTrue(confirmer.running(self.now, 99))
        self.assertFalse(confirmer.running(self.now, 98))  # só a trilha dela
        self.assertFalse(confirmer.running(self.now + confirm.MAX_GAP + 0.1, 99))  # virou o rosto: não reconhece em toda imagem à toa
        self.judge(0.95, 0.95)
        self.assertFalse(confirmer.running(self.now, 99))

    def test_who_waits_for_the_confirmation_is_checked_more_often(self):
        ana, face, confirmer = self.gallery.by_name('Ana'), FakeFace(100, 100, 120), self.engine.confirmer
        self.assertTrue(confirmer.eager(ana, face, self.now))
        self.assertFalse(confirmer.eager(ana, FakeFace(100, 100, 50), self.now))  # longe: não seria confirmada
        self.play(4, self.ana)
        [visit] = confirmer._confirmed.values()
        self.assertFalse(confirmer.eager(ana, face, visit.proved + 1))
        self.assertTrue(confirmer.eager(ana, face, visit.proved + confirm.RENEWING))
        confirmer.turn(False)
        self.assertFalse(confirmer.eager(ana, face, self.now))

    def test_same_doubtful_image_counts_once_and_does_not_renew(self):
        self.play(4, self.ana)
        self.liveness.alive, emb, proved = 0.7, sample_of(self.ana), self.now
        for _ in range(round((confirm.PROOF_VALIDITY + 1) / STEP)):
            self.now += STEP
            self.engine.confirmer.check(image(), FakeFace(100, 100, 120), emb, 99, self.now, reliable=True, synced=True, infrared=False)
            self.engine.confirmer.saw(self.gallery.by_name('Ana'), self.now)
            if self.now - proved < confirm.PROOF_VALIDITY - 1:
                self.assertEqual(self.names(), ['Ana'])
        self.assertEqual(self.names(), [])

    def test_why_someone_is_not_confirmed(self):
        for face, why in ((FakeFace(100, 100, 50), 'longe da câmera'), (FakeFace(100, 100, 120, frontal=False), 'rosto de lado ou pouco nítido')):
            self.play(2, self.ana, face=face)
            self.assertEqual(self.unconfirmed(), {'Ana': why})
        self.play(4, self.ana)
        self.assertEqual((self.names(), self.unconfirmed()), (['Ana'], {}))
        self.play(confirm.REARM + 1, self.stranger)  # parecido com ninguém: não acusa a Ana
        self.assertEqual(self.unconfirmed(), {})

    def test_why_goes_away_when_it_is_turned_off_or_the_person_is_deleted(self):
        for action in (lambda: self.engine.confirmer.turn(False), lambda: self.engine.confirmer.forget(self.gallery.by_name('Ana').id)):
            self.engine.confirmer.turn(True)
            self.play(2, self.ana, face=FakeFace(100, 100, 50))
            self.assertTrue(self.unconfirmed())
            action()
            self.assertEqual(self.engine.confirmer.unconfirmed(self.now), {})

    def assert_falls_without_proof(self, play):
        self.assertEqual(len(self.play(4, self.ana)), 1)
        self.liveness.alive = 0.0  # a partir daqui é uma imagem dela
        play(confirm.PROOF_VALIDITY - 5)
        self.assertEqual(self.names(), ['Ana'])
        play(10)
        self.assertEqual(self.names(), [])
        play(60)
        self.assertEqual(self.names(), [])
        self.assertIn('Ana', self.engine.presence.seen)  # a presença não muda

    def test_bad_view_does_not_keep_the_confirmation_forever(self):
        for name, face in (('longe', FakeFace(100, 100, 50)), ('de lado', FakeFace(100, 100, 120, frontal=False)),
                           ('perto demais', FakeFace(100, 100, 480 / 1.7))):
            with self.subTest(name):
                self.setUp()
                self.assert_falls_without_proof(lambda s, face=face: self.play(s, self.ana, face=face))

    def test_infrared_does_not_keep_the_confirmation_forever(self):
        def play(seconds):
            with mock.patch('facerec.room_light.RoomLight.infrared', new_callable=mock.PropertyMock, return_value=True):
                self.play(seconds, self.ana)
        self.assert_falls_without_proof(play)

    def test_failing_model_does_not_keep_the_confirmation_forever(self):
        def play(seconds):
            with mock.patch.object(self.liveness, 'score', side_effect=RuntimeError('falhou')):
                self.play(seconds, self.ana)
        self.assert_falls_without_proof(play)

    def test_only_followed_does_not_keep_the_confirmation_forever(self):
        self.play(4, self.ana)
        confirmer, identity = self.engine.confirmer, self.gallery.by_name('Ana')
        for _ in range(round(confirm.PROOF_VALIDITY / STEP) + 1):
            self.now += STEP
            confirmer.saw(identity, self.now)
        self.assertEqual(self.names(), [])
        self.assertEqual(confirmer.refused['prova_vencida'], 1)

    def test_frozen_video_does_not_renew_the_confirmation(self):
        self.play(4, self.ana)
        frozen = sample_of(self.ana)
        self.play(confirm.PROOF_VALIDITY + 3, emb=frozen)
        self.assertEqual(self.names(), [])

    def test_good_view_renews_and_a_lost_confirmation_can_come_back(self):
        self.play(4, self.ana)
        away = FakeFace(100, 100, 120, frontal=False)
        for _ in range(4):  # vira de lado e volta a olhar para a câmera antes de a prova vencer
            self.assertEqual(self.play(confirm.PROOF_VALIDITY - 3, self.ana, face=away) + self.play(4, self.ana), [])
            self.assertEqual(self.names(), ['Ana'])
        self.play(confirm.PROOF_VALIDITY + 1, self.ana, face=away)
        self.assertEqual(self.names(), [])
        self.assertEqual(len(self.play(6, self.ana)), 1)

    def test_head_down_or_turned_does_not_keep_the_confirmation(self):
        for pose in ((-40.0, 0.0), (-20.0, 0.0), (20.0, 0.0), (0.0, 30.0)):
            with self.subTest(pose=pose):
                self.engine.confirmer.reset()
                self.quality.pose = (0.0, 0.0)
                self.play(4, self.ana)
                self.quality.pose = pose
                self.play(confirm.PROOF_VALIDITY - 4, self.ana)
                self.assertEqual(self.names(), ['Ana'])
                [visit] = self.engine.confirmer._confirmed.values()
                self.assertEqual(visit.ending(self.now)[1], 'rosto virado ou abaixado')
                self.play(5, self.ana)
                self.assertEqual(self.names(), [])
                self.assertEqual(self.unconfirmed(), {'Ana': 'rosto virado ou abaixado'})

    def test_a_lone_good_measure_with_the_head_down_does_not_renew(self):
        self.play(4, self.ana)
        for _ in range(8):  # o ângulo medido oscila: um quadro dentro do limite no meio dos recusados
            self.quality.pose = (-20.0, 0.0)
            self.play(1.5, self.ana)
            self.quality.pose = (-10.0, 0.0)
            self.play(STEP, self.ana)
        self.assertEqual(self.names(), [])

    def test_slightly_tilted_head_keeps_the_confirmation(self):
        self.play(4, self.ana)
        self.quality.pose = (-12.0, 10.0)
        self.play(confirm.PROOF_VALIDITY + 5, self.ana)
        self.assertEqual(self.names(), ['Ana'])

    def test_someone_else_in_the_place_does_not_keep_the_confirmation(self):
        self.play(4, self.ana)
        self.play(confirm.REARM + 3, self.stranger)
        self.assertEqual(self.names(), [])

    def test_a_bad_frame_restarts_the_sequence(self):
        self.play(1, self.ana)
        self.liveness.alive = 0.0
        self.play(STEP, self.ana)
        self.liveness.alive = 0.95
        self.assertEqual(self.play(1, self.ana), [])
        self.assertEqual(len(self.play(3, self.ana)), 1)  # a próxima conferência começa outra

    def test_someone_else_in_the_same_place_starts_over(self):
        self.play(1, self.ana)
        self.assertEqual([c.name for c in self.play(3, self.bia)], ['Bia'])

    def test_stranger_who_takes_the_place_is_never_confirmed(self):
        self.play(1, self.ana)
        for face in (None, FakeFace(100, 100, 120, frontal=False)):
            self.assertEqual(self.play(20, self.stranger, face=face), [])

    def test_frozen_video_does_not_confirm(self):
        self.assertEqual(self.play(5, self.ana, same_image=True), [])  # a mesma imagem
        self.assertEqual(self.play(5, emb=sample_of(self.ana)), [])  # cópias da mesma imagem

    def test_failing_model_does_not_stop_the_presence(self):
        with mock.patch.object(self.liveness, 'score', side_effect=RuntimeError('sem modelo')):
            self.refused('erro')
        self.assertIn('Ana', self.engine.presence.seen)

    def test_turning_the_camera_off_forgets_the_sequence(self):
        self.play(1, self.ana)
        self.engine.pause()
        self.assertEqual(self.play(1, self.ana), [])


class DualInheritanceTest(ConfirmTest):
    """Com dois streams, o rosto que o principal não acha segue com o nome só por um tempo."""

    dual = True

    def play(self, seconds, person=None, emb=None, face=None, same_image=False, main_sees=True, **process):
        main = image()

        def refine(_detail, seen, _refiner):
            return seen if main_sees else None

        self.engine.refiner = object()
        with mock.patch('facerec.engine.refine_face', refine):
            if same_image:
                return super().play(seconds, person, emb, face, detail=main, **process)
            out = []
            for _ in range(round(seconds / STEP)):
                out += super().play(STEP, person, emb, face, detail=image(), **process)
            return out

    def test_out_of_sync_main_does_not_confirm(self):
        self.refused('sem_sincronia', detail_synced=False)

    def test_inherited_name_expires(self):
        self.play(3, self.ana)
        seen = self.now
        self.play(120, self.stranger, main_sees=False)  # alguém no lugar dela, e o principal não acha o rosto
        self.assertLessEqual(self.engine.presence.seen.get('Ana', 0.0) - seen, NAME_INHERITANCE)
        self.assertNotIn('Ana', self.engine.presence.update(self.now).known)

    def test_short_miss_keeps_the_name(self):
        self.play(3, self.ana)
        self.play(5, self.ana, main_sees=False)
        self.assertAlmostEqual(self.engine.presence.seen['Ana'], self.now)

    def test_person_found_again_gets_the_name_back(self):
        self.play(3, self.ana)
        self.play(60, self.ana, main_sees=False)
        self.play(1, self.ana)
        self.assertAlmostEqual(self.engine.presence.seen['Ana'], self.now)


class LimitTest(unittest.TestCase):
    def test_each_light_keeps_45(self):
        self.assertEqual(MAX_PROTOTYPES, 45)


if __name__ == '__main__':
    unittest.main()
