"""Durable transactions for the single-process Dossier service."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import sqlite3

from state import (
    BUILD_BUDGET, ActiveBuild, BatchView, CompletedBuild, Snapshot, Store, digest, rank_evidence, timestamp,
)
from temporal import Timeline, attempt_from_build


def snapshot(store):
    return {"track": "dossier", "format_version": 1, "stage": 4,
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
        self.db.execute("CREATE TABLE IF NOT EXISTS active_builds (domain TEXT PRIMARY KEY, payload TEXT NOT NULL)")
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
        self.active = {
            domain: ActiveBuild.model_validate_json(payload)
            for domain, payload in self.db.execute("SELECT domain, payload FROM active_builds ORDER BY domain")
        }
        self.install(store, self.rebuild(store))
        for domain in tuple(self.active):
            # Do not replay uncertain outbound calls. Charge durable settled spend
            # and only the requests still reserved when the process stopped.
            self.finish(domain)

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

    def persist(self, store, clock, *, started=None, finished=None, clear=False):
        payload = json.dumps({"snapshot": snapshot(store), "clock": clock}, ensure_ascii=False)
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO state (id, payload) VALUES (1, ?)", (payload,))
            if clear:
                self.db.execute("DELETE FROM active_builds")
            if finished is not None:
                self.db.execute("DELETE FROM active_builds WHERE domain = ?", (finished,))
            for domain, active in (started or {}).items():
                self.db.execute("INSERT INTO active_builds VALUES (?, ?)", (domain, active.model_dump_json()))

    def set_clock(self, clock):
        self.persist(self.store, clock)
        self.clock = clock

    def replace(self, store, *, clock=None):
        projections = self.rebuild(store)
        clock = self.clock if clock is None else clock
        self.persist(store, clock, clear=True)
        for job in self.jobs.values():
            job.cancel()
        self.jobs = {}
        self.active = {}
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

    def remember(self, receipt, *, new_dossiers=(), started=None, batch=None):
        changes = {"receipts": [*self.store.receipts, receipt]}
        timelines = {dossier.domain: Timeline(dossier) for dossier in new_dossiers}
        if new_dossiers:
            changes["dossiers"] = {**self.store.dossiers, **{d.domain: d for d in new_dossiers}}
        if batch is not None:
            changes["batches"] = {**self.store.batches, batch.batch_id: batch}
        store = self.store.model_copy(update=changes)
        self.persist(store, self.clock, started=started)
        self.store = store
        self.receipts[receipt.scope()] = receipt
        self.timelines.update(timelines)
        self.active.update(started or {})

    def remaining(self, build):
        if self.jobs.get(build.domain) is not build:
            return 0
        active = self.active[build.domain]
        available = BUILD_BUDGET - active.spent_units - active.reserved_units
        if active.batch_id is not None:
            batch = self.store.batches[active.batch_id]
            used = batch.spent_units + sum(
                item.spent_units + item.reserved_units
                for item in self.active.values() if item.batch_id == batch.batch_id
            )
            available = min(available, batch.budget_units - used)
        return available

    def write_active(self, domain, active):
        with self.db:
            self.db.execute("UPDATE active_builds SET payload = ? WHERE domain = ?",
                            (active.model_dump_json(), domain))
        self.active[domain] = active

    def reserve(self, build, cost):
        if cost > self.remaining(build):
            return False
        active = self.active[build.domain]
        self.write_active(build.domain, active.model_copy(update={"reserved_units": active.reserved_units + cost}))
        return True

    def settle(self, build, cost, charge):
        if self.jobs.get(build.domain) is not build:
            return
        active = self.active[build.domain]
        self.write_active(build.domain, active.model_copy(update={
            "spent_units": active.spent_units + charge,
            "reserved_units": active.reserved_units - cost,
        }))

    def batch_view(self, batch):
        pending = [item for item in self.active.values() if item.batch_id == batch.batch_id]
        return BatchView(
            batch_id=batch.batch_id, state="running" if pending else "done", budget_units=batch.budget_units,
            spent_units=batch.spent_units + sum(item.spent_units for item in pending),
            dossiers=[{"domain": domain, "state": "building" if domain in self.active
                       else self.store.dossiers[domain].state} for domain in batch.domains],
        )

    def finish(self, domain, evidence=None):
        active = self.active[domain]
        dossier = self.store.dossiers[domain]
        history = dossier.build_history
        record = CompletedBuild(
            order=len(history.builds) + 1, started_at=active.started_at,
            outcome="failed" if evidence is None else "ready", spent_units=active.spent_units + active.reserved_units,
            evidence=evidence, commit_order=self.next_commit, stage4=True, batch_id=active.batch_id,
        )
        updates = {
            "state": record.outcome, "spent_units": dossier.spent_units + record.spent_units,
            "build_history": history.model_copy(update={"builds": [*history.builds, record]}),
        }
        if evidence is not None:
            updates.update(fields=rank_evidence(domain, evidence, active.started_at),
                           researched_at=active.started_at, evidence=evidence)
        dossier = dossier.model_copy(update=updates)
        attempt = attempt_from_build(dossier.domain, record, dossier.fields)
        changes = {"dossiers": {**self.store.dossiers, domain: dossier}}
        if active.batch_id is not None:
            batch = self.store.batches[active.batch_id]
            changes["batches"] = {**self.store.batches, batch.batch_id: batch.model_copy(update={
                "spent_units": batch.spent_units + record.spent_units,
            })}
        store = self.store.model_copy(update=changes)
        self.persist(store, self.clock, finished=domain)
        self.store = store
        del self.active[domain]
        self.jobs.pop(domain, None)
        events = self.timelines[dossier.domain].append(attempt)
        self.changes.extend(
            {"seq": seq, **event} for seq, event in enumerate(events, start=len(self.changes) + 1)
        )
        self.next_commit += 1
