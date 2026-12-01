"""Build-order history, effective dates, and reconstruction of prior-stage exports."""

from candidates import current_origins, effective_date, extracted_pages, investor_dates, legacy_evidence, member_origins, page_metadata, select_profile
from lineage import url_host
from state import BuildRecord, Change, DossierField, HistoryEntry, PageVersion, instant, unknown_fields
from support import FIELDS, PROFILE_FIELDS, STAGE3_FIELDS


def moment(value):
    return instant(value)[0]


def candidates_of(fields):
    for field, result in fields.items():
        for candidate in result.candidates or ():
            yield field, candidate


def candidates_in_versions(versions):
    for version in versions or ():
        for field, candidates in version.candidates.items():
            for candidate in candidates:
                yield field, candidate


def track_learning(build, known, previous):
    for rows in (candidates_of(build.fields), candidates_in_versions(build.versions)):
        for field, candidate in rows:
            identity = candidate.title or field, candidate.value, candidate.url, candidate.provider
            candidate.learned_at = known.setdefault(identity, candidate.learned_at or build.time)
    for name, field in build.fields.items():
        old = previous.fields.get(name) if previous else None
        if field.value is not None:
            field.learned_at = old.learned_at if old and field.value == old.value else build.time


def correction(old, new):
    return bool(old and new and old.true_from and new.true_from and new.true_from <= old.true_from)


def selected_titles(field):
    return {candidate.title: candidate for candidate in field.candidates or () if candidate.selected} if field else {}


def entry_type(field, old, new):
    if field == "investors":
        before = set(old.value or ()) if old else set()
        after = set(new.value or ())
        dates = investor_dates([row.model_dump() for row in new.candidates or ()])
        backdated = old and old.true_from and not (before - after) and all(
            dates.get(name) and dates[name] <= old.true_from for name in after - before
        )
        return "correction" if backdated else "change"
    if field != "executives":
        return "correction" if correction(old, new) else "change"
    before, after = selected_titles(old), selected_titles(new)
    differing = [
        (before.get(title), after.get(title))
        for title in before.keys() | after.keys()
        if (before[title].value if title in before else None) != (after[title].value if title in after else None)
    ]
    return "correction" if differing and all(correction(a, b) for a, b in differing) else "change"


def annotate_origins(prior, current):
    standing = {name: {} for name in PROFILE_FIELDS}
    for index, build in enumerate((*prior, current)):
        if build.fields is None:
            continue
        for name, field in build.fields.items():
            public = field.public()
            members = member_origins(public)
            previous = standing[name]
            active = {}
            for member, origins in members.items():
                accumulated, since = previous.get(member, (set(), None))
                accumulated = accumulated | origins
                active[member] = accumulated, since or ((index, build.time) if len(accumulated) >= 2 else None)
            standing[name] = active
            if build is current:
                current_keys = current_origins(public)
                field.origins = current_keys["origins"]
                field.corroborated = current_keys["corroborated"]
                qualified = [since for _, since in active.values()]
                field.corroborated_since = max(qualified)[1] if qualified and all(qualified) else None


def record_completed(snapshot, dossier, build):
    previous = dossier.latest_ready()
    if build.outcome == "ready":
        seen = {}
        for prior in dossier.builds:
            if prior.fields is None:
                continue
            for field, candidate in candidates_of(prior.fields):
                key = candidate.title or field, candidate.value, candidate.url, candidate.provider
                seen.setdefault(key, candidate.learned_at or prior.time)
        track_learning(build, seen, previous)
        annotate_origins(dossier.builds[dossier.standing_start:], build)

        for name in PROFILE_FIELDS:
            new = build.fields[name]
            old = previous.fields[name] if previous else None
            before = old.value if old else None
            if before == new.value:
                continue
            kind = entry_type(name, old, new) if previous else "initial"
            dossier.history[name].append(HistoryEntry(
                type=kind, value=new.value, true_from=new.true_from, learned_at=build.time, citations=new.citations,
            ))
            if kind != "initial":
                snapshot.changes.append(Change(
                    seq=len(snapshot.changes) + 1, domain=dossier.domain, field=name, type=kind,
                    **{"from": before}, to=new.value, true_from=new.true_from, learned_at=build.time,
                ))
    dossier.builds.append(build)


