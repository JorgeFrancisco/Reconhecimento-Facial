"""Nomes em uma linha só e eventos.csv que continua legível com qualquer nome."""

import csv
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from adapters.desktop.__main__ import EventLog
from facerec.config import Settings, clean_name, parse_fixed_names
from facerec.gallery import Gallery, GalleryStore, PhotoStore
from facerec.hub import Hub

from tests.helpers import FakeDetector, FakeQuality, FakeRecognizer, random_person, sample_of


class CleanNameTest(unittest.TestCase):
    def test_line_breaks_and_tabs_become_one_space(self):
        self.assertEqual(clean_name('Ana\nMaria'), 'Ana Maria')
        self.assertEqual(clean_name(' Ana\r\n\tMaria  Souza '), 'Ana Maria Souza')
        self.assertEqual(clean_name('Ana\x00Maria'), 'Ana Maria')

    def test_ordinary_names_do_not_change(self):
        for name in ('Paulo Lima', 'Bia Souza', "D'Ávila; filho", 'José-Carlos'):
            self.assertEqual(clean_name(name), name)

    def test_empty_values(self):
        self.assertEqual(clean_name(None), '')
        self.assertEqual(clean_name(' \n\t '), '')

    def test_fixed_names_option_is_cleaned(self):
        self.assertEqual(parse_fixed_names(['face-1=Ana\tMaria']), {'FACE-1': 'Ana Maria'})


class RenameTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        directory = Path(self.tmp.name)
        self.gallery = Gallery(GalleryStore(directory / 'gallery.json'), PhotoStore(directory / 'photos'))
        self.ana = self.gallery.enroll([sample_of(random_person())], 'Ana')
        self.hub = Hub(Settings(), self.gallery, FakeDetector(), FakeRecognizer(), FakeQuality())

    def tearDown(self):
        self.tmp.cleanup()

    def test_rename_keeps_the_name_in_one_line(self):
        self.hub.rename(self.ana.id, 'Ana\nPaula')
        self.assertEqual(self.ana.name, 'Ana Paula')

    def test_name_saved_with_a_line_break_is_fixed_when_loaded(self):
        self.ana.name = 'Ana\nPaula'  # gravado por uma versão antiga
        self.gallery._dirty = True
        self.gallery.save(force=True)
        again = Gallery(self.gallery.store, self.gallery.photos)
        self.assertEqual([i.name for i in again.identities], ['Ana Paula'])


class EventLogTest(unittest.TestCase):
    def test_names_with_separator_or_line_break_keep_the_columns(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = EventLog(Path(tmp), interval=0.0)
            face = SimpleNamespace(bbox=np.array([10, 10, 130, 130]), confidence=0.95)
            for title, detail in [('Ana; Maria', 'FACE-1'), ('Bia', 'Bia ou "Cris"?'), ('Dani\nEla', 'acompanhado'),
                                  ('Paulo Lima', 'FACE-0000000D')]:
                events.log(SimpleNamespace(face=face, title=title, detail=detail, sim=0.71))
            with events.csv.open(encoding='utf-8', newline='') as f:
                rows = list(csv.reader(f, delimiter=';'))
            self.assertEqual(rows[0], EventLog.HEADER)
            self.assertEqual([len(r) for r in rows], [6] * 5)
            self.assertEqual([r[1] for r in rows[1:]], ['Ana; Maria', 'Bia', 'Dani\nEla', 'Paulo Lima'])
            self.assertEqual(rows[2][2], 'Bia ou "Cris"?')
            # nome comum continua igual a antes (sem aspas)
            last = events.csv.read_text(encoding='utf-8').splitlines()[-1]
            self.assertTrue(last.endswith(';Paulo Lima;FACE-0000000D;0.710;0.95;120'))


if __name__ == '__main__':
    unittest.main()
