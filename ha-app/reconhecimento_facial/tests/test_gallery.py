"""Galeria: comparação, margem entre pessoas, aprendizado, cadastro e exclusão."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from facerec.config import Settings, migrate_option_keys
from facerec.gallery import MAX_PROTOTYPES, Gallery, GalleryStore, PhotoStore
from facerec.gallery.gallery import VARIED_PER_CAPTURE, fit_prototypes
from facerec.gallery.sample import (
    FRONT, LEFT, RIGHT, SAMPLE_FORMAT, UNMEASURED, SampleInfo, info_of, side_of, sides_count, sides_text, with_info,
)
from facerec.gallery.suspects import Strong

from tests.helpers import random_person, sample_of, with_similarity


def make_gallery(directory: Path) -> Gallery:
    return Gallery(GalleryStore(directory / 'gallery.json'), PhotoStore(directory / 'photos'))


class GalleryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.gallery = make_gallery(self.dir)
        self.ana, self.bia = random_person(), random_person()

    def tearDown(self):
        self.tmp.cleanup()

    def test_each_person_keeps_the_own_color(self):
        people = [self.gallery.enroll([sample_of(random_person())], f'Pessoa {n}') for n in range(8)]
        hues = [p.hue for p in people]
        apart = [min(abs(a - b), 180 - abs(a - b)) for i, a in enumerate(hues) for b in hues[:i]]
        self.assertGreaterEqual(min(apart), 5)  # nem com oito pessoas duas ficam com a mesma cor
        self.gallery.rename(people[0], 'Outro nome')
        visitor = self.gallery.enroll([sample_of(random_person())])
        self.assertEqual((people[0].hue, visitor.hue), (hues[0], None))
        self.gallery.name_visitor(visitor, 'Visita', [])
        self.assertIsNotNone(visitor.hue)
        self.assertEqual([i.hue for i in make_gallery(self.dir).identities], [*hues, visitor.hue])  # vale depois de reiniciar

    def test_a_gallery_without_colors_receives_them_when_opened(self):
        ana = self.gallery.enroll([sample_of(self.ana)], 'Ana')
        given, ana.hue = ana.hue, None
        self.gallery.store.save([{k: v for k, v in ana.to_dict().items() if k != 'hue'}])
        self.assertEqual(make_gallery(self.dir).identities[0].hue, given)

    def test_evaluate_gives_best_person_and_margin(self):
        self.gallery.enroll([sample_of(self.ana) for _ in range(8)], 'Ana')
        self.gallery.enroll([sample_of(self.bia) for _ in range(8)], 'Bia')
        m = self.gallery.evaluate(sample_of(self.ana))
        self.assertEqual(m.name, 'Ana')
        self.assertEqual(m.runner_up, 'Bia')
        self.assertGreater(m.margin, 0.5)

    def test_enroll_with_existing_name_adds_to_that_person(self):
        first = self.gallery.enroll([sample_of(self.ana) for _ in range(8)], 'Ana')
        second = self.gallery.enroll([sample_of(self.ana, 0.2) for _ in range(8)], 'Ana')
        self.assertIs(first, second)
        self.assertEqual(len(self.gallery.identities), 1)

    def test_learn_only_inside_the_safe_range(self):
        ana = self.gallery.enroll([sample_of(self.ana) for _ in range(8)], 'Ana')
        before = len(ana.prototypes)
        self.assertFalse(self.gallery.learn(ana, sample_of(self.ana), 0.55, 0.6))  # pouco seguro
        self.assertFalse(self.gallery.learn(ana, sample_of(ana.prototypes[0], 0.01), 0.9, 0.6))  # quase igual: nada novo
        self.assertTrue(self.gallery.learn(ana, sample_of(self.ana), 0.7, 0.6))
        self.assertEqual(len(ana.prototypes), before + 1)

    def test_learn_keeps_the_enrollment_sample(self):
        ana = self.gallery.enroll([sample_of(self.ana) for _ in range(8)], 'Ana')
        first = ana.prototypes[0]
        for _ in range(MAX_PROTOTYPES + 10):
            self.gallery.learn(ana, sample_of(self.ana), 0.7, 0.6)
        self.assertEqual(len(ana.prototypes), MAX_PROTOTYPES)
        self.assertIs(ana.prototypes[0], first)

    def test_guided_samples_at_night_keep_the_day_samples(self):
        # cadastro cheio só com amostras de dia; o cadastro guiado à noite (infravermelho) traz
        # amostras de outro jeito: as de dia não podem sumir só por serem mais antigas
        night = with_similarity(self.ana, 0.3)  # a mesma pessoa no infravermelho: bem diferente
        ana = self.gallery.enroll([sample_of(self.ana, 0.05)], 'Ana')
        first = ana.prototypes[0]
        for _ in range(MAX_PROTOTYPES - 1):
            ana.prototypes.append(with_similarity(self.ana, 0.75))
        day = list(ana.prototypes)
        added = self.gallery.add_samples(ana, [with_similarity(night, 0.75) for _ in range(15)])
        self.assertGreaterEqual(added, 10)
        self.assertEqual(len(ana.prototypes), MAX_PROTOTYPES)
        self.assertIs(ana.prototypes[0], first)
        kept_day = sum(any(p is d for d in day) for p in ana.prototypes)
        self.assertGreaterEqual(kept_day, 8)  # antes: só as 15 mais novas de dia ficavam, sem a do cadastro
        self.assertGreaterEqual(len(ana.prototypes) - kept_day, 8)  # e as de noite também
        self.assertGreater(self.gallery.similarity(ana, with_similarity(self.ana, 0.75)), 0.5)
        self.assertGreater(self.gallery.similarity(ana, with_similarity(night, 0.75)), 0.5)

    def test_the_most_repeated_sample_leaves_first(self):
        ana = self.gallery.enroll([sample_of(self.ana, 0.05)], 'Ana')
        varied = [with_similarity(self.ana, 0.7) for _ in range(MAX_PROTOTYPES - 2)]
        twin = sample_of(varied[3], 0.01)  # quase igual a uma que já está lá
        ana.prototypes += varied + [twin]
        self.gallery.learn(ana, with_similarity(self.ana, 0.7), 0.7, 0.6)  # passou do limite: uma sai
        self.assertEqual(len(ana.prototypes), MAX_PROTOTYPES)
        self.assertFalse(any(p is varied[3] for p in ana.prototypes))  # a mais antiga das gêmeas
        self.assertTrue(any(p is twin for p in ana.prototypes))

    def test_restored_samples_bring_back_the_enrollment_sample(self):
        # cadastro guiado no escuro (antes dos dois conjuntos) tirou as amostras de luz normal
        night = with_similarity(self.ana, 0.3)  # o infravermelho é bem diferente
        old = [sample_of(self.ana, 0.05)] + [with_similarity(self.ana, 0.75) for _ in range(MAX_PROTOTYPES - 1)]
        ana = self.gallery.enroll([night], 'Ana')
        survivors = [o.round(5) for o in old[15:]]  # as 15 mais novas tinham ficado (gravadas com 5 casas)
        dark = [with_similarity(night, 0.75) for _ in range(15)]
        ana.prototypes, ana.night_prototypes = survivors + dark, []
        kept = self.gallery.restore_samples(ana, [o.tolist() for o in old])
        self.assertEqual(kept, MAX_PROTOTYPES)  # todas as antigas voltaram
        self.assertEqual(len(ana.prototypes), MAX_PROTOTYPES)
        self.assertTrue(np.allclose(ana.prototypes[0], old[0], atol=1e-6))
        self.assertEqual(len(ana.night_prototypes), 15)  # as do escuro foram para pouca luz
        self.assertGreater(self.gallery.similarity(ana, with_similarity(night, 0.75)), 0.5)

    def test_low_light_samples_have_their_own_limit(self):
        ana = self.gallery.enroll([sample_of(self.ana, 0.05)], 'Ana')
        normal = [with_similarity(self.ana, 0.7) for _ in range(MAX_PROTOTYPES - 1)]
        ana.prototypes += normal
        night = with_similarity(self.ana, 0.3)
        for _ in range(MAX_PROTOTYPES + 10):
            self.gallery.learn(ana, with_similarity(night, 0.7), 0.7, 0.6, night=True)
        self.assertEqual(len(ana.prototypes), MAX_PROTOTYPES)
        self.assertEqual(len(ana.night_prototypes), MAX_PROTOTYPES)
        self.assertTrue(all(any(p is n for p in ana.prototypes) for n in normal))

    def test_gallery_with_low_light_samples_is_saved_and_read_back(self):
        ana = self.gallery.enroll([sample_of(self.ana)], 'Ana', night=True)
        self.assertEqual((len(ana.prototypes), len(ana.night_prototypes)), (0, 1))
        self.gallery.save(force=True)
        again = make_gallery(self.dir).by_name('Ana')
        self.assertEqual((len(again.prototypes), len(again.night_prototypes)), (0, 1))
        self.assertEqual(again.samples_text(), '0 + 1 com luminosidade baixa')

    def test_delete_removes_samples_and_photo(self):
        ana = self.gallery.enroll([sample_of(self.ana) for _ in range(8)], 'Ana')
        self.gallery.save_photo(ana, b'jpeg', 300.0)
        self.assertTrue(self.gallery.has_photo(ana))
        self.gallery.delete([ana.id.lower()])
        self.assertEqual(self.gallery.identities, [])
        self.assertFalse((self.dir / 'photos' / f'{ana.id}.jpg').exists())

    def test_saved_gallery_reloads_the_same(self):
        ana = self.gallery.enroll([sample_of(self.ana) for _ in range(8)], 'Ana')
        self.gallery.save_photo(ana, b'jpeg', 300.0)
        self.gallery.save(force=True)
        again = make_gallery(self.dir)
        self.assertEqual([(i.id, i.name, round(i.photo_score)) for i in again.identities], [(ana.id, 'Ana', 300)])


def measured(person, yaw: float, quality: float):
    return with_info(with_similarity(person, 0.7), SampleInfo('Sala', 1e9, yaw=yaw, quality=quality))


class AngleSetsTest(unittest.TestCase):
    """Frente e os dois lados: cada conjunto com seu limite, e a pior das parecidas é a que sai."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.gallery = make_gallery(Path(self.tmp.name))
        self.person = random_person()
        self.ana = self.gallery.enroll([sample_of(self.person, 0.05)], 'Ana')

    def tearDown(self):
        self.tmp.cleanup()

    def many(self, yaw: float, quality: float, n: int = MAX_PROTOTYPES) -> list:
        return [measured(self.person, yaw, quality) for _ in range(n)]

    def test_sides(self):
        self.assertEqual([side_of(measured(self.person, y, 0.5)) for y in (-20, 0, 20, 21, -21)],
                         [FRONT, FRONT, FRONT, LEFT, RIGHT])
        self.assertEqual(side_of(self.person), UNMEASURED)
        self.assertEqual(sides_text([*self.many(0, 1, 3), *self.many(30, 1, 1), *self.many(-30, 1, 1), self.person]),
                         '3 de frente, 2 de lado e 1 sem ângulo')

    def test_each_angle_has_its_own_limit(self):
        self.ana.prototypes += self.many(0, 0.5) + self.many(40, 0.1) + self.many(-40, 0.1)
        for _ in range(5):
            self.gallery.learn(self.ana, measured(self.person, 0, 0.9), 0.7, 0.6)
        count = sides_count(self.ana.prototypes)
        self.assertEqual([count[s] for s in (FRONT, LEFT, RIGHT)], [MAX_PROTOTYPES] * 3)

    def test_with_the_set_full_a_worse_sample_is_refused_and_a_better_one_replaces(self):
        good = self.many(0, 0.5)
        self.ana.prototypes += good
        twins = [with_info(sample_of(g, 0.02), SampleInfo('Sala', 1e9, yaw=0.0, quality=0.1)) for g in good[:3]]
        for twin in twins:  # a mais parecida com uma boa é a pior das duas: não entra
            self.assertFalse(self.gallery.learn(self.ana, twin, 0.7, 0.6))
        self.assertTrue(all(any(p is g for p in self.ana.prototypes) for g in good))
        better = with_info(sample_of(good[0], 0.02), SampleInfo('Sala', 1e9, yaw=0.0, quality=0.9))
        self.assertTrue(self.gallery.learn(self.ana, better, 0.7, 0.6))
        self.assertFalse(any(p is good[0] for p in self.ana.prototypes))

    def test_with_room_even_a_weak_sample_enters(self):
        self.assertEqual(self.gallery.add_samples(self.ana, self.many(0, 0.01, 1)), 1)
        self.assertEqual(self.gallery.outranked, 0)

    def test_guided_counts_only_what_stayed(self):
        good = self.many(0, 0.5)
        self.ana.prototypes += good
        near = [with_info(with_similarity(g, 0.8), SampleInfo('Sala', 1e9, yaw=0.0, quality=0.1)) for g in good[:4]]
        added = self.gallery.add_samples(self.ana, near)
        stayed = sum(any(p is n for p in self.ana.prototypes) for n in near)
        self.assertGreater(self.gallery.outranked, 0)
        self.assertGreaterEqual(added, stayed)  # a média dos rostos também é candidata
        self.assertEqual(len(self.gallery.entries[-1][2]), added)

    def test_old_samples_without_angle_only_use_the_free_space(self):
        old = [with_similarity(self.person, 0.7) for _ in range(MAX_PROTOTYPES)]
        kept = fit_prototypes(old + self.many(0, 0.1) + self.many(40, 0.1))
        self.assertEqual(sides_count(kept)[UNMEASURED], MAX_PROTOTYPES)  # ainda cabem
        kept = fit_prototypes(old + self.many(0, 0.1) + self.many(40, 0.1) + self.many(-40, 0.1, 30))
        self.assertEqual(sides_count(kept)[UNMEASURED], 15)
        kept = fit_prototypes(old + self.many(0, 0.1) + self.many(40, 0.1) + self.many(-40, 0.1))
        self.assertTrue(any(k is old[0] for k in kept))  # a do cadastro nunca sai

    def test_the_place_of_a_suspended_sample_is_kept(self):
        self.ana.prototypes += self.many(0, 0.5)
        out = self.ana.prototypes[5]
        self.gallery.suspend([(self.ana.id, False, out, Strong('', 'Bia', ('teste',)))])
        self.gallery.learn(self.ana, measured(self.person, 0, 0.9), 0.7, 0.6)
        self.assertEqual(sides_count(self.ana.prototypes)[FRONT], MAX_PROTOTYPES - 1)

    def renewal(self, stored, quality, yaw=0.0, night=False, near=0.9):
        """Aprende um rosto quase igual a `stored`, a segunda amostra da pessoa. Devolve (entrou, a guardada saiu)."""
        self.ana.prototypes = [self.ana.prototypes[0], stored]
        self.ana.night_prototypes = []
        new = with_info(with_similarity(stored, near), SampleInfo('Sala', 1e9, yaw=yaw, quality=quality))
        entered = self.gallery.learn(self.ana, new, near, 0.6, night)
        return entered, not any(p is stored for p in self.ana.all_prototypes)

    def test_near_duplicate_takes_the_place_of_the_old_format(self):
        old = with_similarity(self.person, 0.7)
        self.assertEqual(self.renewal(old, 0.1), (True, True))
        self.assertEqual(self.gallery.renewed, 1)
        self.assertEqual(info_of(self.ana.prototypes[-1]).format, SAMPLE_FORMAT)
        self.assertEqual(self.renewal(old, 0.09), (False, False))  # fraca demais para tomar o lugar
        self.assertEqual(self.renewal(old, None), (False, False))  # sem nota, a nova também é de formato antigo
        self.assertEqual(self.renewal(old, 0.9, yaw=None), (False, False))
        self.assertEqual(self.renewal(old, 0.9, night=True), (False, False))  # a de luz normal fica
        self.assertEqual(self.renewal(old, 0.9, near=0.8), (True, False))  # diferente: entra sem tirar nenhuma
        self.assertEqual(self.gallery.renewed, 0)

    def test_near_duplicate_of_the_current_format_needs_a_better_quality(self):
        stored = measured(self.person, 0, 0.5)
        self.assertEqual(self.renewal(stored, 0.6), (True, True))
        self.assertEqual(self.gallery.renewed, 0)  # não era de formato antigo
        self.assertEqual(self.renewal(stored, 0.5), (False, False))
        self.assertEqual(self.renewal(stored, 0.9, yaw=40.0), (False, False))  # outro ângulo não tira

    def test_enrollment_sample_never_gives_its_place(self):
        first = self.ana.prototypes[0]
        near = with_info(with_similarity(first, 0.9), SampleInfo('Sala', 1e9, yaw=0.0, quality=0.9))
        self.assertFalse(self.gallery.learn(self.ana, near, 0.9, 0.6))
        self.assertEqual(self.gallery.add_samples(self.ana, [near]), 0)
        self.assertIs(self.ana.prototypes[0], first)

    def test_old_sample_stays_when_the_new_one_does_not_fit(self):
        old = with_similarity(self.person, 0.7)
        full = self.many(0, 0.9)
        self.ana.prototypes += [old, *full]
        new = with_info(with_similarity(old, 0.9), SampleInfo('Sala', 1e9, yaw=0.0, quality=0.1))
        with mock.patch('facerec.gallery.gallery.fit_prototypes', side_effect=lambda p, reserved: p[:-1]):
            self.assertFalse(self.gallery.learn(self.ana, new, 0.9, 0.6))
        self.assertTrue(any(p is old for p in self.ana.prototypes))
        self.assertEqual(len(self.ana.prototypes), len(full) + 2)
        self.ana.night_prototypes = [old]
        self.ana.prototypes = [self.ana.prototypes[0]]
        with mock.patch('facerec.gallery.gallery.fit_prototypes', side_effect=lambda p, reserved: p[:-1]):
            self.assertFalse(self.gallery.learn(self.ana, new, 0.9, 0.6, night=True))
        self.assertIs(self.ana.night_prototypes[0], old)

    def test_guided_capture_renews_the_old_format(self):
        old = [with_similarity(self.person, 0.7) for _ in range(4)]
        self.ana.prototypes += old
        new = [with_info(with_similarity(e, 0.9), SampleInfo('Sala', 1e9, yaw=0.0, quality=0.3)) for e in old]
        self.assertGreaterEqual(self.gallery.add_samples(self.ana, new), 4)
        self.assertEqual(self.gallery.renewed, 4)
        self.assertFalse(any(p is e for p in self.ana.prototypes for e in old))

    def test_capture_keeps_the_best_of_each_angle(self):
        faces = self.many(0, 0.1, 30) + self.many(0, 0.8, 10) + self.many(40, 0.1, 5)
        chosen = self.gallery.select_prototypes(faces)
        self.assertTrue(all(any(c is f for c in chosen) for f in faces[30:]))
        self.assertLessEqual(max(sides_count(chosen).values()), VARIED_PER_CAPTURE)