def ready_at(dossier, at):
    matching = (
        (moment(build.time), index, build)
        for index, build in enumerate(dossier.builds)
        if build.outcome == "ready" and moment(build.time) <= at
    )
    match = max(matching, default=None, key=lambda row: row[:2])
    return match[2] if match else None


def historical_dossier(dossier, build, at):
    projected = next((item for item in dossier.builds if item.projected), None)
    if projected:
        archival_spend = sum(item.spent_units for item in dossier.legacy_builds) if moment(projected.time) <= at else 0
    else:
        archival_spend = sum(item.spent_units for item in dossier.legacy_builds if moment(item.time) <= at)
    cost = archival_spend + sum(item.spent_units for item in dossier.builds if moment(item.time) <= at)
    return {
        "dossier_id": dossier.id, "domain": dossier.domain, "state": "ready", "researched_at": build.time,
        "spent_units": cost, "fields": {name: build.fields[name].public() for name in PROFILE_FIELDS},
    }


def versions_at(builds, at):
    versions = {}
    for build in builds:
        if build.outcome != "ready" or moment(build.time) > at:
            continue
        for version in build.versions or ():
            date = version.true_from
            if date is None:
                versions.pop(version.url, None)
            else:
                current = versions.get(version.url, ())
                versions[version.url] = [old for old in current if old.true_from < date] + [version]
    return versions


def effective_values(dossier, true_at, as_of):
    options = {}
    for versions in versions_at(dossier.builds, as_of).values():
        active = next((version for version in reversed(versions) if version.true_from <= true_at), None)
        if active:
            for field, rows in active.candidates.items():
                for row in rows:
                    options.setdefault(row.title or field, []).append(row.model_dump())
    profile = select_profile(options)
    reference = ready_at(dossier, as_of)
    for field, value in profile.items():
        if reference and value["value"] == reference.fields[field].public()["value"]:
            value["corroborated_since"] = reference.fields[field].corroborated_since
    keys = ("value", "true_from", "citations", "origins", "corroborated", "corroborated_since")
    return {field: {key: value[key] for key in keys} for field, value in profile.items()}


def as_models(fields):
    return {name: DossierField.model_validate(value) for name, value in fields.items()}


def projection(dossier, legacy):
    ready = next((build for build in reversed(legacy) if build.outcome == "ready"), None)
    if not ready:
        return None
    source = legacy_evidence(dossier, ready)
    if all(field.candidates is not None for field in ready.fields.values()):
        options = {name: [row.model_dump() for row in old.candidates] for name, old in ready.fields.items()}
        for name, rows in options.items():
            recovered = source.by_field[name]
            for row in rows:
                match = recovered.get((row["url"], row["value"]))
                row["true_from"] = match["true_from"] if match else effective_date(None, row["published_at"])
                row["learned_at"] = row["retrieved_at"]
                row["origin"] = row["origin"] or url_host(row["url"])
        fields = select_profile(options)
    else:
        fields = source.fields()
    # A Stage 1 projection knows a version only for each URL of an imported candidate.
    source.pages.clear()
    return BuildRecord(
        time=ready.time, outcome="ready", spent_units=0, calls=[], projected=True,
        fields=fields, versions=source.versions(fields),
    )


def native_stage2_record(dossier, build):
    if build.fields is None:
        build.versions = []
        return
    pages = {}
    for url, body, _, recorded in extracted_pages(build):
        _, _, date = page_metadata(dossier.domain, url, body, legacy=False, recorded=recorded)
        pages[url] = {"url": url, "true_from": date, "candidates": {}}
    options = {}
    for name in FIELDS:
        rows = [candidate.model_dump() for candidate in build.fields[name].candidates or ()]
        options[name] = rows
        for row in rows:
            row["origin"] = row["origin"] or url_host(row["url"])
            url = row["url"]
            version = pages.setdefault(url, {
                "url": url, "true_from": effective_date(None, row["published_at"]), "candidates": {},
            })
            row["true_from"] = version["true_from"]
            version["candidates"].setdefault(name, []).append(row)
    build.fields = as_models(select_profile(options))
    build.versions = [PageVersion.model_validate(version) for version in pages.values()]


