"""Galeria estragada, de outro modelo ou sem disco: nada some, nada se mistura e ninguém é cadastrado duas vezes."""

import io
import json
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import numpy as np

from adapters.homeassistant import __main__ as app_module
from adapters.homeassistant import storage
from facerec.config import Settings
from facerec.gallery import EmbeddingModel, Gallery, GalleryStore, OtherModelError, PhotoStore
from facerec.gallery import store as store_module
from facerec.gallery.clean import clean_sample
from facerec.hub import Hub
from facerec.models import recognizer_model
from tests.helpers import FakeDetector, FakeFace, FakeQuality, FakeRecognizer, random_person, sample_of

MODEL = EmbeddingModel('modelo:a', 512)
FULL = OSError(28, 'No space left on device')
FRAME = np.full((480, 640, 3), (90, 140, 200), np.uint8)


class IntegrityTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.path = self.dir / 'gallery.json'
        self.ana, self.bia = random_person(), random_person()
        self.out = io.StringIO()
        output = redirect_stdout(self.out)
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)

    def open(self, model=MODEL):
        return Gallery(GalleryStore(self.path, model=model), PhotoStore(self.dir / 'photos'))

    def filled(self):
        gallery = self.open()
        for person, name in ((self.ana, 'Ana'), (self.bia, 'Bia')):
            gallery.enroll([sample_of(person) for _ in range(8)], name)
            gallery.add_samples(gallery.by_name(name), [sample_of(person, 0.06)], night=True)
        return gallery

    def content(self):
        return json.loads(self.path.read_text(encoding='utf-8'))

    def damage(self, change):
        content = self.content()
        change(content['items'])
        self.path.write_text(json.dumps(content), encoding='utf-8')
        return self.path.read_bytes()

    def aside(self, reason='invalida'):
        return [p for p in self.dir.iterdir() if reason in p.name]


class SampleTest(unittest.TestCase):
    def test_only_usable_samples_pass(self):
        good = [0.6, 0.8]
        self.assertIs(clean_sample(good, 2), good)
        for bad in ([float('nan'), 1.0], [float('inf'), 0.0], [], [1.0], [1.0, 0.0, 0.0], [0.0, 0.0], ['1', 0.0], [None, 1.0],
                    [True, False], [[1.0], [0.0]], None, 'ab', {'a': 1}, [1e6, 0.0], [10 ** 400, 0]):
            with self.subTest(bad=str(bad)[:40]):
                self.assertIsNone(clean_sample(bad, 2))
        self.assertAlmostEqual(float(np.linalg.norm(clean_sample([0.6, 0.9], 2))), 1.0)  # fora da norma: ajustada


