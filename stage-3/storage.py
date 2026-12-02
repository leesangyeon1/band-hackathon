"""Atomically persist the dossier snapshot and the test clock together."""

import os
from pathlib import Path
import sqlite3

from state import Snapshot


class Storage:
    def __init__(self):
        directory = Path(os.environ.get("DOSSIER_DATA_DIR", ".dossier-data"))
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.database = sqlite3.connect(directory / "dossier.sqlite3")
        self.database.execute("PRAGMA journal_mode=WAL")
        self.database.execute("PRAGMA synchronous=FULL")
        self.database.execute(
            "CREATE TABLE IF NOT EXISTS dossier_state (id INTEGER PRIMARY KEY CHECK(id=1), snapshot TEXT NOT NULL, clock TEXT)"
        )

    def load(self):
        row = self.database.execute("SELECT snapshot, clock FROM dossier_state WHERE id=1").fetchone()
        return (Snapshot.model_validate_json(row[0]), row[1]) if row else (Snapshot.empty(), None)

    def save(self, snapshot, clock):
        payload = snapshot.model_dump_json(by_alias=True)
        with self.database:
            self.database.execute(
                "INSERT INTO dossier_state VALUES (1, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET snapshot=excluded.snapshot, clock=excluded.clock",
                (payload, clock),
            )

    def close(self):
        self.database.close()
