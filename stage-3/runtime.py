"""Durable transactions for the single-process Dossier service."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import sqlite3

from state import Snapshot, Store, digest, timestamp
from temporal import Timeline, attempt_from_build


def snapshot(store):
    return {"track": "dossier", "format_version": 1, "stage": 3,
            "state": store.model_dump(mode="json")}


class Runtime:
    """Commit state on the event loop, with no await between publication steps."""

    def __init__(self):
        path = Path(os.getenv("DOSSIER_STATE_FILE", "data/dossier.sqlite3"))
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.execute("PRAGMA synchronous = FULL")
        self.db.execute("CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY, payload TEXT NOT NULL)")
        row = self.db.execute("SELECT payload FROM state WHERE id = 1").fetchone()
        self.clock = None
        store = Store()
        if row is not None:
            saved = json.loads(row[0])
            self.clock = saved["clock"]
            if self.clock is not None:
                timestamp(self.clock)
            store = Snapshot.model_validate(saved["snapshot"]).state
        self.jobs = {}
        self.install(store, self.rebuild(store))

    def close(self):
        self.db.close()

    def rebuild(self, store):
        timelines = {domain: Timeline(dossier) for domain, dossier in store.dossiers.items()}
        events = sorted(event for timeline in timelines.values() for event in timeline.events)
        changes = []
        for _, group in events:
            changes.extend(
                {"seq": seq, **event} for seq, event in enumerate(group, start=len(changes) + 1)
            )
        next_commit = 1 + sum(
            record.commit_order is not None for d in store.dossiers.values() for record in d.build_history.builds
        )
        return timelines, changes, next_commit

    def install(self, store, projections):
        self.store = store
        self.receipts = {receipt.scope(): receipt for receipt in self.store.receipts}
        self.timelines, self.changes, self.next_commit = projections

    def now(self):
        return self.clock or datetime.now(timezone.utc).isoformat()

    def persist(self, store, clock):
        payload = json.dumps({"snapshot": snapshot(store), "clock": clock}, ensure_ascii=False)
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO state (id, payload) VALUES (1, ?)", (payload,))

    def set_clock(self, clock):
        self.persist(self.store, clock)
        self.clock = clock

    def replace(self, store, *, clock=None):
        projections = self.rebuild(store)
        clock = self.clock if clock is None else clock
        self.persist(store, clock)
        for job in self.jobs.values():
            job.cancel()
        self.jobs = {}
        self.clock = clock
        self.install(store, projections)

    def snapshot(self):
        return snapshot(self.store)

    def login_token(self, user, *, new=False):
        token = secrets.token_urlsafe(32)
        changes = {"tokens": {**self.store.tokens, digest(token): user.id}}
        if new:
            changes["users"] = {**self.store.users, user.email: user}
        store = self.store.model_copy(update=changes)
        self.persist(store, self.clock)
        self.store = store
        return {"user_id": user.id, "display_name": user.display_name, "token": token}

    def remember(self, receipt, dossier=None):
        changes = {"receipts": [*self.store.receipts, receipt]}
        timeline = None
        if dossier is not None:
            changes["dossiers"] = {**self.store.dossiers, dossier.domain: dossier}
            timeline = Timeline(dossier)
        store = self.store.model_copy(update=changes)
        self.persist(store, self.clock)
        self.store = store
        self.receipts[receipt.scope()] = receipt
        if timeline is not None:
            self.timelines[dossier.domain] = timeline

    def finish(self, dossier, record):
        attempt = attempt_from_build(dossier.domain, record, dossier.fields)
        store = self.store.model_copy(update={"dossiers": {**self.store.dossiers, dossier.domain: dossier}})
        self.persist(store, self.clock)
        self.store = store
        events = self.timelines[dossier.domain].append(attempt)
        self.changes.extend(
            {"seq": seq, **event} for seq, event in enumerate(events, start=len(self.changes) + 1)
        )
        self.next_commit += 1