def validate_current(snapshot):
    """Verify record links without reordering genuine feed entries or snapshots."""
    for dossier in snapshot.dossiers.values():
        if set(dossier.history) != set(PROFILE_FIELDS):
            raise ValueError("Invalid history fields.")
        current = dossier.latest_ready()
        for name, entries in dossier.history.items():
            if current and current.fields[name].value is not None and not entries:
                raise ValueError("Selected field is missing its history.")
            available = iter(build for build in dossier.builds if build.fields is not None)
            for entry in entries:
                if not any(build.time == entry.learned_at and build.fields[name].value == entry.value for build in available):
                    raise ValueError("History entries are not in build order.")
        for build in dossier.builds:
            if build.versions is None or (build.fields is not None and set(build.fields) != set(PROFILE_FIELDS)):
                raise ValueError("Temporal build records require their page versions.")
            if build.fields is None:
                continue
            options = {}
            for field, candidate in candidates_of(build.fields):
                if candidate.learned_at is None:
                    raise ValueError("Candidate must record when it was learned.")
                options.setdefault(candidate.title or field, []).append(
                    candidate.model_dump(exclude={"title"} if candidate.title is None else set())
                )
            for name, expected in select_profile(options).items():
                actual = build.fields[name].public()
                if actual["value"] is not None and actual["learned_at"] is None:
                    raise ValueError("Selected field must record when it was learned.")
                if any(actual[key] != value for key, value in expected.items() if key not in ("learned_at", "corroborated_since")):
                    raise ValueError("Stored candidates do not match the selection rule.")


def upgrade_stage3(snapshot):
    for dossier in snapshot.dossiers.values():
        if set(dossier.history) != set(STAGE3_FIELDS):
            raise ValueError("Invalid legacy history.")
        dossier.history["investors"] = []
        for index, build in enumerate(dossier.builds):
            if build.versions is None:
                raise ValueError("Missing Stage 3 page versions.")
            if build.fields is None:
                continue
            if set(build.fields) != set(STAGE3_FIELDS):
                raise ValueError("Invalid Stage 3 dossier fields.")
            build.fields["investors"] = DossierField.model_validate(unknown_fields()["investors"])
            for rows in (candidates_of(build.fields), candidates_in_versions(build.versions)):
                for _, candidate in rows:
                    candidate.origin = candidate.origin or url_host(candidate.url)
            annotate_origins(dossier.builds[:index], build)


def migrate_snapshot(snapshot):
    """Project Stage 1 evidence and retain verified Stage 2 build boundaries offline."""
    if snapshot.schema_stage == 4:
        validate_current(snapshot)
        return
    if snapshot.schema_stage == 3:
        upgrade_stage3(snapshot)
        snapshot.schema_stage = 4
        return
    if snapshot.changes or any(dossier.legacy_builds or any(dossier.history.values()) for dossier in snapshot.dossiers.values()):
        raise ValueError("Legacy exports do not contain temporal records.")
    for dossier in snapshot.dossiers.values():
        old = dossier.builds
        # The frozen Stage 2 transport records every attempted HTTP call. Its
        # imported Stage 1 calls have empty attempts lists, even after re-export.
        boundary = next((index for index, build in enumerate(old) if any(call.attempts for call in build.calls)), len(old))
        dossier.legacy_builds = old[:boundary]
        projected = projection(dossier, dossier.legacy_builds)
        dossier.builds = [projected] if projected else []
        for build in old[boundary:]:
            native_stage2_record(dossier, build)
            dossier.builds.append(build)

        known = {}
        previous = None
        for index, build in enumerate(dossier.builds):
            if build.fields is not None:
                track_learning(build, known, previous)
                # Earlier Stage 2 builds remain readable as historical snapshots.
                # Only the imported ready snapshot seeds standing origins for later builds.
                annotate_origins([], build)
                dossier.standing_start = index
                previous = build
        if previous:
            for field, result in previous.fields.items():
                if result.value is not None:
                    result.learned_at = previous.time
                    dossier.history[field].append(HistoryEntry(
                        type="initial", value=result.value, true_from=result.true_from,
                        learned_at=previous.time, citations=result.citations,
                    ))
    snapshot.schema_stage = 4
