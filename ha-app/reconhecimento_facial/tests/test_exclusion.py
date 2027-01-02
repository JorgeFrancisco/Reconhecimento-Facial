"""Região de exclusão: rosto pequeno na tela marcada não conta, e a região para de valer se a câmera girar."""

import base64
import http.client
import json
import sys
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

from adapters.homeassistant import __main__ as app_module
from adapters.homeassistant import panel as panel_module
from adapters.homeassistant import storage
from adapters.homeassistant.__main__ import REGION_WARN_AFTER
from adapters.homeassistant.mqtt import SWITCHES
from adapters.homeassistant.panel import INVALID_COLOR, KEPT_VIEWS, REGION_COLOR, SAVE_VIEWS_EVERY, Panel, Refused
from facerec import exclusion as rules
from facerec.database import Database
from facerec.exclusion import CHECK_EVERY, KEPT, LEARN_EVERY, LOST, MAX_SHIFT, NONE, ON, TURNED, UNSURE_FOR, WAITING, Exclusion, valid_cells
from facerec.ignored import GONE_AFTER, IgnoredFaces
from facerec.presence import NEW_PERSON
from facerec.ptz import NoAnswer
from facerec.vision import live_video
from facerec.vision.outline import Outline, outline_shift
from facerec.vision.view import Shift, View, measure

from tests import test_robustness as base
from tests.helpers import RNG, FakeFace, random_person, sample_of

SAME, MOVED, UNSURE = 'mesma', 'girou', 'não sei'

CELLS = [(c, r) for c in range(22, 26) for r in range(6, 9)]  # em 1920x1080: x de 1320 a 1560, y de 360 a 540


def scene() -> np.ndarray:
    """Um lugar com muitos cantos, maior que a imagem, para a câmera poder girar."""
    blocks = RNG.integers(0, 255, (30, 50, 3), dtype=np.uint8)
    return cv2.resize(blocks, (1000, 600), interpolation=cv2.INTER_NEAREST)


def lights(n: int) -> list[np.ndarray]:
    """O mesmo lugar em `n` luzes: os móveis ficam, e o brilho de cada um muda."""
    boxes = [(*RNG.integers(0, (960, 560)), *RNG.integers(40, 160, 2)) for _ in range(90)]
    places = []
    for _ in range(n):
        place = np.full((600, 1000, 3), 90, np.uint8)
        for x, y, wide, high in boxes:
            place[y:y + high, x:x + wide] = int(RNG.integers(0, 255))
        places.append(place)
    return places


def look(place: np.ndarray, x: int = 100, y: int = 100) -> np.ndarray:
    return place[y:y + 360, x:x + 640].copy()


def compare(before: View, now: View) -> str:
    shift = measure(before, now)
    return UNSURE if shift is None else SAME if np.hypot(*shift.move) <= MAX_SHIFT else MOVED


