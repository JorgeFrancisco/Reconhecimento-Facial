"""Amostras suspeitas (avisa) e suspensas (saem do reconhecimento sem se perder), com pessoas inventadas."""

from __future__ import annotations

import contextlib
import io
import itertools
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from facerec import suspect_watch
from facerec.config import CameraConfig, Settings
from facerec.enrollment import Candidate, Enrollment
from facerec.gallery import MAX_PROTOTYPES, Gallery, GalleryStore, Identity, PhotoStore
from facerec.gallery.suspects import ENTRY, MISFIT, OTHER_PERSON, Strong, entry_evidence, find_suspects, fingerprint
from facerec.gallery.suspended import FROM_ENTRY, FROM_GALLERY, SuspendedStore
from facerec.hub import Hub
from facerec.presence import Presence
from facerec.suspect_watch import SuspectWatch

from .helpers import FakeDetector, FakeQuality, FakeRecognizer, random_person, unit, with_similarity


def photos_of(person: np.ndarray, n: int, closeness: float = 0.72) -> list[np.ndarray]:
    """Fotos diferentes da mesma pessoa: ~0,5 entre si, como as de verdade."""
    return [with_similarity(person, closeness) for _ in range(n)]


class SuspectsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.logs = io.StringIO()
        redirect = contextlib.redirect_stdout(self.logs)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)
        self.gallery = self.open()
        self.people = {}

    def open(self) -> Gallery:
        return Gallery(GalleryStore(self.dir / 'gallery.json'), PhotoStore(self.dir / 'photos'))

    def add(self, name: str, n: int, night: int = 0) -> Identity:
        person = self.people.setdefault(name, random_person())
        identity = Identity(f'FACE-0000000{len(self.gallery.identities)}', photos_of(person, n), name,
                            night_prototypes=photos_of(person, night))
        self.gallery.identities.append(identity)
        self.gallery.mark_dirty()
        return identity

    def files(self) -> dict[str, bytes]:
        return {p.name: p.read_bytes() for p in self.dir.rglob('*') if p.is_file() and 'suspects' not in p.name}


