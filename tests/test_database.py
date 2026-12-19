"""Verify that the source files reproduce the working database."""
from collections import Counter
from contextlib import closing, redirect_stdout
import io
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from database.build import DATABASE, build


class DatabaseTests(unittest.TestCase):
    def test_rebuild_matches_every_table_and_view(self):
        with TemporaryDirectory() as directory:
            fresh = Path(directory) / "fresh.sqlite"
            with redirect_stdout(io.StringIO()):
                build(output=fresh)
            with self.assertRaises(FileExistsError):
                build(output=fresh)
            with closing(sqlite3.connect(fresh.as_uri() + "?mode=ro", uri=True)) as db:
                db.execute("ATTACH DATABASE ? AS working", (DATABASE.as_uri() + "?mode=ro",))
                query = "SELECT name, type FROM {}.sqlite_master WHERE type IN ('table','view')"
                objects = set(db.execute(query.format("main")))
                self.assertEqual(objects, set(db.execute(query.format("working"))))
                self.assertEqual(Counter(kind for _, kind in objects), {"table": 9, "view": 2})
                for name, _ in objects:
                    with self.subTest(name=name):
                        rebuilt = db.execute(f'SELECT * FROM main."{name}"').fetchall()
                        saved = db.execute(f'SELECT * FROM working."{name}"').fetchall()
                        self.assertCountEqual(rebuilt, saved)