def with_labels(image: np.ndarray) -> np.ndarray:
    """O logotipo e o relógio que a câmera escreve por cima, longe da borda (perto dela o comparador não usa pontos)."""
    image = image.copy()
    cv2.putText(image, 'intelbras', (60, 70), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    cv2.putText(image, '30-12-2026 14:03:34', (60, 310), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
    return image


class ViewTest(unittest.TestCase):
    def test_same_place_turned_and_unknown(self):
        place = scene()
        before = View.of(look(place))
        self.assertEqual(compare(before, View.of(look(place))), SAME)
        for x, y in ((112, 100), (88, 100), (100, 115), (200, 130)):
            self.assertEqual(compare(before, View.of(look(place, x, y))), MOVED, (x, y))
        self.assertEqual(compare(before, View.of(look(scene()))), UNSURE)  # outro lugar
        self.assertEqual(compare(before, View.of(np.zeros((360, 640, 3), np.uint8))), UNSURE)

    def test_darker_noisy_and_partly_covered_is_still_the_same(self):
        image = look(scene())
        dark = np.clip(image * 0.4 + RNG.normal(0, 4, image.shape), 0, 255).astype(np.uint8)
        dark[:, 200:400] = 30
        self.assertEqual(compare(View.of(image), View.of(dark)), SAME)

    def test_the_labels_written_by_the_camera_do_not_prove_it_is_the_same(self):
        blank = np.full((360, 640, 3), 90, np.uint8)
        labels = View.of(with_labels(blank))
        self.assertGreater(len(labels.points), 12)
        self.assertNotEqual(compare(labels, labels), SAME)
        self.assertNotEqual(compare(View.of(with_labels(look(scene()))), View.of(with_labels(look(scene())))), SAME)

    def test_points_in_one_corner_say_nothing(self):
        place = scene()
        corner = np.full((360, 640, 3), 90, np.uint8)
        corner[180:, 320:] = look(place, 110)[180:, 320:]  # só um canto em comum, e ele andou
        self.assertEqual(compare(View.of(look(place)), View.of(corner)), UNSURE)

    def test_things_that_move_together_are_not_a_turn(self):
        place = scene()
        moved = look(place)
        moved[:, 220:] = look(place, 112)[:, 220:]  # dois terços da imagem andaram; o resto ficou
        self.assertEqual(compare(View.of(look(place)), View.of(moved)), SAME)

    def test_only_a_place_with_detail_is_usable_and_it_survives_the_disk(self):
        view = View.of(look(scene()))
        self.assertTrue(view.usable)
        self.assertFalse(View.of(np.zeros((360, 640, 3), np.uint8)).usable)
        self.assertEqual(compare(View.from_json(json.loads(json.dumps(view.to_json()))), view), SAME)
        with self.assertRaises(ValueError):
            View.from_json({**view.to_json(), 'marks': base64.b64encode(b'x' * 32).decode()})


class ExclusionTest(unittest.TestCase):
    def setUp(self):
        self.place = scene()
        self.region = Exclusion()
        self.region.set(CELLS, View.of(look(self.place)))

    def blocks(self, x, y, side):
        return self.region.blocks((x, y, x + side, y + side), 1920, 1080)

    def test_only_a_small_face_inside_the_region_is_blocked(self):
        self.assertFalse(self.blocks(1420, 420, 34))  # ainda sem conferir para onde a câmera aponta
        self.assertEqual(self.region.check(look(self.place), 0.0, 100.0), ON)
        self.assertTrue(self.blocks(1420, 420, 34))
        self.assertTrue(self.blocks(1360, 400, 76))
        self.assertFalse(self.blocks(1360, 400, 91))  # quem passa na frente
        self.assertFalse(self.blocks(1300, 420, 34))  # metade para fora
        self.assertFalse(self.blocks(700, 420, 34))
        self.assertFalse(self.blocks(1420, 420, 0))
        self.assertTrue(self.region.blocks((473, 140, 485, 152), 640, 360))  # em qualquer tamanho de imagem

    def test_it_stops_when_the_camera_turns_and_comes_back_with_it(self):
        self.region.check(look(self.place), 0.0, 100.0)
        self.assertIsNone(self.region.check(look(self.place, 200), 0.0, 100.0 + CHECK_EVERY - 1))  # ainda não é hora
        self.assertEqual(self.region.check(look(self.place, 200), 0.5, 102.0), TURNED)  # tudo mudando: confere antes
        self.assertFalse(self.blocks(1420, 420, 34))
        self.assertEqual(self.region.check(look(self.place), 0.0, 110.0), ON)
        self.assertTrue(self.blocks(1420, 420, 34))

    def test_covered_image_only_stops_it_after_a_while(self):
        self.region.check(look(self.place), 0.0, 100.0)
        black = np.zeros((360, 640, 3), np.uint8)
        self.assertIsNone(self.region.check(black, 0.0, 106.0))
        self.assertTrue(self.blocks(1420, 420, 34))
        self.assertEqual(self.region.check(black, 0.0, 100.0 + UNSURE_FOR), LOST)
        self.assertFalse(self.blocks(1420, 420, 34))
        self.assertEqual(self.region.check(look(self.place), 0.0, 140.0), ON)

    def test_a_place_never_recognized_is_not_checked_forever(self):
        other = look(scene())  # a câmera foi virada para outro lado antes de o App começar
        self.assertIsNone(self.region.check(other, 0.0, 100.0))
        self.assertIsNone(self.region.check(other, 0.0, 99.0 + UNSURE_FOR))
        self.assertEqual(self.region.state, WAITING)
        self.assertEqual(self.region.check(other, 0.0, 105.0 + UNSURE_FOR), LOST)
        self.assertFalse(self.blocks(1420, 420, 34))

    def test_a_turned_camera_with_a_covered_image_stays_off(self):
        self.region.check(look(self.place), 0.0, 100.0)
        self.region.check(look(self.place, 200), 0.0, 106.0)
        self.assertIsNone(self.region.check(np.zeros((360, 640, 3), np.uint8), 0.0, 112.0))
        self.assertEqual(self.region.state, TURNED)

    def test_the_clock_going_back_does_not_stop_the_checks(self):
        self.region.check(look(self.place), 0.0, 10_000.0)
        self.region.restart()
        self.assertEqual(self.region.check(look(self.place, 200), 0.0, 6400.0), TURNED)

    def follow(self, steps):
        """Cada passo é (vista, {vista conhecida: (px andados, pontos em comum)}); devolve o estado depois de cada um."""
        names = {id(self.region.view): 'marcada'}
        now, states, seen = 100.0, [], {}

        def fake(before, _view):
            move, points = seen.get(names[id(before)], (None, 0))
            return None if move is None else Shift(np.array([move, 0.0]), points)

        with mock.patch.object(rules, 'measure', fake), mock.patch.object(rules, 'View') as view:
            for name, seen in steps:
                view.of.return_value = shown = mock.Mock()
                names[id(shown)] = name
                self.shown = [*getattr(self, 'shown', []), shown]  # vivo, para o id não se repetir
                self.region.check(look(self.place), 0.0, now)
                states.append(self.region.state)
                now += LEARN_EVERY
        return states

    def test_the_light_changing_all_day_does_not_stop_it(self):
        steps = [('0', {'marcada': (0.0, 60)})]
        steps += [(str(n), {str(n - 1): (0.1, 60)}) for n in range(1, 12)]  # a marcada já não serve
        self.assertEqual(set(self.follow(steps)), {ON})
        self.assertEqual(len(self.region._known), KEPT)
        self.assertIs(self.region._known[0].view, self.region.view)

    def test_real_views_of_changing_light_are_kept_and_used_again(self):
        def lit(share):  # a parte da direita vira outra coisa: sobram poucos pontos em comum com a vista anterior
            image = look(self.place)
            image[:, 640 - share:] = look(scene())[:, 640 - share:]
            return image

        images = [lit(share) for share in (420, 440, 430, 450, 425)]
        with mock.patch.object(rules, 'CLEAR', 10_000), mock.patch.object(rules, 'LEARN', 25):  # aprende sempre
            for turn in range(20):
                self.region.check(images[turn % 5], 0.0, 100.0 + turn * LEARN_EVERY)
                self.assertEqual(self.region.state, ON)
        self.assertEqual(len(self.region._known), KEPT)
        self.assertIs(self.region._known[0].view, self.region.view)

    def evening(self):
        """A luz mudou aos poucos: a última imagem já não se parece com a de quando a região foi marcada, só com as vistas do meio."""
        def lit(share):
            image = look(self.place)
            image[:, :share] = night[:, :share]
            return image

        night = look(scene())
        with mock.patch.object(rules, 'CLEAR', 10_000), mock.patch.object(rules, 'LEARN', 25):
            for n, share in enumerate(range(0, 641, 80)):
                self.region.check(lit(share), 0.0, 100.0 + n * LEARN_EVERY)
                self.assertEqual(self.region.state, ON, share)
        self.assertIsNone(measure(self.region.view, View.of(night)))
        turned = np.zeros_like(night)
        turned[:, :540] = night[:, 100:]
        return night, turned

    def restarted(self, change=lambda raw: None):
        raw = json.loads(json.dumps(self.region.to_json()))
        change(raw)
        region = Exclusion()
        region.load(raw)
        return region

    def test_after_a_restart_in_another_light_it_is_still_valid(self):
        night, turned = self.evening()
        self.assertTrue(self.region.unsaved)
        region = self.restarted()
        self.assertEqual((region.state, region.unsaved, len(region._known)), (WAITING, False, KEPT))
        self.assertEqual(region.check(night, 0.0, 100.0), ON)
        self.assertEqual(self.restarted().check(turned, 0.0, 100.0), TURNED)  # girou com o App parado
        old = self.restarted(lambda raw: raw.pop('later'))  # arquivo da versão anterior
        old.check(night, 0.0, 100.0)
        self.assertEqual(old.check(night, 0.0, 100.0 + UNSURE_FOR), LOST)

    def test_a_damaged_later_view_is_left_out(self):
        self.evening()
        good = self.region.to_json()['later'][-1]
        for bad in (None, 'x', [None], [{}], [{**good, 'offset': [1]}], [{**good, 'offset': ['a', 'b']}], [{**good, 'offset': [float('nan'), 0]}],
                    [{**good, 'offset': [90, 0]}], [{**good, 'view': {'points': '', 'marks': 'x'}}]):
            region = self.restarted(lambda raw, bad=bad: raw.update(later=bad))
            self.assertEqual((len(region._known), len(region.cells)), (1, len(CELLS)), bad)
        self.assertEqual(len(self.restarted(lambda raw: raw.update(later=[None, good]))._known), 2)

    def test_a_slow_turn_adds_up_and_is_seen(self):
        steps = [('0', {'marcada': (2.0, 60)}), ('1', {'0': (2.0, 60)}), ('2', {'1': (2.0, 60)}), ('3', {'1': (0.0, 60)})]
        self.assertEqual(self.follow(steps), [ON, ON, TURNED, ON])

    def test_a_poor_match_is_not_learned_and_the_best_view_decides(self):
        self.assertEqual(self.follow([('0', {'marcada': (3.0, 30)})]), [ON])
        self.assertEqual(len(self.region._known), 1)
        steps = [('1', {'marcada': (0.0, 60)}), ('2', {'marcada': (0.0, 90), '1': (8.0, 30)}), ('3', {'marcada': (0.0, 200)})]
        self.region.restart()
        self.assertEqual(self.follow(steps), [ON, ON, ON])
        self.assertEqual(len(self.region._known), 3)

    def test_bad_cells_are_refused(self):
        self.assertEqual(valid_cells([[0, 0], [31, 17]]), [(0, 0), (31, 17)])
        for bad in (None, {}, [1], [[1]], [[1, 2, 3]], [[-1, 0]], [[32, 0]], [[0, 18]], [[1.0, 2]], [[True, 2]], [['1', 2]]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                valid_cells(bad)


class LightSwitchTest(unittest.TestCase):
    """A luz muda de uma vez, sem nenhuma imagem intermediária."""

    def setUp(self):
        self.lit, self.dark, self.infrared = lights(3)
        self.region = Exclusion()
        self.region.set(CELLS, View.of(look(self.lit)))
        self.assertEqual(self.region.check(look(self.lit), 0.0, 100.0), ON)

    def test_without_the_outline_it_would_be_lost(self):
        with mock.patch.object(Exclusion, '_by_outline', return_value=None), mock.patch('facerec.exclusion.measure', return_value=None):
            self.assertEqual(self.after(60, look(self.dark)), LOST)

    def after(self, seconds, image):
        for n in range(1, int(seconds / 5) + 1):
            self.region.check(image, 0.0, self.now + 5 * n)
        self.now += seconds
        return self.region.state

    now = 100.0

    def test_it_stays_valid_and_learns_the_new_light(self):
        self.assertEqual(self.after(120, look(self.dark)), ON)
        self.assertEqual(self.after(120, look(self.infrared)), ON)
        self.assertEqual(self.after(120, look(self.lit)), ON)
        self.assertGreater(len(self.region._known), 1)
        again = Exclusion()  # reinício no escuro: os contornos não vão para o disco, mas a vista aprendida vai
        again.load(json.loads(json.dumps(self.region.to_json())))
        self.assertEqual(again._drawn, [])
        self.assertEqual(again.check(look(self.dark), 0.0, 1000.0), ON)

    def test_a_turn_in_the_dark_is_still_noticed(self):
        for x, y in ((112, 100), (100, 88), (150, 120)):
            with self.subTest(x=x, y=y):
                self.setUp()
                self.assertIn(self.after(60, look(self.dark, x, y)), (TURNED, LOST))  # às vezes os pontos ainda servem
        self.setUp()
        self.assertEqual(self.after(60, look(lights(1)[0])), LOST)  # outro lugar
        self.setUp()
        self.assertEqual(self.after(60, np.zeros((360, 640, 3), np.uint8)), LOST)  # nada para comparar

    def test_someone_in_front_does_not_change_the_answer(self):
        image = look(self.dark)
        image[60:, 250:380] = 30
        self.assertEqual(self.after(60, image), ON)

    def test_the_labels_of_the_camera_do_not_prove_it_is_the_same(self):
        labels = with_labels(np.full((360, 640, 3), 90, np.uint8))
        self.assertIsNone(outline_shift(Outline(labels), Outline(labels)))


class IgnoredTest(unittest.TestCase):
    def setUp(self):
        self.faces = IgnoredFaces()

    def see(self, x, y, side, now):
        self.faces.add((x - side / 2, y - side / 2, x + side / 2, y + side / 2), now)

    def test_a_photo_is_still_and_a_person_walks(self):
        for n in range(8):
            self.see(1431 + n % 2, 431, 34, 100.0 + n / 4)
            self.see(1540 - 20 * n, 400, 60 + n, 100.0 + n / 4)
        self.assertEqual(self.faces.finished(103.0), [])
        photo, person = (seen.text() for seen in self.faces.finished(107.0))
        self.assertIn('2 s, 8 leituras, 34 a 34 px, parado em 1431,431', photo)
        self.assertIn('8 leituras, 60 a 67 px, de 1540,400 a 1400,400, afastou-se 2.', person)
        self.assertEqual(self.faces.finished(200.0), [])

    def test_a_face_that_never_leaves_gets_a_line_a_minute(self):
        lines = []
        for second in range(125):
            self.see(1431, 431, 34, 100.0 + second)
            lines += self.faces.finished(100.0 + second)
        self.assertEqual(len(lines), 2)


class PanelTest(base.AppTest):
    def setUp(self):
        super().setUp()
        mock.patch.object(panel_module, 'log', self.logged.append).start()
        self.place = scene()
        self.image = look(self.place)
        test = self

        def read(camera):
            camera.seq += 1
            return test.image, camera.seq

        mock.patch.object(base.FakeCamera, 'read', read).start()
        self.panel, self.room = self.app.panel, self.app.rooms[0]

    def mark(self, cells=None) -> dict:
        shown = self.panel.image('sala')
        return self.panel.save({'room': 'sala', 'id': shown['id'], 'cells': cells or [[9, 8], [10, 8], [9, 9], [10, 9]]})

    def test_an_open_page_can_tell_that_the_app_has_a_newer_page(self):
        first = self.panel.status()['page']
        self.assertEqual(Panel(self.app.rooms, self.app.pub, self.app.people_in).status()['page'], first)  # só reiniciou: a página é a mesma
        other = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'panel.html'
        other.write_text('página nova', encoding='utf-8')
        with mock.patch.object(panel_module, 'PAGE', other):
            self.assertNotEqual(Panel(self.app.rooms, self.app.pub, self.app.people_in).status()['page'], first)

    def test_a_marked_face_is_not_seen_by_the_app_until_the_camera_turns(self):
        self.recognizer.embeddings = {190: random_person()}
        self.detector.faces = [FakeFace(190, 170, 25)]  # tela: x de 180 a 220, y de 160 a 200
        self.turns(2)
        self.assertTrue(self.room.engine.tracker.tracks)
        self.room.engine.pause()
        self.turns(1)
        self.room.engine.tracker.tracks = []
        self.assertTrue(self.mark()['checking'])
        self.turns(3)
        engine = self.room.engine
        self.assertEqual((engine.exclusion.state, engine.tracker.tracks), (ON, []))
        self.assertGreater(engine.stats['excluded'], 0)
        self.assertIn('na_exclusao=', engine.stats_report(time.time() + 61))
        with mock.patch('facerec.log.log') as written:
            engine._outside_region([], self.image, None, time.time() + GONE_AFTER + 60)
        self.assertIn('[Sala] Ignorado na região de exclusão: ', written.call_args_list[0].args[0])
        self.assertTrue(self.app.rooms[1].engine.tracker.tracks)  # a região é só daquele ambiente
        self.image = look(self.place, 200)
        engine.exclusion.restart()
        self.turns(2)
        self.assertEqual(engine.exclusion.state, TURNED)
        self.assertTrue(engine.tracker.tracks)

    def region_warnings(self, monotonic: float) -> list[bool]:
        """O que o sensor da Sala publica com a região como está, neste instante."""
        sent: list[bool] = []
        with mock.patch.object(app_module.time, 'monotonic', return_value=monotonic), \
                mock.patch.object(self.room.entities, 'region_invalid', sent.append):
            self.app.publish_region(self.room)
        return sent

    def test_an_invalid_region_warns_after_a_while_until_it_is_revalidated(self):
        self.turns(2)
        self.assertEqual(self.region_warnings(1000.0), [False])  # sem região
        self.mark()
        self.assertEqual(self.region_warnings(1000.0), [])  # conferindo: fica o aviso anterior
        self.turns(2)
        self.assertEqual(self.region_warnings(1000.0), [False])
        exclusion, cells = self.room.engine.exclusion, self.room.engine.exclusion.cells
        for state in (LOST, TURNED):
            exclusion.state = state
            self.assertEqual(self.region_warnings(2000.0), [])
            self.assertEqual(self.region_warnings(2000.0 + REGION_WARN_AFTER - 1), [])  # queda curta não avisa
            self.assertEqual(self.region_warnings(2000.0 + REGION_WARN_AFTER), [True])
            exclusion.state = ON
            self.assertEqual(self.region_warnings(3000.0), [False])
        self.image = look(scene())  # a imagem mudou a ponto de o App não reconhecer o lugar
        self.turns(1)
        exclusion.state = LOST
        shown = self.panel.image('sala')
        zone = self.panel.status()['rooms'][0]['zone']
        self.assertEqual((zone['color'], shown['color'], zone['cells']), (INVALID_COLOR, INVALID_COLOR, shown['cells']))
        self.assertEqual((shown['invalid'], len(shown['cells'])), (True, len(cells)))  # a página mostra a região inválida
        same = [list(c) for c in shown['cells']]  # como chegam da página, em JSON
        self.assertTrue(self.mark(same)['checking'])
        self.assertEqual(self.panel.status()['rooms'][0]['zone']['color'], REGION_COLOR)
        self.assertIn('revalidada', self.logged[-1])
        exclusion.restart()
        self.turns(2)
        self.assertEqual((exclusion.state, exclusion.cells), (ON, cells))
        self.mark(same)
        self.assertIn('marcada', self.logged[-1])  # já era válida

    def test_the_warning_is_published_only_when_it_changes(self):
        entities, cli = self.room.entities, mock.Mock()
        entities._last_region = None
        with mock.patch.object(entities.link, 'cli', cli):
            for invalid in (False, False, True, True, False):
                entities.region_invalid(invalid)
        self.assertEqual([c.args[1] for c in cli.publish.call_args_list], ['OFF', 'ON', 'OFF'])

    def test_the_region_survives_a_restart_and_can_be_deleted(self):
        self.turns(2)
        self.mark()
        text = str(storage.load_regions())
        self.assertNotIn('jpeg', text)
        self.room.engine.exclusion = Exclusion()
        panel = Panel(self.app.rooms, self.app.pub, self.app.people_in)
        self.assertEqual((len(self.room.engine.exclusion.cells), self.room.engine.exclusion.state), (4, WAITING))
        self.assertEqual(panel.save({'room': 'sala', 'cells': []}), {'cells': [], 'color': REGION_COLOR, 'text': 'Região apagada.', 'invalid': False, 'checking': False})
        self.assertEqual(storage.load_regions(), {})

    def test_new_views_go_to_the_disk_from_time_to_time(self):
        self.turns(2)
        self.mark()
        exclusion, start = self.room.engine.exclusion, self.panel.views_saved_at
        later = lambda: len(storage.load_regions()['sala']['later'])  # noqa: E731
        exclusion._known.append(rules.Known(View.of(self.image), np.zeros(2)))
        exclusion.unsaved = True
        self.panel.save_views(start + SAVE_VIEWS_EVERY - 1)
        self.assertEqual(later(), 0)
        with mock.patch.object(storage, 'save_regions', return_value=False):
            self.panel.save_views(start + SAVE_VIEWS_EVERY + 1)
        self.assertTrue(exclusion.unsaved)  # disco cheio: tenta de novo depois
        self.panel.save_views(start + 2 * SAVE_VIEWS_EVERY + 2)
        self.assertEqual((later(), exclusion.unsaved), (1, False))
        exclusion._known.append(rules.Known(View.of(self.image), np.zeros(2)))
        exclusion.unsaved = True
        self.panel.save_views()  # o App está parando
        self.assertEqual(later(), 2)
        with mock.patch.object(storage, 'save_regions') as save:
            self.panel.save_views()
        save.assert_not_called()

    def test_a_damaged_file_does_not_stop_the_app(self):
        for content in ({'sala': {'cells': [[1, 1]]}}, {'sala': None}, {'sala': {'cells': 'x', 'view': {}}}):
            self.assertTrue(storage.save_regions(content))
            Panel(self.app.rooms, self.app.pub, self.app.people_in)
            self.assertEqual(self.room.engine.exclusion.state, NONE)

    def test_what_cannot_be_saved_changes_nothing(self):
        with self.assertRaisesRegex(Refused, 'Sem imagem'):
            self.panel.image('sala')
        self.turns(2)
        self.mark()
        kept = self.room.engine.exclusion.cells
        shown = self.panel.image('sala')['id']
        for request, why in ((None, 'inválido'), ({'room': 'nada', 'cells': []}, 'não encontrado'), ({'room': [1]}, 'não encontrado'),
                             ({'room': 'sala', 'cells': [[99, 0]]}, 'inválido'), ({'room': 'sala', 'id': 'x', 'cells': [[1, 1]]}, 'desatualizada'),
                             ({'room': 'quarto', 'id': shown, 'cells': [[1, 1]]}, 'desatualizada')):
            with self.subTest(request=request), self.assertRaisesRegex(Refused, why):
                self.panel.save(request)
        with mock.patch.object(storage, 'save_regions', return_value=False), self.assertRaisesRegex(Refused, 'gravar'):
            self.mark([[1, 1]])
        self.assertEqual(self.room.engine.exclusion.cells, kept)
        self.image = np.zeros((360, 640, 3), np.uint8)
        self.turns(2)
        with self.assertRaisesRegex(Refused, 'escura'):
            self.mark()
        for _ in range(KEPT_VIEWS + 3):
            self.panel.image('sala')
        self.assertEqual(len(self.panel.views), KEPT_VIEWS)

    # ------------------------------------------------------- servidor ---
    def serve(self, allowed='127.0.0.1'):
        server = self.panel.start(('127.0.0.1', 0), allowed)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        stop = threading.Event()

        def loop():
            while not stop.wait(0.01):
                self.panel.tick()

        worker = threading.Thread(target=loop, daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(stop.set)
        return server.server_address[1]

    @staticmethod
    def request(port, method, path, body=None, kind='application/json', groups='system-admin'):
        link = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
        try:
            link.request(method, path, body, ({'Content-Type': kind} if body is not None else {})
                         | ({} if groups is None else {'X-Remote-User-Groups': groups}))
            answer = link.getresponse()
            return answer.status, answer.read()
        finally:
            link.close()

    def test_the_page_marks_a_region(self):
        self.turns(2)
        port = self.serve()
        status, page = self.request(port, 'GET', '/')
        self.assertEqual(status, 200)
        self.assertIn('Região de exclusão', page.decode())
        rooms = json.loads(self.request(port, 'GET', '/api/status')[1])
        self.assertEqual([r['name'] for r in rooms['rooms']], ['Sala', 'Quarto'])
        shown = json.loads(self.request(port, 'GET', '/api/image?room=sala')[1])
        jpeg = cv2.imdecode(np.frombuffer(base64.b64decode(shown['jpeg']), np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(jpeg.shape, (360, 640, 3))
        body = json.dumps({'room': 'sala', 'id': shown['id'], 'cells': [[3, 4]]})
        self.assertEqual(self.request(port, 'POST', '/api/region', body)[0], 200)
        self.assertEqual(json.loads(self.request(port, 'GET', '/api/state?room=sala')[1])['cells'], [[3, 4]])

    def test_the_page_shows_every_room_and_its_buttons(self):
        self.recognizer.embeddings = {136: self.ana}
        self.detector.faces = [FakeFace(100, 100)]
        self.turns(4)
        status = json.loads(json.dumps(self.panel.status()))  # como chega à página
        sala, quarto = status['rooms']
        self.assertEqual((sala['name'], sala['camera'], sala['region'], status['alerts']), ('Sala', 'Câmera conectada', 'Nenhuma', []))
        self.assertEqual(sala['details'], [{'text': 'Câmera conectada', 'icon': 'camera'}, {'text': 'Luminosidade normal', 'icon': 'sun'}])
        self.room.entities.proofs = {'Ana': 'Identidade confirmada, termina em 00:08: fora de vista'}  # no cartão da pessoa, não no do ambiente
        self.room.list_key = None
        self.app.publish_list(self.room, self.app.publish_presence(self.room))
        status = self.panel.status()['rooms'][0]
        self.assertEqual((status['people'][0]['notes'], len(status['details'])), (['Na imagem agora', 'Identidade confirmada, termina em 00:08: fora de vista'], 2))
        self.room.entities.proofs = {}
        self.room.entities.angle_on = True
        self.room.entities.angle_now = 'de frente'
        self.assertEqual(self.panel.status()['rooms'][0]['details'][-1], {'text': 'Ângulo: de frente', 'icon': 'person'})
        ana = self.app.gallery.by_name('Ana')
        blue, green, red = self.app.gallery.color(ana)  # a cor do cadastro
        self.assertEqual(sala['people'], [{'name': 'Ana', 'id': ana.id, 'color': f'#{red:02x}{green:02x}{blue:02x}', 'photo': '',
                                            'notes': ['Na imagem agora']}])
        self.assertEqual([s['command'] for s in sala['switches']], [s.command for s in SWITCHES if not s.needs_sensor])
        self.assertEqual({s['command']: s['icon'] for s in sala['switches'] if s['icon']}, {'marcar': 'face'})  # atalho na aba Agora
        self.assertEqual({s['command']: s['note'] for s in sala['switches']}['confirmar'], 'Desligado na aba Ajustes')
        self.room.entities.region_invalid(True)
        self.app.rooms[1].camera.motion_entity = 'binary_sensor.x'  # só a câmera com sensor ganha o botão dele
        status = self.panel.status()
        self.assertEqual(status['alerts'], [{'room': 'sala', 'text': 'Sala: a região de exclusão não é válida.'}])
        self.assertEqual([s['command'] for s in status['rooms'][1]['switches']], [s.command for s in SWITCHES])

    def test_each_person_shows_the_own_situation(self):
        """Duas pessoas no ambiente: a contagem fica no cartão de quem saiu de vista, não solta no do ambiente."""
        self.turns(1)
        self.app.gallery.enroll([sample_of(random_person()) for _ in range(8)], 'Bia')
        presence = self.room.engine.presence
        now = time.time() - (time.monotonic() - self.room.seen_at)  # a contagem parte do último quadro, não do relógio

        def shown():
            self.app.publish_list(self.room, self.app.publish_presence(self.room))
            sala = self.panel.status()['rooms'][0]
            self.assertEqual([d['icon'] for d in sala['details']], ['camera', 'sun'])
            return [(p['name'], p['notes']) for p in sala['people']]
        presence.timeout = 60.0
        for photos in (True, False):
            with self.subTest(photos=photos):
                self.room.entities.photo_on = photos
                presence.mark('Ana', now)
                presence.mark('Bia', now - 20.5)  # longe da fronteira do arredondamento
                [ana, bia] = shown()
                self.assertEqual(ana, ('Ana', ['Na imagem agora']))
                self.assertEqual(bia, ('Bia', ['Fora de vista, sai em 00:40']))
                presence.clear()
                presence.mark_unidentified(now)  # sem nome: a situação vai no cartão do aviso
                self.assertEqual(shown(), [('Alguém não identificado', ['Na imagem agora'])])
                presence.mark_unidentified(now - 20.5)
                self.assertEqual(shown(), [('Alguém não identificado', ['Fora de vista, sai em 00:40'])])
                presence.clear()
                self.assertEqual(shown(), [('Ninguém', [])])

    def test_the_page_lists_visitors_in_gray_and_nobody_when_off(self):
        self.turns(1)
        visitor = self.app.gallery.enroll([sample_of(random_person()) for _ in range(8)], None)
        names = [self.app.gallery.display_name(visitor), NEW_PERSON]  # pessoa nova: só com a oferta de cadastro aberta
        self.room.names, self.room.entities.listed = names, None
        self.assertEqual(self.app.people_in('sala'), [{'name': 'Visitante', 'id': visitor.id, 'color': '#969696', 'photo': '', 'notes': []}])
        with mock.patch.object(self.app.hub.enrollment, 'active', True):
            self.assertEqual([p['name'] for p in self.app.people_in('sala')], ['Visitante', 'Pessoa nova'])
        self.app.pub.turn_all(False)
        self.turns(1)
        self.assertEqual(self.app.people_in('sala'), [])
        self.assertEqual(self.panel.status()['rooms'][0]['people'],  # o aviso vai no mesmo formato, em cinza
                         [{'name': 'Reconhecimento desligado', 'id': '', 'color': '#969696', 'photo': '', 'notes': []}])

    def test_the_live_image_shows_the_faces_only_when_asked(self):
        self.turns(2)
        self.image = np.full((360, 640, 3), 90, np.uint8)
        port, entities = self.serve(), self.room.entities
        link = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
        self.addCleanup(link.close)
        entities.boxes = [[50.0, 50.0, 20.0, 20.0]]

        def picture(after='0'):
            link.request('GET', f'/api/live?room=sala&after={after}', headers={'X-Remote-User-Groups': 'system-admin'})
            answer = link.getresponse()
            return int(answer.headers['X-Image-Number']), cv2.imdecode(np.frombuffer(answer.read(), np.uint8), cv2.IMREAD_COLOR)

        number, plain = picture()
        self.assertLess(plain.std(), 2)
        self.assertEqual(self.image.std(), 0)  # a imagem do reconhecimento não é riscada
        entities.marks_on = True
        after, marked = picture('x')
        self.assertGreater(after, number)
        self.assertGreater(marked.std(), 2)
        self.assertEqual(self.image.std(), 0)
        self.room.main_size = (1080, 1920)  # secundário achatado: mostrado na proporção do principal
        self.image = np.full((480, 640, 3), 90, np.uint8)
        self.assertEqual(picture()[1].shape[:2], (480, 853))
        self.app.pub.turn_all(False)
        self.app.sync_video(self.room)
        self.assertEqual(self.request(port, 'GET', '/api/live?room=sala')[0], 409)
        self.assertEqual(self.request(port, 'GET', '/api/live?room=nada')[0], 409)
        self.assertFalse(self.panel.status()['rooms'][0]['video'])

    def test_the_video_goes_to_the_page_as_the_camera_sends_it(self):
        self.turns(1)
        port = self.serve()
        script = ("import sys,time; o=sys.stdout.buffer; o.write(b'ftyp..avcC'+bytes([1,0x4d,0x40,0x16])+b'..'); o.flush(); "
                  "time.sleep(.2); o.write(b'quadro'); o.flush()")
        with mock.patch.object(live_video, 'copy_command', lambda source: [sys.executable, '-c', script]):
            link = http.client.HTTPConnection('127.0.0.1', port, timeout=20)
            self.addCleanup(link.close)
            link.request('GET', '/api/video?room=sala', headers={'X-Remote-User-Groups': 'system-admin'})
            answer = link.getresponse()
            self.assertEqual((answer.status, answer.headers['X-Codec']), (200, 'avc1.4D4016'))
            self.assertTrue(answer.read().endswith(b'quadro'))
        with mock.patch.object(live_video, 'copy_command', lambda source: [sys.executable, '-c', "print('hvcC')"]):
            self.assertEqual(self.request(port, 'GET', '/api/video?room=sala')[0], 409)
        with mock.patch.object(live_video, 'copy_command', lambda source: [sys.executable, '-c', '']):
            for _ in range(live_video.MAX_VIEWERS + 1):  # as que falham também devolvem o lugar
                self.assertIn('não mandou', json.loads(self.request(port, 'GET', '/api/video?room=sala')[1])['error'])
        with mock.patch.object(live_video, '_viewers', threading.BoundedSemaphore(1)) as places:
            places.acquire()
            self.assertIn('demais', json.loads(self.request(port, 'GET', '/api/video?room=sala')[1])['error'])
        sps = bytes([0x67, 0x4d, 0, 22, 9, 9])
        header = b'stsd....' + b'avc1' + bytes(24) + (640).to_bytes(2, 'big') + (360).to_bytes(2, 'big') + b'..avcC' + bytes(
            [1, 0x4d, 0, 22, 255, 225, 0, 6]) + sps
        fixed, old, new = live_video.without_wait(header)
        self.assertEqual((old, new[3], live_video.codec_of(fixed), len(fixed)), (sps, 11, 'avc1.4D000B', len(header)))
        self.assertEqual(live_video.without_wait(fixed), (fixed, b'', b''))  # já não espera: fica como está
        command = live_video.copy_command('rtsp://x/y')
        self.assertEqual((command[command.index('-c') + 1], '-rtsp_transport' in command), ('copy', True))
        self.app.pub.turn_all(False)
        self.app.sync_video(self.room)
        self.assertEqual(self.request(port, 'GET', '/api/video?room=sala')[0], 409)

    def test_the_face_boxes_reach_the_page_as_soon_as_they_change(self):
        self.turns(1)
        port, entities = self.serve(), self.room.entities
        entities.boxes = [[1.0, 2.0, 3.0, 4.0]]
        self.assertEqual(json.loads(self.request(port, 'GET', '/api/boxes?room=sala')[1])['boxes'], [])  # botão desligado
        entities.marks_on = True
        first = json.loads(self.request(port, 'GET', '/api/boxes?room=sala')[1])
        self.assertEqual(first['boxes'], entities.boxes)
        with mock.patch.object(panel_module, 'NEW_BOXES', 0.1):
            self.assertEqual(self.panel.boxes('sala', first['version']), first)

    def test_the_camera_turns_by_the_chosen_step(self):
        self.turns(1)
        port, motor = self.serve(), self.panel.motors['sala']

        def post(path, **request):
            code, answer = self.request(port, 'POST', path, json.dumps(request))
            return code, json.loads(answer)

        self.assertIsNone(self.panel.status()['rooms'][0]['move'])
        self.assertEqual(post('/api/move', room='sala', direction='up')[0], 409)
        motor.ready = True
        controls = self.panel.status()['rooms'][0]['move']
        self.assertEqual(([b['direction'] for b in controls['buttons']], controls['step']), (['up', 'left', 'right', 'down'], 'Médio'))
        with mock.patch.object(motor, 'move') as move:
            self.assertEqual(post('/api/step', room='sala', step='Alto')[1]['rooms'][0]['move']['step'], 'Alto')
            self.assertEqual(post('/api/move', room='sala', direction='up')[0], 200)
            move.assert_called_once_with('up', 'Alto')
            for path, wrong in (('/api/move', {'room': 'sala', 'direction': 'x'}), ('/api/move', {'room': 'quarto', 'direction': 'up'}),
                                ('/api/step', {'room': 'sala', 'step': 'x'}), ('/api/step', {'room': 'nada', 'step': 'Alto'})):
                with self.subTest(wrong=wrong):
                    self.assertEqual(post(path, **wrong)[0], 409)
            self.assertEqual(self.request(port, 'POST', '/api/move', '[]')[0], 409)
            move.side_effect = NoAnswer('sem resposta')
            code, answer = post('/api/move', room='sala', direction='up')
        self.assertEqual((code, 'não respondeu' in answer['error']), (409, True))
        self.assertEqual(Panel(self.app.rooms, self.app.pub, self.app.people_in)._step('sala'), 'Alto')  # vale depois de reiniciar

    def test_a_button_of_the_page_is_the_switch_of_home_assistant(self):
        self.turns(1)
        port, entities = self.serve(), self.room.entities
        self.client.publish.reset_mock()

        def press(**request):
            code, answer = self.request(port, 'POST', '/api/switch', json.dumps(request))
            return code, json.loads(answer)

        code, answer = press(room='sala', command='angulo', on=True)
        self.assertEqual((code, answer['warning'], entities.angle_on, self.app.rooms[1].entities.angle_on), (200, '', True, False))
        self.client.publish.assert_not_called()  # este é só da página
        press(room='sala', command='confirmar', on=False)
        self.client.publish.assert_any_call(f'{entities.base}/confirmar/estado', 'OFF', retain=True)
        self.assertEqual(storage.load_switches()[1]['angle_on'], {'sala'})
        self.assertFalse(press(room=None, on=False)[1]['general']['on'])
        self.client.publish.assert_any_call(f'{self.app.pub.base}/geral/estado', 'OFF', retain=True)
        self.assertFalse(storage.load_switches()[0])
        with mock.patch.object(Database, 'change', side_effect=OSError(28, 'cheio')):
            code, answer = press(room='sala', command='foto', on=False)
        self.assertEqual((code, answer['warning'], entities.photo_on), (200, panel_module.NOT_SAVED, False))  # vale até reiniciar, e a página avisa
        for wrong in ({'room': 'sala', 'command': 'movimento', 'on': True}, {'room': 'sala', 'command': 'x', 'on': True},
                      {'room': 'nada', 'command': 'foto', 'on': True}, {'room': 'sala', 'command': 'foto', 'on': 'ON'}, []):
            with self.subTest(wrong=wrong):
                self.assertEqual(self.request(port, 'POST', '/api/switch', json.dumps(wrong))[0], 409)

    def test_the_motion_sensor_of_the_camera_can_be_ignored(self):
        self.room.camera.motion_entity = 'binary_sensor.x'
        with mock.patch.object(self.app.motion, 'moving', return_value=True):
            for on, expected in ((True, True), (False, None), (True, True)):
                self.room.entities.motion_on = on
                self.app.sync_room(self.room)
                self.assertIs(self.room.engine.pace.camera_motion, expected)

    def test_bad_requests_are_answered_and_the_page_goes_on(self):
        self.turns(2)
        port = self.serve()
        self.assertEqual(self.request(port, 'GET', '/api/image?room=nada')[0], 409)
        self.assertEqual(self.request(port, 'GET', '/../options.json')[0], 404)
        self.assertEqual(self.request(port, 'POST', '/api/outra', '{}')[0], 404)
        self.assertEqual(self.request(port, 'POST', '/api/region', '{')[0], 400)
        self.assertEqual(self.request(port, 'POST', '/api/region', '{}', 'text/plain')[0], 400)
        self.assertEqual(self.request(port, 'POST', '/api/region', 'x' * (panel_module.MAX_BODY + 1))[0], 400)
        with mock.patch.object(self.panel, 'state', side_effect=RuntimeError('defeito')):
            self.assertEqual(self.request(port, 'GET', '/api/state?room=sala')[0], 500)
        self.assertTrue(any('defeito' in line for line in self.logged))
        self.assertEqual(self.request(port, 'GET', '/')[0], 200)

    def test_only_home_assistant_can_open_it(self):
        port = self.serve(allowed=panel_module.SUPERVISOR_IP)
        for method, path, body in (('GET', '/', None), ('GET', '/api/status', None), ('POST', '/api/region', '{}')):
            self.assertEqual(self.request(port, method, path, body)[0], 403)

    def test_only_administrators_can_open_it(self):
        port = self.serve()
        for groups, reason in (('system-users', 'Somente administradores'), ('system-admin-x', 'Somente administradores'), (None, 'Atualize o Supervisor')):
            for method, path, body in (('GET', '/', None), ('GET', '/api/status', None), ('GET', '/api/video?room=sala', None), ('POST', '/api/person', '{}')):
                with self.subTest(groups=groups, path=path):
                    status, answer = self.request(port, method, path, body, groups=groups)
                    text = answer.decode() if path == '/' else json.loads(answer)['error']
                    self.assertEqual((status, reason in text), (403, True))
        self.assertEqual(self.request(port, 'GET', '/', groups='system-users, system-admin')[0], 200)

    def test_a_refused_request_is_read_to_the_end(self):
        # recusar antes de o corpo chegar fechava a conexão, e a resposta se perdia
        port = self.serve(allowed=panel_module.SUPERVISOR_IP)
        with socket.create_connection(('127.0.0.1', port), timeout=10) as link:
            link.sendall(b'POST /api/region HTTP/1.0\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n')
            time.sleep(0.2)
            link.sendall(b'{}')
            time.sleep(0.2)
            self.assertIn(b' 403 ', link.recv(100))

    def test_a_busy_app_and_a_taken_port_are_only_reported(self):
        with mock.patch.object(panel_module, 'ANSWER', 0.01), self.assertRaisesRegex(Refused, 'ocupado'):
            self.panel.ask(self.panel.status)
        self.panel.tick()  # o pedido abandonado é descartado
        with mock.patch.object(panel_module, 'ThreadingHTTPServer', side_effect=OSError('porta em uso')):
            self.assertIsNone(self.panel.start())
        self.assertIn('porta em uso', self.logged[-1])

    def test_the_grid_of_the_page_is_the_one_of_the_rules(self):
        self.assertIn(f'colunas = {rules.COLUMNS}, linhas = {rules.ROWS}', panel_module.PAGE.read_text(encoding='utf-8'))
        for state in (NONE, ON, TURNED, WAITING, LOST):
            self.assertEqual(len(panel_module.REGION_TEXTS[state]), 2)  # toda situação tem os textos prontos