class DamagedGalleryTest(IntegrityTest):
    def test_one_bad_sample_leaves_the_rest(self):
        def nan(items):
            items[0]['prototypes'].append([float('nan')] * 512)
            items[0]['night_prototypes'].append([0.1] * 128)

        good = self.filled()
        counts = [len(i.all_prototypes) for i in good.identities]
        damaged = self.damage(nan)
        gallery = self.open()
        self.assertEqual([len(i.all_prototypes) for i in gallery.identities], counts)
        for person, name in ((self.ana, 'Ana'), (self.bia, 'Bia')):
            match = gallery.evaluate(sample_of(person))
            self.assertEqual(match.name, name)
            self.assertTrue(np.isfinite(match.sim))
        self.assertEqual(self.aside()[0].read_bytes(), damaged)  # o original fica guardado
        self.assertIn('amostra inválida', self.out.getvalue())
        self.open()
        self.assertEqual(len(self.aside()), 1)  # já gravada sem as partes ruins: não repete

    def test_person_without_any_sample_comes_back_from_the_backup(self):
        self.filled().mark_dirty()  # a cópia .bak tem as duas pessoas
        self.damage(lambda items: items[1].update(prototypes=[[0.0] * 512], night_prototypes=None))
        gallery = self.open()
        self.assertEqual(gallery.evaluate(sample_of(self.bia)).name, 'Bia')
        self.assertIn('recuperado da cópia de segurança', self.out.getvalue())

    def test_person_without_any_sample_nor_backup_does_not_take_the_others(self):
        self.filled()
        (self.dir / 'gallery.json.bak').unlink()
        self.damage(lambda items: items[1].update(prototypes='x', night_prototypes=[]))
        self.assertEqual([i.name for i in self.open().identities], ['Ana'])
        self.assertEqual(len(self.aside()), 1)

    def test_bad_fields_do_not_stop_the_app(self):
        self.filled()
        bad = {'name': 5, 'recognitions': 'x', 'created_at': None, 'photo_score': float('nan'), 'last_seen': 'ontem',
               'last_room': [], 'photo_score_version': [], 'face_light': {'sala': ['x']}}
        self.damage(lambda items: items[0].update(bad))
        gallery = self.open()
        self.assertEqual(len(gallery.identities), 2)
        self.assertEqual((gallery.identities[0].name, gallery.identities[0].photo_score), (None, 0.0))
        json.loads(self.path.read_text(encoding='utf-8'), parse_constant=self.fail)  # nenhum NaN gravado

    def test_id_that_is_not_a_file_name_or_is_repeated(self):
        self.filled()

        def change(items):
            items.append({**items[0], 'id': '../../fora'})
            items.append(dict(items[0]))
            items.append('x')

        self.damage(change)
        self.assertEqual(len(self.open().identities), 2)
        self.assertIn('ID repetido', self.out.getvalue())

    def test_everything_bad_uses_the_backup(self):
        self.filled().mark_dirty()
        self.damage(lambda items: [d.update(prototypes=[[1.0]], night_prototypes=[]) for d in items])
        self.assertEqual(len(self.open().identities), 2)
        self.assertEqual(len(self.aside('corrompida')), 1)

    def test_original_is_kept_even_without_space_for_a_copy(self):
        self.filled()
        damaged = self.damage(lambda items: items[0]['prototypes'].append([0.0] * 512))
        with mock.patch.object(store_module.shutil, 'copy2', side_effect=FULL):
            self.assertEqual(len(self.open().identities), 2)
        self.assertEqual(self.aside()[0].read_bytes(), damaged)


class ModelTest(IntegrityTest):
    def test_gallery_from_before_gets_the_model_and_keeps_everything(self):
        self.open(model=None).enroll([sample_of(self.ana)], 'Ana')
        before = self.content()
        self.assertNotIn('model', before)
        self.open()
        after = self.content()
        self.assertEqual(after.pop('model'), 'modelo:a')
        self.assertEqual(after, before)
        self.assertEqual(self.aside(), [])

    def test_other_model_is_never_compared_nor_changed(self):
        self.filled()
        files = {p.name: p.read_bytes() for p in self.dir.iterdir() if p.is_file()}
        with self.assertRaises(OtherModelError):
            self.open(EmbeddingModel('modelo:b', 512))
        self.assertEqual({p.name: p.read_bytes() for p in self.dir.iterdir() if p.is_file()}, files)

    def test_app_stops_with_the_reason(self):
        self.filled()
        for name in ('GALLERY', 'LEGACY_GALLERY', 'PHOTOS', 'LEGACY_PHOTOS'):
            patched = mock.patch.object(storage, name, self.dir / getattr(storage, name).name)
            patched.start()
            self.addCleanup(patched.stop)
        with mock.patch.object(app_module, 'log') as logged, self.assertRaises(SystemExit):
            app_module.open_gallery(Settings())
        self.assertIn('outro modelo de reconhecimento', logged.call_args.args[0])

    def test_model_follows_the_weights(self):
        from uniface.constants import MODEL_REGISTRY, ArcFaceWeights

        current = recognizer_model()
        self.assertEqual((current.size, current.name.split(':')[0]), (512, 'arcface_mnet'))
        other = types.SimpleNamespace(sha256='f' * 64)
        with mock.patch.dict(MODEL_REGISTRY, {ArcFaceWeights.MNET: other}):
            self.assertNotEqual(recognizer_model(), current)

    def test_restore_file_of_another_model_is_ignored(self):
        gallery = self.filled()
        ana = gallery.by_name('Ana')
        before = len(ana.all_prototypes)
        restore = self.dir / 'juntar_amostras.json'
        item = {'id': ana.id, 'prototypes': [sample_of(self.ana, 0.06).tolist(), [float('nan')] * 512]}
        with mock.patch.object(storage, 'RESTORE', restore):
            restore.write_text(json.dumps({'model': 'modelo:b', 'items': [item]}), encoding='utf-8')
            storage.restore_samples_from_share(gallery)
            self.assertEqual(len(ana.all_prototypes), before)
            restore.write_text(json.dumps({'model': 'modelo:a', 'items': [item]}), encoding='utf-8')
            storage.restore_samples_from_share(gallery)
        self.assertTrue(all(np.isfinite(p).all() for p in ana.all_prototypes))
        self.assertGreater(len(ana.all_prototypes), before)