class OptionsTest(unittest.TestCase):
    def test_old_option_wins_over_new_default(self):
        options = migrate_option_keys({'limiar': 0.55, 'threshold': 0.5, 'fonte': 'rtsp://x', 'threads': 3})
        self.assertEqual(options, {'threshold': 0.55, 'threads': 3,
                                   'cameras': [{'room': 'Sala', 'source': 'rtsp://x'}]})

    def test_settings_from_options(self):
        s = Settings.from_options({'comodo': 'Escritório', 'nomes': ['face-1 = Ana'], 'margin': 0.1})
        self.assertEqual((s.cameras[0].room, s.fixed_names, s.margin), ('Escritório', {'FACE-1': 'Ana'}, 0.1))

    def test_single_camera_options_become_a_list(self):
        # versão 0.7 (source/room) com o padrão novo (cameras) ao lado: vale o que a pessoa configurou
        options = migrate_option_keys({'source': 'rtsp://sala', 'room': 'Sala', 'threshold': 0.5,
                                       'cameras': [{'room': 'Padrão', 'source': 'rtsp://padrao'}]})
        self.assertEqual(options, {'threshold': 0.5, 'cameras': [{'room': 'Sala', 'source': 'rtsp://sala'}]})

    def test_cameras(self):
        s = Settings.from_options({'cameras': [{'room': 'Sala', 'source': 'rtsp://a'},
                                               {'room': 'Escritório', 'source': 'rtsp://b', 'article': 'o'},
                                               {'room': '', 'source': 'rtsp://sem-nome'}]})
        self.assertEqual([(c.room, c.slug, c.in_room, c.of_room) for c in s.cameras],
                         [('Sala', 'sala', 'no ambiente Sala', 'do ambiente Sala'),
                          ('Escritório', 'escritorio', 'no ambiente Escritório', 'do ambiente Escritório')])


if __name__ == '__main__':
    unittest.main()
