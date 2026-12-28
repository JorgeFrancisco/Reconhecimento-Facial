"""De onde veio cada amostra: anda junto com ela, e a galeria antiga é convertida sem perder nada."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from adapters.homeassistant import storage
from facerec.config import Settings
from facerec.gallery import MAX_PROTOTYPES, Gallery, GalleryStore, PhotoStore
from facerec.gallery.sample import (
    ENROLLED, GUIDED, LEARNED, OLD_FORMAT, SAMPLE_FORMAT, UNKNOWN_ROOM, VISITOR, SampleInfo, format_of, info_of, merge_info, pack, rooms_text, unpack, with_info,
)
from facerec.gallery.store import OLD_COPY_KEEP
from facerec.gallery.suspects import Strong
from facerec.hub import Hub

from tests.helpers import FakeDetector, FakeFace, FakeQuality, FakeRecognizer, random_person, sample_of, with_similarity

INFO = SampleInfo('Sala', 1000.0, GUIDED, 1, 140, -3.5, 7.0, 120.5, 0.61)


def seen(emb, **changes):
    return with_info(emb, SampleInfo(**{**INFO.to_dict(), 'how': None, **changes}))


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.path = self.dir / 'gallery.json'

    def open(self) -> Gallery:
        return Gallery(GalleryStore(self.path), PhotoStore(self.dir / 'photos'))

    def write_old(self, people: int = 3, normal: int = 6, night: int = 2) -> list[dict]:
        """Uma galeria como a 1.3.32 gravava: cada amostra é só a lista de números."""
        items = []
        for n in range(people):
            person = random_person()
            items.append({'id': f'FACE-AAAA000{n}', 'name': f'Pessoa {n}', 'recognitions': 3, 'created_at': 1.0,
                          'prototypes': [sample_of(person).round(5).tolist() for _ in range(normal)],
                          'night_prototypes': [sample_of(person).round(5).tolist() for _ in range(night)]})
        self.path.write_text(json.dumps({'version': 3, 'items': items}), encoding='utf-8')
        return items

    def numbers(self, path: Path) -> list:
        return [[s['v'] if isinstance(s, dict) else s for s in d['prototypes'] + d['night_prototypes']]
                for d in json.loads(path.read_text(encoding='utf-8'))['items']]


class ConversionTest(Base):
    def test_old_gallery_keeps_every_number_and_the_old_file(self):
        items = self.write_old()
        original = self.path.read_bytes()
        gallery = self.open()
        self.assertEqual(json.loads(self.path.read_text())['version'], 4)
        self.assertEqual(self.numbers(self.path), [d['prototypes'] + d['night_prototypes'] for d in items])
        self.assertEqual(gallery.store.old_copy.read_bytes(), original)
        self.assertTrue(all(info_of(e) is None for i in gallery.identities for e in i.all_prototypes))
        self.assertEqual(rooms_text(gallery.identities[0].all_prototypes), {UNKNOWN_ROOM: 8})
        written = self.path.read_bytes()
        self.open()  # abrir de novo não converte nem grava outra vez
        self.assertEqual((self.path.read_bytes(), gallery.store.old_copy.read_bytes()), (written, original))

    def test_power_cut_at_any_point_loses_nothing(self):
        class PowerCut(BaseException):
            pass

        items = self.write_old()
        original, expected = self.path.read_bytes(), [d['prototypes'] + d['night_prototypes'] for d in items]
        points = 0
        for name in ('fsync', 'replace'):
            for cut_at in range(1, 9):
                for p in self.dir.iterdir():
                    p.unlink()
                self.path.write_bytes(original)
                real, calls = getattr(os, name), 0

                def cut(*args, real=real, cut_at=cut_at, **kwargs):
                    nonlocal calls
                    calls += 1
                    if calls == cut_at:
                        raise PowerCut
                    return real(*args, **kwargs)

                with mock.patch.object(os, name, cut):
                    try:
                        self.open()
                    except PowerCut:
                        points += 1
                    else:
                        break
                gallery = self.open()  # o App abre de novo
                self.assertEqual(self.numbers(self.path), expected, (name, cut_at))
                self.assertEqual(gallery.store.old_copy.read_bytes(), original, (name, cut_at))
        self.assertGreaterEqual(points, 5)

    def test_full_disk_leaves_the_old_file_alone_and_tries_again(self):
        self.write_old()
        original = self.path.read_bytes()
        with mock.patch('facerec.gallery.store.shutil.copyfileobj', side_effect=OSError(28, 'cheio')):
            gallery = self.open()
        self.assertTrue(gallery.unsaved)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ['gallery.json'])
        gallery.save(force=True)
        self.assertEqual(gallery.store.old_copy.read_bytes(), original)
        self.assertEqual(json.loads(self.path.read_text())['version'], 4)

    def test_broken_main_file_and_old_backup(self):
        items = self.write_old()
        os.replace(self.path, self.dir / 'gallery.json.bak')
        self.path.write_text('{"version": 3', encoding='utf-8')
        gallery = self.open()
        self.assertEqual(self.numbers(self.path), [d['prototypes'] + d['night_prototypes'] for d in items])
        self.assertTrue(gallery.store.old_copy.exists())

    def test_deleted_person_leaves_the_old_copy_too(self):
        self.write_old()
        gallery = self.open()
        since = gallery.store.old_copy.stat().st_mtime
        gallery.delete(['FACE-AAAA0001'])
        old = json.loads(gallery.store.old_copy.read_text())
        self.assertEqual([d['id'] for d in old['items']], ['FACE-AAAA0000', 'FACE-AAAA0002'])
        self.assertEqual(old['version'], 3)
        self.assertAlmostEqual(gallery.store.old_copy.stat().st_mtime, since, places=2)
        gallery.store.old_copy.write_text('estragada')
        gallery.delete(['FACE-AAAA0000'])
        self.assertFalse(gallery.store.old_copy.exists())
        gallery.delete(['FACE-AAAA0002'])  # sem a cópia, nada a fazer

    def test_old_copy_is_removed_after_its_time(self):
        self.write_old()
        store = self.open().store
        store.remove_old_copy()
        self.assertTrue(store.old_copy.exists())
        past = store.old_copy.stat().st_mtime - OLD_COPY_KEEP - 60
        os.utime(store.old_copy, (past, past))
        store.remove_old_copy()
        self.assertFalse(store.old_copy.exists())

    def test_invalid_origin_goes_alone(self):
        person = random_person()
        good = pack(with_info(sample_of(person), INFO))
        items = [{'id': 'FACE-AAAA0001', 'name': 'Ana', 'prototypes': [
            good, {**good, 'room': 7, 'size': 'grande', 'yaw': float('nan')}, {'v': 'x', 'room': 'Sala'}, {'room': 'Sala'}]}]
        self.path.write_text(json.dumps({'version': 4, 'items': items}), encoding='utf-8')
        ana = self.open().identities[0]
        self.assertEqual([info_of(e) for e in ana.prototypes],
                         [INFO, SampleInfo(None, 1000.0, GUIDED, 1, None, None, 7.0, 120.5, 0.61)])
        self.assertTrue(any('invalida' in p.name for p in self.dir.iterdir()))


class OriginTest(Base):
    def setUp(self):
        super().setUp()
        self.gallery = self.open()
        self.person = random_person()

    def far(self, n: int) -> list:
        """Amostras da pessoa, todas diferentes o bastante para entrar."""
        return [with_similarity(self.person, 0.7) for _ in range(n)]

    def test_same_numbers_and_the_origin_survive_the_file(self):
        emb = sample_of(self.person)
        sample = with_info(emb, INFO)
        self.assertTrue(np.shares_memory(sample, emb))
        self.assertEqual(float(sample @ emb), float(emb @ emb))
        back = unpack(json.loads(json.dumps(pack(sample))))
        self.assertEqual(info_of(back), INFO)
        np.testing.assert_array_equal(back, emb.round(5))
        self.assertIsNone(info_of(sample * 2))  # conta nova: não herda a origem

    def test_each_way_in_is_recorded(self):
        ana = self.gallery.enroll([seen(e) for e in self.far(3)], 'Ana')
        self.assertEqual({info_of(e).how for e in ana.prototypes}, {ENROLLED})
        self.assertEqual(info_of(ana.prototypes[0]).frames, 3)  # a média dos quadros
        self.gallery.add_samples(ana, [seen(e, room='Escritório') for e in self.far(3)], night=True)
        self.assertEqual({(info_of(e).how, info_of(e).room) for e in ana.night_prototypes}, {(GUIDED, 'Escritório')})
        self.assertTrue(self.gallery.learn(ana, seen(self.far(1)[0]), 0.7, 0.6))
        self.assertEqual(info_of(ana.prototypes[-1]).how, LEARNED)
        guest = self.gallery.enroll([seen(e, room='Cozinha') for e in self.far(2)])
        self.assertEqual({info_of(e).how for e in guest.prototypes}, {VISITOR})
        self.gallery.name_visitor(guest, 'Ana', [])  # o visitante era a Ana: a origem vai junto
        self.assertIn('Cozinha', rooms_text(ana.all_prototypes))
        before = [info_of(e) for e in ana.all_prototypes]
        self.assertEqual([info_of(e) for e in self.open().identities[0].all_prototypes], before)

    def test_full_drawer_keeps_the_origin_with_its_sample(self):
        ana = self.gallery.enroll([seen(self.person)], 'Ana')
        codes = {}
        for n in range(MAX_PROTOTYPES + 15):
            emb = self.far(1)[0]
            codes[emb.tobytes()] = float(n)
            self.gallery.learn(ana, seen(emb, at=float(n)), 0.7, 0.6)
        self.assertEqual(len(ana.prototypes), MAX_PROTOTYPES)
        for e in ana.prototypes[1:]:
            self.assertEqual(info_of(e).at, codes[e.tobytes()])

    def test_suspend_and_restore_bring_the_origin_back(self):
        ana = self.gallery.enroll([seen(e) for e in self.far(6)], 'Ana')
        self.gallery = self.open()
        ana, original = self.gallery.identities[0], self.path.read_bytes()
        self.gallery.suspend([(ana.id, False, ana.prototypes[2], Strong('', 'Bia', ('teste',)))])
        self.assertNotEqual(self.path.read_bytes(), original)
        self.gallery = self.open()  # e o App reiniciou no meio
        held = self.gallery.quarantine.samples
        self.assertEqual(info_of(held[0].vector).room, 'Sala')
        self.assertEqual(len(self.gallery.restore_suspended(held)), 1)
        self.assertEqual(self.path.read_bytes(), original)

    def test_format_goes_with_the_sample_but_not_to_the_suspended_file(self):
        ana = self.gallery.enroll([seen(e) for e in self.far(6)], 'Ana')
        self.assertEqual({info_of(p).format for p in ana.prototypes}, {SAMPLE_FORMAT})
        self.assertEqual({format_of(p) for p in self.open().identities[0].prototypes}, {SAMPLE_FORMAT})
        self.assertEqual(format_of(seen(self.person)), SAMPLE_FORMAT)  # gravada antes da 1.3.50, com as medidas
        self.assertEqual(format_of(seen(self.person, yaw=None)), OLD_FORMAT)
        self.assertEqual(format_of(self.person), OLD_FORMAT)
        self.gallery.suspend([(ana.id, False, ana.prototypes[2], Strong('', 'Bia', ('teste',)))])
        raw = json.loads(self.gallery.quarantine.path.read_text(encoding='utf-8'))
        self.assertNotIn('format', raw['suspended'][0]['info'])  # a 1.3.49 não abriria o arquivo

    def test_suspended_file_of_the_previous_version(self):
        ana = self.gallery.enroll(self.far(6), 'Ana')
        self.gallery.suspend([(ana.id, False, with_info_removed(ana, 2), Strong('', 'Bia', ('teste',)))])
        raw = json.loads(self.gallery.quarantine.path.read_text())
        self.assertNotIn('info', raw['suspended'][0])  # sem origem, o arquivo é o mesmo da 1.3.32
        self.assertIsNone(info_of(self.open().quarantine.samples[0].vector))

    def test_samples_from_a_backup_in_both_formats(self):
        ana = self.gallery.enroll([seen(self.person)], 'Ana')
        restore = self.dir / 'juntar_amostras.json'
        old, new = self.far(2)
        restore.write_text(json.dumps({'items': [
            {'id': ana.id, 'prototypes': [old.tolist()], 'night_prototypes': [pack(with_info(new, INFO))]}]}))
        with mock.patch.object(storage, 'RESTORE', restore):
            storage.restore_samples_from_share(self.gallery)
        self.assertIsNone(info_of(ana.prototypes[0]))
        self.assertEqual(info_of(ana.night_prototypes[0]), INFO)

    def test_average_of_several_frames(self):
        a, b, c = (seen(self.person, room=r, at=t, size=s) for r, t, s in (('Sala', 1.0, 100), ('Sala', 3.0, 120), ('X', 2.0, 200)))
        info = merge_info([a, b, c, self.person])
        self.assertEqual((info.room, info.at, info.size, info.frames), ('Sala', 3.0, 120, 4))
        self.assertIsNone(merge_info([self.person]))


def with_info_removed(identity, index):
    identity.prototypes[index] = with_info(identity.prototypes[index], None)
    return identity.prototypes[index]


class CameraTest(Base):
    """Do quadro da câmera até a galeria."""

    def setUp(self):
        super().setUp()
        self.gallery = self.open()
        self.person, self.quality = random_person(), FakeQuality()
        self.quality.pose = (-8.0, 12.0)
        self.detector, self.recognizer = FakeDetector(), FakeRecognizer()
        self.hub = Hub(Settings(), self.gallery, self.detector, self.recognizer, self.quality)
        self.now = 1000.0

    def play(self, seconds: float, emb=None):
        frame = np.full((480, 640, 3), 140, np.uint8)
        for _ in range(round(seconds * 4)):
            self.now += 0.25
            self.detector.faces = [FakeFace(100, 100, 120)]
            x = float(self.detector.faces[0].landmarks[0][0])
            self.recognizer.embeddings = {x: emb if emb is not None else sample_of(self.person)}
            self.hub.engines[0].process(frame.copy(), self.now)

    def check(self, info: SampleInfo, how: str) -> None:
        self.assertEqual((info.room, info.how, info.size, info.yaw, info.pitch, info.bright, info.quality),
                         ('Sala', how, 120, 12.0, -8.0, 140.0, 0.5))
        self.assertAlmostEqual(info.at, self.now, delta=30)

    def test_new_person(self):
        self.play(6)
        self.assertTrue(self.hub.enrollment.enroll('Ana', self.hub.engines, self.now))
        for e in self.gallery.identities[0].all_prototypes:
            self.check(info_of(e), ENROLLED)

    def test_guided(self):
        ana = self.gallery.enroll([with_similarity(self.person, 0.7)], 'Ana')
        self.hub.guided.start(ana, self.now)
        self.play(3)
        self.hub.guided.stop()
        self.check(info_of(ana.all_prototypes[-1]), GUIDED)

    def test_learned(self):
        ana = self.gallery.enroll([with_similarity(self.person, 0.75)], 'Ana')
        self.play(14)  # já reconhecida, é conferida a cada 2 s
        self.assertEqual(len(ana.all_prototypes), 2)
        self.check(info_of(ana.all_prototypes[-1]), LEARNED)
        self.assertGreaterEqual(info_of(ana.all_prototypes[-1]).frames, 4)

    def test_failure_to_measure_does_not_stop_the_learning(self):
        ana = self.gallery.enroll([with_similarity(self.person, 0.75)], 'Ana')
        with mock.patch.object(self.quality, 'angles', side_effect=RuntimeError('sem modelo')):
            self.play(14)  # já reconhecida, é conferida a cada 2 s
        info = info_of(ana.all_prototypes[-1])
        self.assertEqual((info.how, info.room, info.yaw), (LEARNED, 'Sala', None))


if __name__ == '__main__':
    unittest.main()
