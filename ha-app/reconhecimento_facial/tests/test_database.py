"""Banco do App: gravação tudo ou nada, recuperação pela cópia, restrições e exclusão sem deixar rastro."""

import contextlib
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from facerec import database as module
from facerec.database import VERSION, Database, DatabaseFailure, NewerDatabase

ANA, BIA = 'FACE-AAAA0001', 'FACE-BBBB0002'


class DatabaseTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'app.db'
        self.logged = []
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(module, 'log', self.logged.append).start()

    def open(self) -> Database:
        return Database(self.path)

    def people(self, db: Database) -> None:
        with db.change() as c:
            c.executemany('INSERT INTO people (id, name, created_at) VALUES (?, ?, 1)', [(ANA, 'Ana'), (BIA, 'Bia')])
            c.executemany('INSERT INTO samples (person_id, code, original) VALUES (?, ?, ?)', [(ANA, '0' * 10, 1), (ANA, '1' * 10, 0), (BIA, '2' * 10, 1)])
            c.execute("INSERT INTO suspensions VALUES (2, 1, 'galeria', ?, 'Bia', '[]', '{}')", (BIA,))
            c.execute('INSERT INTO different_people VALUES (?, ?)', (ANA, BIA))
            c.execute("INSERT INTO alerts (person_id, key, since, content) VALUES (?, 'k', 1, '{}')", (ANA,))

    def count(self, db: Database, table: str) -> int:
        return db.rows(f'SELECT count(*) FROM {table}')[0][0]

    def test_settings_survive_a_restart_and_change_together(self):
        db = self.open()
        db.set(threshold=0.5, steps={'sala': 'menor'}, name='Joã')
        db.set(threshold=None)
        again = self.open()
        self.assertEqual((again.get('threshold', 1), again.get('steps'), again.get('name')), (1, {'sala': 'menor'}, 'Joã'))
        with self.assertRaises(ValueError), again.change():
            again.set(name='outro')
            raise ValueError  # no meio: nada vale
        self.assertEqual(again.get('name'), 'Joã')

    def test_wrong_content_is_refused(self):
        db = self.open()
        self.people(db)
        for query in ("INSERT INTO samples (person_id, code) VALUES ('FACE-NINGUEM', '0123456789')",
                      f"INSERT INTO samples (person_id, code, original) VALUES ('{ANA}', '0123456789', 1)",
                      f"INSERT INTO samples (person_id, code) VALUES ('{ANA}', '0000000000')",
                      f"INSERT INTO samples (person_id, code) VALUES ('{ANA}', 'curto')",
                      f"INSERT INTO different_people VALUES ('{BIA}', '{ANA}')", f"INSERT INTO different_people VALUES ('{ANA}', '{ANA}')",
                      "INSERT INTO settings VALUES ('a', '{')", "UPDATE people SET hue = 180", "UPDATE people SET hue = 'azul'", "UPDATE people SET name = ''",
                      "INSERT INTO camera_switches VALUES ('sala', 'foto')", "INSERT INTO exclusion_regions VALUES ('sala', '{}')"):
            with self.subTest(query), self.assertRaises(sqlite3.Error), db.change() as c:
                c.execute(query)

    def test_what_belongs_to_a_person_or_a_camera_goes_with_it(self):
        db = self.open()
        self.people(db)
        with db.change() as c:
            c.execute('DELETE FROM people WHERE id = ?', (BIA,))
        self.assertEqual(db.rows('SELECT resembles_id, resembles FROM suspensions'), [(None, 'Bia')])  # a suspensão da Ana continua
        self.assertEqual((self.count(db, 'different_people'), self.count(db, 'samples')), (0, 2))
        with db.change() as c:
            c.execute('DELETE FROM people WHERE id = ?', (ANA,))
            c.execute("INSERT INTO cameras VALUES ('sala', 0, 'Sala', 'rtsp://x', '', '')")
            c.execute("INSERT INTO camera_switches VALUES ('sala', 'foto')")
            c.execute("INSERT INTO exclusion_regions VALUES ('sala', '{}')")
            c.execute("DELETE FROM cameras WHERE slug = 'sala'")
        self.assertEqual([self.count(db, t) for t in ('samples', 'suspensions', 'alerts', 'camera_switches', 'exclusion_regions')], [0] * 5)
        self.assertEqual(db.rows('PRAGMA foreign_key_check'), [])

    def test_a_broken_file_gives_its_place_to_the_copy(self):
        db = self.open()
        self.people(db)
        db.tick()
        for content in (b'x' * 5000, self.path.read_bytes()[:3000] + b'\xff' * 9000):
            self.path.write_bytes(content)
            again = self.open()
            self.assertEqual((self.count(again, 'people'), again.get('recovered')), (2, True))
        self.assertEqual(len([p for p in self.path.parent.iterdir() if '.broken-' in p.name]), 2)
        self.assertIn('recuperado da cópia', self.logged[-1])

    def test_an_empty_file_beside_a_copy_lost_its_content(self):
        db = self.open()
        db.set(a=1)
        self.path.write_bytes(b'')  # sem cópia: pode ser uma primeira partida interrompida
        self.assertEqual((self.open().get('a'), db.copy.exists()), (None, False))
        db.set(a=1)
        db.tick()
        self.path.write_bytes(b'')
        again = self.open()
        self.assertEqual((again.get('a'), again.get('recovered')), (1, True))
        self.path.write_bytes(b'')
        db.copy.write_bytes(b'')  # os dois
        self.assertEqual((self.open().get('a'), self.open().get('recovered')), (None, True))

    def test_without_space_to_bring_the_copy_back_it_stops_and_keeps_it(self):
        db = self.open()
        db.set(a=1)
        db.tick()
        self.path.write_bytes(b'x' * 9000)
        with mock.patch.object(module.shutil, 'copyfile', side_effect=OSError(28, 'No space left on device')), self.assertRaises(DatabaseFailure):
            self.open()
        self.assertEqual(self.open().get('a'), 1)

    def test_without_the_copy_it_starts_empty_and_says_so(self):
        db = self.open()
        self.people(db)
        db.tick()
        self.assertIsNone(db.get('recovered'))
        self.path.write_bytes(b'x' * 5000)
        db.copy.write_bytes(b'x' * 5000)
        again = self.open()
        self.assertEqual((self.count(again, 'people'), again.get('recovered')), (0, True))
        again.set(a=1)
        again.tick(now=True)
        self.path.unlink()  # só sumiu, e a cópia está boa
        self.assertEqual(self.open().get('a'), 1)

    def test_a_newer_file_is_not_touched(self):
        self.open()
        with contextlib.closing(sqlite3.connect(self.path)) as raw:
            raw.execute(f'PRAGMA user_version = {VERSION + 1}')
        before = self.path.read_bytes()
        with self.assertRaises(NewerDatabase):
            Database(self.path)
        self.assertEqual((self.path.read_bytes(), len(list(self.path.parent.iterdir()))), (before, 1))

    def test_a_deleted_person_leaves_no_trace_in_the_files(self):
        db = self.open()
        with db.change() as c:
            c.execute("INSERT INTO people (id, name, created_at) VALUES (?, 'Nome Muito Raro', 1)", (ANA,))
        db.tick()
        self.assertTrue(b'Nome Muito Raro' in self.path.read_bytes() and b'Nome Muito Raro' in db.copy.read_bytes())
        with db.change() as c:
            c.execute('DELETE FROM people')
        db.tick(now=True)
        self.assertFalse(any(b'Muito Raro' in p.read_bytes() for p in self.path.parent.iterdir()))

    def test_stopping_before_the_copy_leaves_no_one_deleted_in_it(self):
        db = self.open()
        self.people(db)
        db.tick()
        with db.change() as c:
            c.execute('DELETE FROM people')
        db._tmp.write_bytes(b'Ana')  # a cópia parou no meio
        again = self.open()
        self.assertFalse(db._tmp.exists())
        again.tick()
        self.assertNotIn(ANA.encode(), db.copy.read_bytes())

    def test_a_full_disk_changes_nothing_and_looks_like_a_disk_error(self):
        db = self.open()
        db.set(a='antes')
        pages, connect = db.rows('PRAGMA page_count')[0][0], db._connect

        def full():
            found = connect()
            found.execute(f'PRAGMA max_page_count = {pages}')
            return found
        with mock.patch.object(db, '_connect', full), self.assertRaises(DatabaseFailure):
            db.set(a='x' * 100_000)
        self.assertEqual(db.get('a'), 'antes')
        self.assertTrue(issubclass(DatabaseFailure, OSError))

    def test_a_copy_that_fails_keeps_the_one_before_and_is_tried_again(self):
        db = self.open()
        db.set(a=1)
        db.tick()
        before = db.copy.read_bytes()
        db.set(a=2)
        with mock.patch.object(module.os, 'replace', side_effect=OSError(28, 'cheio')):
            db.tick(now=True)
        self.assertEqual(db.copy.read_bytes(), before)
        db.tick()  # ainda no intervalo
        self.assertEqual(db.copy.read_bytes(), before)
        db.tick(now=True)
        with contextlib.closing(sqlite3.connect(db.copy)) as copy:
            self.assertEqual(copy.execute("SELECT value FROM settings WHERE name = 'a'").fetchone(), ('2',))

    def test_a_process_killed_in_the_middle_leaves_the_one_before(self):
        self.open().set(a='antes')
        code = ('import os, sys\nfrom pathlib import Path\nfrom facerec.database import Database\n'
                'raw = Database(Path(sys.argv[1]))._connect()\n'
                "raw.execute('PRAGMA cache_size = 1')\n"  # o que não cabe na memória já vai para o arquivo, antes do fim
                "raw.execute('BEGIN')\n"
                "raw.execute(\"UPDATE settings SET value = '\\\"depois\\\"'\")\n"
                "raw.executemany('INSERT INTO settings VALUES (?, ?)', ((str(n), '1' * 900) for n in range(3000)))\n"
                'print(os.path.getsize(sys.argv[1]), flush=True)\nos._exit(9)')
        done = subprocess.run([sys.executable, '-c', code, str(self.path)], capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(done.returncode, 9, done.stderr)
        self.assertGreater(int(done.stdout), 1_000_000)  # parou mesmo no meio da gravação
        again = self.open()
        self.assertEqual((again.get('a'), self.count(again, 'settings'), again.get('recovered')), ('antes', 1, None))


if __name__ == '__main__':
    unittest.main()
