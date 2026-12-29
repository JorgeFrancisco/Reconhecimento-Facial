"""Gravação da galeria: nunca perder cadastros, mesmo com arquivo corrompido ou de outra versão."""

import json
import tempfile
import unittest
from pathlib import Path

from facerec.gallery import MIN_PHOTO_SCORE, PHOTO_IMPROVEMENT, GalleryStore, Identity, NewerGalleryError
from facerec.gallery.store import SCHEMA_VERSION

ITEM = {'id': 'FACE-AAAA0001', 'name': 'Ana', 'prototypes': [{'v': [1.0, 0.0]}], 'recognitions': 3, 'created_at': 1.0,
        'photo_score': 200.0, 'photo_score_version': 6}


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.path = self.dir / 'gallery.json'

    def tearDown(self):
        self.tmp.cleanup()

    def files(self):
        return sorted(p.name for p in self.dir.iterdir())

    def test_save_keeps_previous_version_as_backup(self):
        store = GalleryStore(self.path)
        store.save([ITEM])
        store.save([])
        self.assertEqual(json.loads(self.path.read_text())['items'], [])
        self.assertEqual(json.loads(store.backup.read_text())['items'], [ITEM])

    def test_corrupt_file_is_set_aside_and_backup_is_used(self):
        store = GalleryStore(self.path)
        store.save([ITEM])
        store.save([ITEM])
        self.path.write_text('{"version": 3, "items": [', encoding='utf-8')  # gravação pela metade
        items, dirty = store.load()
        self.assertEqual(items, [ITEM])
        self.assertTrue(dirty)
        self.assertTrue(any('corrompida' in f for f in self.files()), self.files())

    def test_missing_main_file_uses_backup(self):
        # queda entre as duas trocas de arquivo do save()
        store = GalleryStore(self.path)
        store.save([ITEM])
        store.save([ITEM])
        self.path.unlink()
        items, _ = store.load()
        self.assertEqual(items, [ITEM])

    def test_corrupt_without_backup_is_never_deleted(self):
        self.path.write_text('lixo', encoding='utf-8')
        items, dirty = GalleryStore(self.path).load()
        self.assertEqual(items, [])
        self.assertTrue(dirty)
        aside = [f for f in self.files() if 'corrompida' in f]
        self.assertEqual(len(aside), 1)
        self.assertEqual((self.dir / aside[0]).read_text(encoding='utf-8'), 'lixo')

    def test_newer_version_is_not_touched(self):
        content = json.dumps({'version': SCHEMA_VERSION + 1, 'items': [ITEM]})
        self.path.write_text(content, encoding='utf-8')
        with self.assertRaises(NewerGalleryError):
            GalleryStore(self.path).load()
        self.assertEqual(self.path.read_text(encoding='utf-8'), content)
        self.assertEqual(self.files(), ['gallery.json'])

    def test_photo_scored_before_the_gaze_gives_way_to_an_acceptable_one(self):
        old = Identity.from_dict({**ITEM, 'photo_score': 368.0, 'photo_score_version': 5}).photo_score
        self.assertLess(old, MIN_PHOTO_SCORE)
        self.assertGreater(130.0, old * PHOTO_IMPROVEMENT)
        self.assertEqual(Identity.from_dict(ITEM).photo_score, 200.0)

    def test_v2_with_old_name_is_converted(self):
        legacy = self.dir / 'galeria.json'
        legacy.write_text(json.dumps({'versao': 2, 'itens': [
            {'id': 'FACE-AAAA0001', 'nome': 'Ana', 'prototipos': [[1.0, 0.0]], 'count': 3, 'created_at': 1.0,
             'foto_nota': 200.0, 'nota_v': 6},
        ]}), encoding='utf-8')
        items, dirty = GalleryStore(self.path, legacy_path=legacy).load()
        self.assertEqual(items, [ITEM])
        self.assertFalse(dirty)  # já gravou no formato novo
        self.assertEqual(json.loads(self.path.read_text())['items'], [ITEM])
        self.assertIn('galeria.json.migrada', self.files())

    def test_old_list_format_is_set_aside(self):
        self.path.write_text(json.dumps([{'id': 'FACE-1', 'embedding': [1.0]}]), encoding='utf-8')
        items, _ = GalleryStore(self.path).load()
        self.assertEqual(items, [])
        self.assertTrue(any('antiga' in f for f in self.files()))

    def test_initial_gallery_accepts_old_list_format(self):
        initial = self.dir / 'initial_gallery.json'
        initial.write_text(json.dumps([{'id': 'FACE-1', 'nome': 'Ana', 'embedding': [1.0, 0.0], 'count': 2}]),
                           encoding='utf-8')
        items, dirty = GalleryStore(self.path, initial_paths=(initial,)).load()
        self.assertEqual(items[0]['name'], 'Ana')
        self.assertEqual(items[0]['prototypes'], [{'v': [1.0, 0.0]}])
        self.assertTrue(dirty)


if __name__ == '__main__':
    unittest.main()