class FullDiskTest(IntegrityTest):
    def setUp(self):
        super().setUp()
        self.gallery = self.filled()
        self.detector, self.recognizer = FakeDetector(), FakeRecognizer()
        self.hub = Hub(Settings(recheck_interval=0.0, steady_interval=0.0), self.gallery, self.detector,
                       self.recognizer, FakeQuality())
        self.now = 1000.0

    def see(self, person, x, frames):
        for _ in range(frames):
            self.now += 0.25
            self.detector.faces = [FakeFace(x, 100)]
            self.recognizer.embeddings = {x + 120 * 0.3: sample_of(person, 0.01)}
            self.hub.engines[0].process(FRAME, self.now)
            self.hub.tick(self.now)

    def test_visitor_is_stored_once(self):
        stranger = random_person()
        self.see(stranger, 100, 40)
        self.hub.enrollment.candidate.photo, self.hub.enrollment.candidate.photo_score = b'jpeg', 300.0
        self.now += 60
        with mock.patch.object(self.gallery.store, 'save', side_effect=FULL), \
                mock.patch.object(self.gallery.photos, 'write', side_effect=FULL):
            self.see(self.ana, 300, 20)
            self.assertEqual(len(self.gallery.identities), 3)
            self.assertTrue(self.gallery.unsaved)
        self.gallery._saved_at = 0.0  # passou o intervalo e há espaço de novo
        self.gallery.save()
        self.assertFalse(self.gallery.unsaved)
        self.assertEqual(len(self.open().identities), 3)

    def test_enrollment_says_it_is_not_saved_yet(self):
        self.see(random_person(), 100, 20)
        with mock.patch.object(self.gallery.store, 'save', side_effect=PermissionError(13, 'negado')):
            self.assertTrue(self.hub.enroll('Duda'))
        self.assertIn('ainda não gravado', self.hub.enrollment.status)
        self.assertIsNone(self.hub.enrollment.candidate)
        self.assertEqual([i.name for i in self.gallery.identities].count('Duda'), 1)

    def test_failure_between_the_two_renames_loses_nothing(self):
        real, calls = store_module.os.replace, []

        def second_fails(source, target):
            calls.append(target)
            if len(calls) == 2:
                raise FULL
            real(source, target)

        with mock.patch.object(store_module.os, 'replace', second_fails):
            self.gallery.rename(self.gallery.by_name('Ana'), 'Nova')
        self.assertFalse(self.path.exists())
        self.assertEqual(len(self.open().identities), 2)  # queda agora: vale a cópia
        self.gallery.save(force=True)
        self.assertIn('Nova', [i.name for i in self.open().identities])

    def test_app_opens_with_a_full_disk(self):
        with mock.patch.object(GalleryStore, 'save', side_effect=FULL):
            self.gallery.mark_dirty()
            gallery = self.open(model=EmbeddingModel('modelo:a', 512))
        self.assertEqual(len(gallery.identities), 2)

    def test_photo_that_cannot_be_written_keeps_the_old_score(self):
        ana, bia = self.gallery.identities
        with mock.patch.object(self.gallery.photos, 'write', side_effect=FULL):
            self.assertFalse(self.gallery.save_photo(ana, b'x', 500.0))
            self.gallery.restore_photo(bia, b'x', 400.0)
        self.assertEqual((ana.photo_score, bia.photo_score), (0.0, 0.0))

    def test_old_gallery_waits_for_space_to_be_converted(self):
        legacy = self.dir / 'galeria.json'
        legacy.write_text(json.dumps({'versao': 2, 'itens': [
            {'id': 'FACE-1', 'nome': 'Ana', 'prototipos': [self.ana.tolist(), [0.0] * 512]}]}), encoding='utf-8')
        store = GalleryStore(self.dir / 'nova.json', legacy, model=MODEL)
        with mock.patch.object(store, 'save', side_effect=FULL):
            items, dirty = store.load()
        self.assertEqual((len(items[0]['prototypes']), dirty, legacy.exists()), (1, True, True))


if __name__ == '__main__':
    unittest.main()
