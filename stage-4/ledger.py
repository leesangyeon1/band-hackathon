"""Advance reservations and durable accounting at the provider send boundary."""

import asyncio

from state import BuildRecord


class Ledger:
    def __init__(self, state, persist):
        self.state = state
        self.persist = persist
        self.changed = asyncio.Event()

    def notify(self):
        self.changed.set()
        self.changed = asyncio.Event()

    def active(self, domain, job):
        return self.state().pending.get(domain) is job

    async def reserve(self, domain, job, call):
        units = call.reserved_units
        while self.active(domain, job):
            if job.budgeted + units > 80:
                return False
            if job.batch_id is not None:
                data = self.state()
                batch = data.batches[job.batch_id]
                if batch.exhausted:
                    return False
                tasks = [other for other in data.pending.values() if other.batch_id == batch.id]
                available = batch.budget_units - batch.spent_units
                if sum(other.spent for other in tasks) + units > available:
                    batch.exhausted = True
                    self.persist()
                    self.notify()
                    return False
                if sum(other.budgeted for other in tasks) + units > available:
                    await self.changed.wait()
                    continue
            job.calls.append(call)
            self.persist()
            return True
        return False

    def wire(self, domain, job, call, method, phase, status):
        if not self.active(domain, job):
            raise asyncio.CancelledError
        billable = method == "POST"
        if phase == "send":
            if billable:
                call.in_flight = True
                self.persist()
            return
        if billable:
            call.in_flight = False
            if status is None or 200 <= status < 300:
                call.units = call.reserved_units
        self.persist()

    def settle(self, domain, job, call):
        if not self.active(domain, job):
            return
        if call.in_flight:
            call.units = call.reserved_units
            call.in_flight = False
        call.reserved_units = 0
        self.persist()
        self.notify()

    def finish(self, domain, job, record):
        data = self.state()
        if job.batch_id is not None:
            data.batches[job.batch_id].spent_units += record.spent_units
        data.pending.pop(domain)
        self.notify()

    @staticmethod
    def interrupted(job):
        for call in job.calls:
            if call.in_flight:
                call.units = call.reserved_units
            call.in_flight = False
            call.reserved_units = 0
            if call.status == "pending":
                call.status = "unanswered" if call.units else "unavailable"
        return BuildRecord(
            time=job.time, outcome="failed", spent_units=job.spent,
            calls=job.calls, fields=None, versions=[],
        )

    def recover(self):
        data = self.state()
        if not data.pending:
            return
        for domain, job in list(data.pending.items()):
            record = self.interrupted(job)
            data.dossiers[domain].builds.append(record)
            self.finish(domain, job, record)
        self.persist()