class RuleTest(SuspectsTest):
    def test_clean_galleries_have_no_alert(self):
        for n in (2, 4, 8, 20, 40):
            self.gallery.identities.clear()
            for name in ('Ana', 'Bia', 'Cleo'):
                self.add(name, n, night=n // 4)
            self.assertEqual(find_suspects(self.gallery), [], n)

    def test_finds_the_samples_of_another_enrolled_person(self):
        for n in (8, 20, 40):
            for wrong in (1, 2, 3, 5):
                with self.subTest(n=n, wrong=wrong):
                    self.gallery.identities.clear()
                    ana, bia = self.add('Ana', n), self.add('Bia', n)
                    intruders = photos_of(self.people['Bia'], wrong)
                    ana.prototypes += intruders
                    found = find_suspects(self.gallery)
                    self.assertEqual({s.sample for s in found}, {fingerprint(e) for e in intruders})
                    for s in found:
                        self.assertEqual((s.kind, s.identity_id, s.resembles_id), (OTHER_PERSON, ana.id, bia.id))
                        self.assertGreaterEqual(len(s.evidence), 3)

    def test_finds_a_group_of_someone_not_enrolled(self):
        for wrong in (1, 2, 3):
            with self.subTest(wrong=wrong):
                self.gallery.identities.clear()
                ana = self.add('Ana', 20)
                self.add('Bia', 20)
                intruders = photos_of(random_person(), wrong)
                ana.night_prototypes += intruders
                found = find_suspects(self.gallery)
                self.assertEqual({s.sample for s in found}, {fingerprint(e) for e in intruders})
                self.assertEqual({(s.kind, s.drawer) for s in found}, {(MISFIT, 'luminosidade baixa')})

    def test_one_high_similarity_alone_is_not_enough(self):
        ana, bia = self.add('Ana', 10), self.add('Bia', 10)
        mixed = unit(self.people['Ana'] + bia.prototypes[0])  # é da Ana, e quase igual a uma só da Bia
        self.assertGreater(float(mixed @ bia.prototypes[0]), 0.6)
        ana.prototypes.append(mixed)
        self.assertEqual(find_suspects(self.gallery), [])

    def test_too_small_to_judge(self):
        ana = self.add('Ana', 2)
        self.add('Bia', 20)
        ana.prototypes += photos_of(self.people['Bia'], 1)
        self.assertEqual(find_suspects(self.gallery), [])

    def test_two_ids_with_the_same_name_are_one_person(self):
        person = self.add('Ana', 10)
        other = self.add('Ana', 10)
        self.assertNotEqual(person.id, other.id)
        self.assertEqual(find_suspects(self.gallery), [])

    def test_fingerprint_survives_saving(self):
        ana = self.add('Ana', 40)
        self.assertEqual([fingerprint(e) for e in ana.prototypes],
                         [fingerprint(e) for e in self.open().identities[0].prototypes])
        self.assertEqual(len({fingerprint(e) for e in ana.prototypes}), 40)

    def test_entry_needs_a_base_and_three_evidences(self):
        ana, bia = random_person(), random_person()
        own = photos_of(ana, 8)
        self.assertIsNone(entry_evidence(photos_of(ana, 10), own, {}))
        self.assertIsNone(entry_evidence(photos_of(bia, 10), own[:2], {}))
        self.assertIsNone(entry_evidence([], own, {}))
        who, evidence, _ = entry_evidence(photos_of(bia, 10), own, {'Bia': photos_of(bia, 8)})
        self.assertEqual((who, len(evidence)), ('Bia', 4))
        self.assertIsNone(entry_evidence(photos_of(bia, 10), own, {})[0])


class WatchTest(SuspectsTest):
    def contaminated(self, wrong: int = 2) -> SuspectWatch:
        self.ana = self.add('Ana', 10)
        self.add('Bia', 10)
        self.ana.prototypes += photos_of(self.people['Bia'], wrong)
        self.gallery.mark_dirty()
        return SuspectWatch(self.gallery)

    def test_alerting_changes_nothing_in_the_gallery(self):
        watch = self.contaminated()
        samples = [e for i in self.gallery.identities for e in i.all_prototypes]
        copies, files = [e.copy() for e in samples], self.files()
        probes = photos_of(self.people['Ana'], 20) + photos_of(self.people['Bia'], 20) + [random_person() for _ in range(20)]
        before = [self.gallery.evaluate(p) for p in probes]
        watch.check_now()
        self.assertEqual(watch.count, 2)
        self.assertEqual(self.files(), files)
        after = [e for i in self.gallery.identities for e in i.all_prototypes]
        self.assertTrue(all(a is b for a, b in zip(samples, after, strict=True)))
        self.assertTrue(all(np.array_equal(a, b) for a, b in zip(copies, after, strict=True)))
        self.assertEqual([(m.name, m.sim, m.margin, m.scores) for m in before],
                         [(m.name, m.sim, m.margin, m.scores) for m in map(self.gallery.evaluate, probes)])
        self.gallery.save(force=True)
        self.assertEqual(self.files(), files)  # nem ficou marcada para gravar

    def test_every_alert_is_justified_in_the_log_and_in_the_file(self):
        watch = self.contaminated()
        watch.check_now()
        saved = json.loads((self.dir / 'suspects.json').read_text(encoding='utf-8'))['alertas']
        self.assertEqual(len(saved), 2)
        for alert in saved.values():
            self.assertGreaterEqual(len(alert['evidencias']), 3)
            self.assertTrue(alert['medidas'])
            sample = alert['amostras'][0]
            self.assertEqual(sample['amostra'], fingerprint(self.ana.prototypes[sample['posicao'] - 1]))
            self.assertIn(f'amostra {sample["amostra"]}', self.logs.getvalue())
            self.assertIn(alert['evidencias'][0], self.logs.getvalue())
        self.assertIn('As suspeitas permanecem em uso', watch.text())
        self.assertNotIn('prototypes', json.dumps(saved))

    def test_restart_keeps_the_date_and_does_not_repeat_the_log(self):
        watch = self.contaminated()
        watch.check_now()
        since = [a['desde'] for a in watch.alerts.values()]
        self.logs.truncate(0)
        again = SuspectWatch(self.open())
        again.check_now()
        self.assertEqual([a['desde'] for a in again.alerts.values()], since)
        self.assertNotIn('Amostra suspeita:', self.logs.getvalue())

    def test_closed_alert_goes_to_the_history_with_its_reason(self):
        watch = self.contaminated()
        watch.check_now()
        self.ana.prototypes = self.ana.prototypes[:10]
        watch.check_now()
        self.assertEqual((watch.count, len(watch.history)), (0, 2))
        self.assertTrue(all(a['evidencias'] and a['fim'] == 'a amostra não está mais na galeria' for a in watch.history))

    def test_deleted_person_leaves_the_record(self):
        watch = self.contaminated()
        watch.check_now()
        self.gallery.delete([self.ana.id])
        watch.check_now()
        self.assertEqual((watch.alerts, watch.history), ({}, []))

    def test_half_wrong_says_which_side_is_unknown(self):
        watch = self.contaminated(wrong=6)
        watch.check_now()
        self.assertTrue(watch.alerts)
        self.assertTrue(all('a certa pode ser a outra parte' in a['atencao'] for a in watch.alerts.values()))

    def test_one_person_per_tick_and_only_when_something_changed(self):
        watch = self.contaminated()
        for _ in range(7):  # começa, 2 pessoas, 2 vezes a procura de pares parecidos, termina
            watch.tick()
        self.assertEqual((watch.count, watch.version), (2, 1))
        with mock.patch.object(suspect_watch.time, 'monotonic', return_value=watch._next_check + 1):
            for _ in range(5):
                watch.tick()
        self.assertEqual(watch.version, 1)

    def test_failures_never_stop_the_app(self):
        watch = self.contaminated()
        with mock.patch.object(suspect_watch, 'inspect', side_effect=RuntimeError('x')):
            self.assertEqual(watch.tick(), '')
        with mock.patch.object(suspect_watch.os, 'replace', side_effect=OSError('disco cheio')):
            watch.check_now()
        self.assertEqual(watch.count, 2)
        (self.dir / 'suspects.json').write_text('{"alertas": [', encoding='utf-8')
        self.assertEqual(SuspectWatch(self.gallery).alerts, {})
        self.assertTrue((self.dir / 'suspects.json.ilegivel').exists())

    def test_report_fits_in_home_assistant(self):
        watch = self.contaminated()
        watch.check_now()
        alert = next(iter(watch.alerts.values()))
        watch.alerts = {str(n): alert for n in range(100)}
        report = watch.report()
        self.assertLess(len(json.dumps(report).encode()), 16000)
        self.assertEqual(report['total_de_alertas'], 100)
        self.assertTrue(report['alertas'])


class EntryTest(SuspectsTest):
    """O que entra num cadastro que já existia é comparado com o que havia antes."""

    def hub(self) -> Hub:
        settings = Settings(cameras=[CameraConfig('Sala', 'rtsp://x', 'a')])
        return Hub(settings, self.gallery, FakeDetector(), FakeRecognizer(), FakeQuality())

    def test_enroll_with_the_name_of_someone_else(self):
        ana = self.add('Ana', 8)
        self.add('Bia', 8)
        hub = self.hub()
        self.gallery.protect = False
        self.gallery.enroll(photos_of(self.people['Bia'], 12), 'Ana')
        self.assertIn('não combinam com Ana e parecem Bia', hub.suspects.tick())
        alert = next(iter(hub.suspects.alerts.values()))
        self.assertEqual((alert['tipo'], alert['id'], alert['parece']), (ENTRY, ana.id, 'Bia'))
        self.assertEqual(len(ana.prototypes), 8 + len(alert['amostras']))  # guardou tudo: só avisa
        hub.suspects.check_now()
        self.assertIn(ENTRY, {a['tipo'] for a in hub.suspects.alerts.values()})  # maioria errada: o aviso continua

    def test_right_person_has_no_warning(self):
        ana = self.add('Ana', 8)
        self.add('Bia', 8)
        hub = self.hub()
        self.gallery.enroll(photos_of(self.people['Ana'], 12), 'Ana')
        self.gallery.add_samples(ana, photos_of(self.people['Ana'], 12), night=True)
        self.assertEqual((hub.suspects.tick(), hub.suspects.alerts), ('', {}))

    def test_visitor_joined_to_the_wrong_person(self):
        self.add('Ana', 8)
        visitor = self.gallery.enroll(photos_of(random_person(), 8))
        hub = self.hub()
        self.gallery.name_visitor(visitor, 'Ana', [])
        self.assertIn('não combinam com Ana', hub.suspects.tick())

    def test_guided_capture_of_a_stranger_warns_in_the_result(self):
        ana = self.add('Ana', 8)
        hub = self.hub()
        hub.start_guided(ana.id, now=0.0)
        stranger = random_person()
        hub.guided.capture.samples = photos_of(stranger, 10)
        hub.guided.capture.nights = [False] * 10
        before = len(ana.prototypes)
        message = hub.stop_guided()
        self.assertTrue(message.startswith('ATENÇÃO: as amostras novas não combinam com Ana'), message)
        self.assertGreater(len(ana.prototypes), before)



class SuspensionTest(SuspectsTest):
    def setUp(self):
        super().setUp()
        self.gallery.protect = True
        self.ana, self.bia = self.add('Ana', 12, night=3), self.add('Bia', 12)
        self.watch = SuspectWatch(self.gallery)

    def contaminate(self, n: int = 2, at: int = 4) -> list[np.ndarray]:
        wrong = photos_of(self.people['Bia'], n)
        self.ana.prototypes[at:at] = wrong
        self.gallery.mark_dirty()
        self.gallery = self.open()  # as amostras como ficam no arquivo
        self.gallery.protect = True
        self.ana, self.bia = self.gallery.identities
        self.watch = SuspectWatch(self.gallery)
        return self.ana.prototypes[at:at + n]

    def test_suspended_sample_leaves_recognition_and_is_kept_whole(self):
        wrong = self.contaminate()
        total = len(self.ana.all_prototypes)
        self.assertEqual(self.gallery.evaluate(wrong[0]).name, 'Ana')
        self.watch.check_now()
        self.assertEqual(self.gallery.evaluate(wrong[0]).name, 'Bia')
        self.assertEqual(len(self.ana.all_prototypes), total - 2)
        held = SuspendedStore(self.dir / 'suspended.json').samples
        self.assertEqual([s.index for s in held], [4, 5])
        for record, sample in zip(held, wrong, strict=True):
            self.assertTrue(np.array_equal(record.vector, sample))
            self.assertEqual((record.code, record.identity_id, record.person, record.origin, record.night),
                             (fingerprint(sample), self.ana.id, 'Ana', FROM_GALLERY, False))
            self.assertEqual((record.resembles, record.resembles_id, len(record.evidence)), ('Bia', self.bia.id, 4))
        self.assertEqual({a['fim'] for a in self.watch.history}, {'suspensa automaticamente'})
        self.assertEqual((self.watch.count, self.watch.suspended_report()['total']), (0, 2))
        self.assertIn('SUSPENSA Ana', self.watch.text())

    def test_restore_brings_everything_back_byte_by_byte(self):
        self.contaminate(3)
        original = (self.dir / 'gallery.json').read_bytes()
        self.watch.check_now()
        self.gallery = self.open()  # também depois de reiniciar
        self.gallery.protect = True
        self.assertNotEqual((self.dir / 'gallery.json').read_bytes(), original)
        done = self.gallery.restore_suspended(self.gallery.quarantine.samples)
        self.assertEqual(len(done), 3)
        self.assertEqual((self.dir / 'gallery.json').read_bytes(), original)
        watch = SuspectWatch(self.gallery)
        self.assertIn('3 amostras restauradas', watch.note_restored(done))
        watch.check_now()  # a decisão do usuário vale: nem suspende, nem avisa de novo
        self.assertEqual((self.gallery.quarantine.samples, watch.count), ([], 0))
        self.assertIn('restaurada pelo usuário', {a['fim'] for a in watch.history})

    def test_restore_undoes_separate_suspensions_in_order(self):
        self.contaminate(2, at=0)
        original = (self.dir / 'gallery.json').read_bytes()
        verdict = Strong('', 'Bia', ('teste',))
        for _ in range(3):
            self.gallery.suspend([(self.ana.id, False, self.ana.prototypes[1], verdict)])
        self.assertEqual(len(self.gallery.restore_suspended(self.gallery.quarantine.samples)), 3)
        self.assertEqual((self.dir / 'gallery.json').read_bytes(), original)

    def test_restoring_the_only_sample_does_not_duplicate_it(self):
        self.ana.prototypes, self.ana.night_prototypes = self.ana.prototypes[:1], []
        self.gallery.suspend([(self.ana.id, False, self.ana.prototypes[0], Strong('', 'Bia', ('teste',)))])
        self.assertEqual(len(self.ana.prototypes), 1)  # sem ela, a pessoa ficaria sem nenhuma
        self.assertEqual(len(self.gallery.restore_suspended(self.gallery.quarantine.samples)), 1)
        self.assertEqual((len(self.ana.prototypes), self.gallery.quarantine.samples), (1, []))

    def test_restore_one_by_one_in_any_order(self):
        self.contaminate(3)
        self.ana.night_prototypes[1:1] = photos_of(self.people['Bia'], 1)
        self.gallery.mark_dirty()
        self.gallery.save(force=True)
        original = (self.dir / 'gallery.json').read_bytes()
        for order in itertools.permutations(range(4)):
            self.gallery = self.open()
            verdict, ana = Strong('', 'Bia', ('teste',)), self.gallery.identities[0]
            day, night = ana.prototypes[4:7], ana.night_prototypes[1]
            self.gallery.suspend([(ana.id, False, day[1], verdict), (ana.id, True, night, verdict)])
            self.gallery.suspend([(ana.id, False, day[0], verdict), (ana.id, False, day[2], verdict)])
            records = list(self.gallery.quarantine.samples)
            self.assertEqual(len(records), 4)
            for n in order:
                self.assertEqual(len(self.gallery.restore_suspended([records[n]])), 1)
            self.assertEqual((self.dir / 'gallery.json').read_bytes(), original, order)
            (self.dir / 'suspended.json').unlink()
            (self.dir / 'suspended.json.bak').unlink()

    def test_alerts_show_the_position_after_the_suspension(self):
        self.contaminate(2)
        self.ana.prototypes += photos_of(random_person(), 1)
        self.watch.check_now()
        alert, = self.watch.alerts.values()
        self.assertEqual(alert['amostras'][0]['posicao'], len(self.ana.prototypes))

    def test_weak_sign_is_only_a_warning(self):
        self.ana.prototypes += photos_of(random_person(), 2)
        self.watch.check_now()
        self.assertEqual({a['tipo'] for a in self.watch.alerts.values()}, {MISFIT})
        self.assertEqual(self.gallery.quarantine.samples, [])

    def refusal(self) -> str:
        self.watch.check_now()
        self.assertEqual(self.gallery.quarantine.samples, [])
        reasons = {a['nao_suspensa'] for a in self.watch.alerts.values() if a['tipo'] == OTHER_PERSON}
        self.assertEqual(len(reasons), 1, reasons)
        return reasons.pop()

    def test_small_enrollment_is_never_suspended(self):
        self.ana.prototypes, self.ana.night_prototypes = photos_of(self.people['Ana'], 4), []
        self.ana.prototypes += photos_of(self.people['Bia'], 1)
        self.assertIn('poucas amostras confiáveis', self.refusal())

    def test_other_person_with_few_samples_proves_nothing(self):
        self.bia.prototypes = self.bia.prototypes[:4]
        self.ana.prototypes += photos_of(self.people['Bia'], 1)
        self.assertIn('nenhuma outra pessoa', self.refusal())

    def test_mass_suspension_is_refused(self):
        self.ana.prototypes += photos_of(self.people['Bia'], 10)
        self.assertIn('excesso de suspeitas', self.refusal())

    def test_limit_counts_what_is_already_suspended(self):
        self.ana.night_prototypes = []
        self.ana.prototypes += photos_of(self.people['Bia'], 4)
        self.watch.check_now()
        self.assertEqual(len(self.gallery.quarantine.samples), 4)
        self.ana.prototypes += photos_of(self.people['Bia'], 3)
        self.watch.check_now()
        self.assertEqual(len(self.gallery.quarantine.samples), 4)
        self.assertEqual(len(self.ana.prototypes), 15)

    def test_same_person_with_two_names_is_not_touched(self):
        base = self.people['Ana']
        self.people['Bia'] = unit(base + 0.9 * random_person())
        self.bia.prototypes = photos_of(self.people['Bia'], 12)
        self.ana.prototypes += photos_of(self.people['Bia'], 3)
        self.watch.check_now()
        self.assertEqual(self.gallery.quarantine.samples, [])

    def test_visitor_without_name_does_not_count(self):
        self.bia.name = None
        self.ana.prototypes += photos_of(self.people['Bia'], 2)
        self.watch.check_now()
        self.assertEqual(self.gallery.quarantine.samples, [])

    def test_option_off_only_warns(self):
        self.contaminate()
        self.gallery.protect = False
        self.watch.check_now()
        self.assertEqual((self.watch.count, self.gallery.quarantine.samples), (2, []))

    def test_many_wrong_samples_at_once_never_push_out_the_good_ones(self):
        self.ana.prototypes = photos_of(self.people['Ana'], MAX_PROTOTYPES)
        before = list(self.ana.prototypes)
        self.gallery.enroll(photos_of(self.people['Bia'], 40), 'Ana')
        self.gallery.add_samples(self.ana, photos_of(self.people['Bia'], 40))
        self.assertTrue(all(a is b for a, b in zip(before, self.ana.prototypes, strict=True)))
        self.assertEqual({s.origin for s in self.gallery.quarantine.samples}, {FROM_ENTRY})
        self.assertGreater(len(self.gallery.quarantine.samples), 20)
        self.assertIn('parecem Bia, não Ana', self.watch.tick())

    def enroll_as_ana(self, visitor: Identity | None = None) -> str:
        """O usuário digita "Ana" para quem é a Bia. Devolve a mensagem que ele vê."""
        enrollment = Enrollment(self.gallery)
        enrollment.candidate = Candidate(1, 1.0, Presence(20), samples=photos_of(self.people['Bia'], 12),
                                         qualities=[0.9] * 12, identity=visitor, photo=b'da bia', photo_score=900.0)
        before, night = list(self.ana.prototypes), list(self.ana.night_prototypes)
        self.assertTrue(self.gallery.save_photo(self.ana, b'da ana', 50.0, minimum=0))
        self.assertTrue(enrollment.enroll('Ana', [], 2.0))
        self.assertTrue(all(a is b for a, b in zip(before + night, self.ana.all_prototypes, strict=True)))
        self.assertEqual(self.gallery.photo(self.ana), b'da ana')
        return enrollment.status

    def test_enrollment_fully_blocked_changes_neither_photo_nor_name(self):
        message = self.enroll_as_ana()
        self.assertIn('amostras parecem Bia, não Ana', message)
        self.assertIn('restaure', message)
        self.assertGreater(len(self.gallery.quarantine.samples), 5)

    def test_visitor_fully_blocked_is_kept_in_the_suspended_file(self):
        visitor = self.gallery.enroll(photos_of(self.people['Bia'], 8))
        self.assertIn('parecem Bia, não Ana', self.enroll_as_ana(visitor))
        self.assertIsNone(self.gallery.get(visitor.id))
        self.assertGreaterEqual(len(SuspendedStore(self.dir / 'suspended.json').samples), 8)

    def test_restored_seat_is_reserved(self):
        self.ana.prototypes = photos_of(self.people['Ana'], MAX_PROTOTYPES - 2)
        self.contaminate(2)
        self.watch.check_now()
        self.gallery.add_samples(self.ana, photos_of(self.people['Ana'], 10))
        self.assertEqual(len(self.ana.prototypes), MAX_PROTOTYPES - 2)
        self.gallery.restore_suspended(self.gallery.quarantine.samples)
        self.assertEqual(len(self.ana.prototypes), MAX_PROTOTYPES)

    def test_wrong_sample_is_not_learned(self):
        wrong = photos_of(self.people['Bia'], 1)[0]
        self.assertFalse(self.gallery.learn(self.ana, wrong, 0.7, 0.6))
        self.assertTrue(self.gallery.learn(self.ana, photos_of(self.people['Ana'], 1)[0], 0.7, 0.6))

    def test_full_disk_loses_nothing(self):
        self.contaminate()
        samples = list(self.ana.prototypes)
        with mock.patch('facerec.gallery.suspended.os.replace', side_effect=OSError('disco cheio')):
            self.watch.check_now()
        self.assertTrue(all(a is b for a, b in zip(samples, self.ana.prototypes, strict=True)))
        self.assertEqual(self.watch.count, 2)
        self.watch.check_now()
        self.assertEqual(len(self.gallery.quarantine.samples), 2)
        with mock.patch.object(self.gallery.store, 'save', side_effect=OSError('disco cheio')):
            self.assertEqual(self.gallery.restore_suspended(self.gallery.quarantine.samples), [])
        with mock.patch.object(self.gallery.quarantine, 'save', return_value=False):
            self.assertEqual(self.gallery.restore_suspended(self.gallery.quarantine.samples), [])
        self.assertEqual((len(self.gallery.quarantine.samples), len(self.ana.prototypes)), (2, len(samples) - 2))

    def test_crash_between_the_two_files_finishes_on_the_next_start(self):
        self.contaminate()
        with mock.patch.object(self.gallery.store, 'save', side_effect=OSError('caiu')):
            self.watch.check_now()
        again = self.open()  # a galeria no disco ainda tinha as duas
        self.assertEqual((len(again.identities[0].prototypes), len(again.quarantine.samples)), (12, 2))

    def test_damaged_file_uses_the_copy_and_deletes_nothing(self):
        self.contaminate()
        self.watch.check_now()
        self.gallery.quarantine.save()
        (self.dir / 'suspended.json').write_text('{', encoding='utf-8')
        self.assertEqual(len(self.open().quarantine.samples), 2)
        self.assertTrue((self.dir / 'suspended.json.ilegivel').exists())

    def test_deleted_id_takes_its_suspended_samples(self):
        self.contaminate()
        self.watch.check_now()
        self.gallery.delete([self.ana.id])
        for name in ('suspended.json', 'suspended.json.bak'):
            self.assertNotIn(self.ana.id, (self.dir / name).read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()


class DifferentPeopleTest(SuspectsTest):
    """Parentes parecidos: a trava da mesma pessoa só sai quando o usuário confirma o par."""

    def setUp(self):
        super().setUp()
        self.gallery.protect = True
        self.people['Ana'] = random_person()
        self.people['Bia'] = with_similarity(self.people['Ana'], 0.36)  # irmãs: ~0,23 entre os cadastros
        self.ana, self.bia, self.cleo = self.add('Ana', 12), self.add('Bia', 12), self.add('Cleo', 12)
        for identity in (self.ana, self.bia):
            identity.prototypes = self.shots(self.gallery.display_name(identity), 12)
        self.wrong = self.shots('Bia', 2)
        self.ana.prototypes += self.wrong
        self.gallery.mark_dirty()
        self.ids = (self.ana.id, self.bia.id)
        self.watch = SuspectWatch(self.gallery)

    def shots(self, name: str, n: int) -> list[np.ndarray]:
        """Mais parecidas entre si que as de `photos_of`: o sorteio não pode decidir o resultado do teste."""
        return photos_of(self.people[name], n, 0.8)

    def held(self) -> int:
        return len(self.gallery.quarantine.samples)

    def test_only_warns_until_confirmed(self):
        self.watch.check_now()
        self.assertEqual((self.watch.count, self.held()), (2, 0))
        self.assertTrue(all('Pessoas diferentes' in a['nao_suspensa'] for a in self.watch.alerts.values()))
        self.assertEqual([(p['pessoas'], p['confirmado']) for p in self.watch.pairs_report()['pares']], [(['Ana', 'Bia'], False)])
        self.assertIn('são pessoas diferentes', self.watch.set_different(self.ids, True))
        self.watch.tick()  # confere de novo sem esperar o minuto
        self.assertIsNotNone(self.watch._work)
        self.watch.check_now()
        self.assertEqual({s.code for s in self.gallery.quarantine.samples}, {fingerprint(e) for e in self.wrong})
        self.assertTrue(all('você confirmou que Bia é outra pessoa' in s.evidence for s in self.gallery.quarantine.samples))
        self.assertEqual((len(self.ana.prototypes), len(self.bia.prototypes), self.watch.count), (12, 12, 0))

    def test_confirmation_is_only_for_that_pair(self):
        self.watch.set_different((self.ana.id, self.cleo.id), True)
        self.watch.check_now()
        self.assertEqual(self.held(), 0)
        self.assertEqual(self.gallery.different_from('Ana'), {'Cleo'})
        self.assertEqual(self.gallery.different_from('Bia'), frozenset())

    def test_clean_relatives_lose_nothing(self):
        self.ana.prototypes = self.ana.prototypes[:12]
        self.watch.set_different(self.ids, True)
        self.watch.check_now()
        self.assertEqual((self.held(), self.watch.count), (0, 0))

    def test_other_limits_still_hold(self):
        self.ana.prototypes = self.ana.prototypes[:5] + self.shots('Bia', 3)  # 3 de 8: mais de um terço
        self.watch.set_different(self.ids, True)
        self.watch.check_now()
        self.assertEqual((self.held(), self.watch.count), (0, 3))
        self.assertTrue(all('excesso de suspeitas' in a['nao_suspensa'] for a in self.watch.alerts.values()))

    def test_batch_of_the_relative_is_blocked_after_confirming(self):
        batch = self.shots('Bia', 6)
        self.ana.prototypes = self.ana.prototypes[:12]
        self.assertFalse(self.gallery.belongs_to_other(self.ana, batch[0]))
        self.watch.set_different(self.ids, True)
        self.assertTrue(self.gallery.belongs_to_other(self.ana, batch[0]))
        self.gallery.enroll(batch, 'Ana')
        self.assertEqual(len(self.ana.prototypes), 12)
        self.assertGreaterEqual(self.held(), 6)  # as 6 e a média delas

    def test_survives_restart_and_can_be_undone(self):
        self.watch.set_different(self.ids, True)
        again = self.open()
        self.assertEqual(again.different_from('Bia'), {'Ana'})
        watch = SuspectWatch(again)
        again.protect = True
        watch.check_now()
        self.assertEqual(len(again.quarantine.samples), 2)
        self.assertIn('continua suspenso', watch.set_different(self.ids, False))
        self.assertEqual((again.quarantine.different, len(again.quarantine.samples)), ([], 2))
        self.assertEqual(self.open().different_from('Ana'), frozenset())

    def test_follows_the_ids_when_renamed_and_leaves_with_them(self):
        self.watch.set_different(self.ids, True)
        self.bia.name = 'Bianca'
        self.assertEqual(self.gallery.different_from('Ana'), {'Bianca'})
        self.gallery.delete([self.bia.id])
        self.assertEqual(self.gallery.quarantine.different, [])
        self.assertNotIn(self.bia.id, ''.join(p.read_text(encoding='utf-8') for p in self.dir.glob('suspended.json*')))

    def test_full_disk_changes_nothing(self):
        with mock.patch.object(SuspendedStore, 'save', return_value=False):
            self.assertIn('Nenhuma alteração foi feita', self.watch.set_different(self.ids, True))
        self.assertEqual(self.gallery.quarantine.different, [])

    def test_file_of_the_previous_version(self):
        path = self.dir / 'suspended.json'
        path.write_text('{"version": 1, "suspended": [], "released": {"FACE-00000000": ["a"]}}', encoding='utf-8')
        store = SuspendedStore(path)
        self.assertEqual((store.released, store.different), ({'FACE-00000000': ['a']}, []))
