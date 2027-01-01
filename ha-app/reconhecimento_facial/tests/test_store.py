"""Cadastro num arquivo só: nunca perder pessoas, mesmo com arquivo corrompido ou de outra versão."""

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

    def write(self, *names) -> None:
        for name in names:
            (self.dir / name).write_text(json.dumps({'version': SCHEMA_VERSION, 'items': [ITEM]}), encoding='utf-8')

    def test_corrupt_file_is_set_aside_and_backup_is_used(self):
        self.write('gallery.json.bak')
        self.path.write_text('{"version": 3, "items": [', encoding='utf-8')  # gravação pela metade
        self.assertEqual(GalleryStore(self.path).load(), [ITEM])
        self.assertTrue(any('corrompida' in f for f in self.files()), self.files())

    def test_missing_main_file_uses_backup(self):
        self.write('gallery.json.bak')
        self.assertEqual(GalleryStore(self.path).load(), [ITEM])

    def test_corrupt_without_backup_is_never_deleted(self):
        self.path.write_text('lixo', encoding='utf-8')
        self.assertEqual(GalleryStore(self.path).load(), [])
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
        self.assertEqual(GalleryStore(self.path, legacy_path=legacy).load(), [ITEM])

    def test_old_list_format_is_set_aside(self):
        self.path.write_text(json.dumps([{'id': 'FACE-1', 'embedding': [1.0]}]), encoding='utf-8')
        self.assertEqual(GalleryStore(self.path).load(), [])
        self.assertTrue(any('antiga' in f for f in self.files()))

    def test_initial_gallery_accepts_old_list_format(self):
        initial = self.dir / 'initial_gallery.json'
        initial.write_text(json.dumps([{'id': 'FACE-1', 'nome': 'Ana', 'embedding': [1.0, 0.0], 'count': 2}]),
                           encoding='utf-8')
        items = GalleryStore(self.path, initial_paths=(initial,)).load()
        self.assertEqual(items[0]['name'], 'Ana')
        self.assertEqual(items[0]['prototypes'], [{'v': [1.0, 0.0]}])


if __name__ == '__main__':
    unittest.main()
