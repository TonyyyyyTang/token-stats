#!/usr/bin/env python3
"""Read local usage logs; publish only validated aggregate token counters."""

import argparse
import json
import os
import sys
import re
import tempfile
from collections import defaultdict
from datetime import datetime
from itertools import chain
from pathlib import Path
from zoneinfo import ZoneInfo

from check_output import (
    ACCOUNTS, CHECKPOINT, COUNTERS, EFFORTS, TOKEN_KEYS, empty_counts,
    load_claude_archive, load_stats, normalize_effort, normalize_model, validate_claude_archive, validate_stats,
)


class CollectionError(Exception):
    """All diagnostics are fixed strings, never data from a source record."""


def fail():
    raise CollectionError("Source usage could not be safely interpreted.")


def file_records(path):
    with path.open(encoding="utf-8") as source:
        for line in source:
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except ValueError:
                # A running agent can be halfway through its final write.
                if not line.endswith("\n"):
                    break
                fail()
            if not isinstance(record, dict):
                fail()
            yield record


def records(root):
    if not root.is_dir():
        fail()
    for path in sorted(root.rglob("*.jsonl")):
        if path.is_symlink() or not path.is_file():
            continue
        for record in file_records(path):
            yield path, record


def number(obj, key):
    value = obj.get(key, 0)
    if type(value) is not int or value < 0:
        fail()
    return value


def instant(value):
    if not isinstance(value, str):
        fail()
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        fail()
    if parsed.tzinfo is None:
        fail()
    return parsed


def identity(value):
    return value if isinstance(value, str) and value else None


def add(daily, timestamp, agent, model, counts, timezone,
        effort_totals=None, effort="unknown", effort_daily=None):
    if not any(counts):
        return
    day = timestamp.astimezone(timezone).date().isoformat()
    destinations = [daily[(day, agent, model)]]
    if effort_totals is not None:
        destinations.append(effort_totals[(agent, effort)])
    if effort_daily is not None:
        destinations.append(effort_daily[(day, agent, effort)])
    for row in destinations:
        for key, value in zip(TOKEN_KEYS, counts):
            row[key] += value
        row["total"] += sum(counts)


def merge_effort(first, second):
    if first == "unknown":
        return second
    if second != "unknown" and first != second:
        fail()
    return first


# Public account labels by config directory. A directory's own name never
# leaves this process; any further account is reported only as "other".
CLAUDE_ACCOUNTS = {".claude": "personal", ".claude-uni": "school"}


def claude_roots(home):
    """Every Claude Code account's (label, transcript root), the default first.

    A second account runs with ``CLAUDE_CONFIG_DIR=~/.claude-<name>``, so its
    transcripts live in ``~/.claude-<name>/projects``. The default root is
    required; others are read only when they are real directories (never
    symlinks) and are not the same directory as a root already listed.
    """
    default = home / ".claude/projects"
    result, seen = [("personal", default)], set()
    if default.is_dir():
        seen.add(default.resolve())
    for config in sorted(home.glob(".claude-*")):
        root = config / "projects"
        if config.is_symlink() or root.is_symlink() or not root.is_dir():
            continue
        resolved = root.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        result.append((CLAUDE_ACCOUNTS.get(config.name, "other"), root))
    return result


def account_records(roots):
    """Yield (account, record) from a root or from (account, root) pairs."""
    if isinstance(roots, (str, os.PathLike)):
        roots = [("personal", roots)]
    for account, root in roots:
        if account not in ACCOUNTS:
            fail()
        for _, record in records(Path(root)):
            yield account, record


def collect_claude(roots, daily, timezone, effort_totals=None, effort_daily=None,
                   account_totals=None):
    # IDs and intermediate records stay in memory. Both IDs are aliases so a
    # duplicate that omits one of them still joins the same usage record, and
    # a message copied into another account's root is still counted once, for
    # the account whose root was read first (the default account's).
    aliases, groups = {}, {}
    next_group = 0
    for account, record in account_records(roots):
        message = record.get("message")
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        usage = message.get("usage")
        if not isinstance(usage, dict):
            continue
        cache_write = number(usage, "cache_creation_input_tokens")
        if "cache_creation_input_tokens" not in usage:
            cache = usage.get("cache_creation", {})
            if not isinstance(cache, dict):
                fail()
            cache_write = sum(number(cache, key) for key in
                              ("ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens"))
        counts = (number(usage, "input_tokens"), number(usage, "output_tokens"),
                  number(usage, "cache_read_input_tokens"), cache_write)
        if not any(counts):
            continue
        ids = []
        for kind, value in (("message", message.get("id")),
                            ("request", record.get("requestId"))):
            value = identity(value)
            if value:
                ids.append((kind, value))
        if not ids:
            fail()  # Guessing an identity could silently count a copy twice.
        timestamp = instant(record.get("timestamp"))
        model = normalize_model(message.get("model"), "claude")
        effort = normalize_effort(record.get("effort"))
        matches = {aliases[key] for key in ids if key in aliases}
        if not matches:
            group = next_group
            next_group += 1
            groups[group] = [timestamp, model, counts, set(ids), effort, account]
        else:
            group = min(matches)
            for other in matches - {group}:
                old = groups.pop(other)
                target = groups[group]
                target[0] = min(target[0], old[0])
                target[2] = tuple(map(max, zip(target[2], old[2])))
                target[3].update(old[3])
                target[4] = merge_effort(target[4], old[4])
                if target[1] == "unknown":
                    target[1] = old[1]
                elif old[1] != "unknown" and target[1] != old[1]:
                    fail()
            target = groups[group]
            target[0] = min(target[0], timestamp)
            target[2] = tuple(map(max, zip(target[2], counts)))
            if target[1] == "unknown":
                target[1] = model
            elif model != "unknown" and model != target[1]:
                fail()
            target[3].update(ids)
            target[4] = merge_effort(target[4], effort)
        for key in groups[group][3]:
            aliases[key] = group
    for timestamp, model, counts, _, effort, account in groups.values():
        add(daily, timestamp, "claude", model, counts, timezone,
            effort_totals, effort, effort_daily)
        if account_totals is not None and any(counts):
            row = account_totals[("claude", account)]
            for key, value in zip(TOKEN_KEYS, counts):
                row[key] += value
            row["total"] += sum(counts)


def codex_counts(value):
    if not isinstance(value, dict):
        fail()
    result = tuple(number(value, key) for key in
                   ("input_tokens", "cached_input_tokens", "output_tokens"))
    if result[1] > result[0]:
        fail()
    return result


def difference(current, previous):
    result = tuple(a - b for a, b in zip(current, previous))
    # Cached input is a subset of input, including within each increment.
    return result if min(result) >= 0 and result[1] <= result[0] else None


def consume_counts(available, accounted):
    """Reconcile two prefixes of the same usage stream without double counting."""
    remainder = difference(available, accounted)
    if remainder is not None:
        return remainder, (0, 0, 0)
    remainder = difference(accounted, available)
    if remainder is not None:
        return (0, 0, 0), remainder
    fail()


def collect_codex(root, daily, timezone, archive_root=None, notices=None,
                  effort_totals=None, effort_daily=None):
    sessions, files = {}, {}
    sources = [records(root)]
    if archive_root is not None:
        sources.append(records(archive_root))
    for path, record in chain.from_iterable(sources):
        state = files.setdefault(path, {"session": None, "model": "unknown", "turn": None, "own": False})
        payload = record.get("payload")
        if not isinstance(payload, dict):
            continue
        kind = record.get("type")
        if kind == "session_meta":
            # Fork rollouts can copy the parent's metadata after the child's
            # own header. The first header owns this file for its lifetime.
            if state["session"] is not None:
                continue
            sid = identity(payload.get("id")) or identity(payload.get("session_id"))
            if not sid:
                fail()
            parent = identity(payload.get("forked_from_id"))
            session = sessions.setdefault(sid, {
                "parent": parent, "root": identity(payload.get("session_id")),
                "events": [], "efforts": {}, "boundary": False, "include": False,
            })
            session["include"] = session["include"] or path.is_relative_to(root)
            if session["parent"] != parent:
                fail()
            state["session"] = sid
            if "model" in payload:
                state["model"] = normalize_model(payload["model"], "codex")
        elif kind == "event_msg" and payload.get("type") == "thread_settings_applied":
            if state["session"] and payload.get("thread_id") == state["session"]:
                state["own"] = True
                sessions[state["session"]]["boundary"] = True
        elif kind == "turn_context":
            state["model"] = normalize_model(payload.get("model"), "codex")
            state["turn"] = identity(payload.get("turn_id"))
            effort = normalize_effort(payload.get("effort"))
            mode = payload.get("collaboration_mode")
            settings = mode.get("settings") if isinstance(mode, dict) else None
            if isinstance(settings, dict):
                effort = merge_effort(effort, normalize_effort(settings.get("reasoning_effort")))
            if state["session"] and state["turn"]:
                efforts = sessions[state["session"]]["efforts"]
                efforts[state["turn"]] = merge_effort(efforts.get(state["turn"], "unknown"), effort)
        elif kind == "token_usage_record":
            sid = state["session"]
            owner = identity(payload.get("thread_id"))
            turn = identity(payload.get("turn_id"))
            response = identity(payload.get("response_id"))
            if not sid or not owner or not turn or not response:
                fail()
            native = owner == sid
            if not native and state["own"]:
                fail()
            total = codex_counts(payload.get("thread_token_usage"))
            last = codex_counts(payload.get("usage"))
            turn_total = codex_counts(payload.get("turn_token_usage"))
            model = normalize_model(payload.get("model", state["model"]), "codex")
            event = (instant(record.get("timestamp")), model, turn, total, last,
                     state["own"], (response, turn_total, native))
            sessions[sid]["events"].append(event)
        elif kind == "event_msg" and payload.get("type") == "token_count":
            info = payload.get("info")
            if info is None:  # Rate-limit events may have no usage yet.
                continue
            if not isinstance(info, dict) or not state["session"]:
                fail()
            total = codex_counts(info.get("total_token_usage"))
            last_raw = info.get("last_token_usage")
            last = codex_counts(last_raw) if last_raw is not None else None
            if not any(total):
                continue  # Synthetic context-window fills are not spending.
            event = (instant(record.get("timestamp")), state["model"],
                     state["turn"], total, last, state["own"], None)
            sessions[state["session"]]["events"].append(event)

    complete, visiting, responses = {}, set(), {}

    def process(sid):
        if sid in complete:
            return complete[sid]
        if sid in visiting:
            fail()
        visiting.add(sid)
        session = sessions[sid]
        parent = session["parent"]
        covered_turns = {
            event[2] for event in session["events"]
            if event[6] is not None and event[6][2]
            and (not parent or not session["boundary"] or event[5])
        }
        # Some intermediate forks are absent, while the shared root survives.
        # Its observed counters can still verify a child's inherited balance.
        ancestor = parent if parent in sessions else session["root"]
        inherited = set()
        inherited_totals = set()
        if parent:
            if ancestor not in sessions and not session["boundary"] and not covered_turns:
                fail()  # Missing history makes fork baseline unverifiable.
            if ancestor in sessions and ancestor != sid:
                inherited, inherited_totals = process(ancestor)
        signatures, snapshots = set(inherited), set(inherited_totals)
        seen, previous, turn_totals = set(), None, {}
        pending_modern = (0, 0, 0)
        pending_last = None
        legacy_credit = {}
        initial_legacy = None
        own_started = False
        # JSONL order is authoritative. Imported snapshots may retain an old
        # timestamp; sorting those timestamps would reorder counter baselines.
        for timestamp, model, turn, total, last, own, modern in session["events"]:
            # A matching context can appear later in a rollout or another copy.
            # Join by the file owner's session and actual turn, never by proximity.
            effort = session["efforts"].get(turn, "unknown")
            signature = (turn, total, last)
            if ((parent and session["boundary"] and not own)
                    or (modern is not None and not modern[2])):
                if modern is None:
                    previous = total
                    signatures.add(signature)
                    snapshots.add(total)
                continue
            if modern is not None:
                response, turn_total, _ = modern
                response_signature = (sid, turn, last, turn_total, total)
                if response in responses:
                    if responses[response] != response_signature:
                        fail()
                    continue
                responses[response] = response_signature
                delta = difference(turn_total, turn_totals.get(turn, (0, 0, 0)))
                if delta is None:
                    fail()
                turn_totals[turn] = turn_total
                credit = legacy_credit.get(turn, (0, 0, 0))
                if initial_legacy == (turn, last) and difference(delta, credit) is not None:
                    # A first checkpoint may include an earlier, unrecorded
                    # part of this turn, revealed by its first modern final.
                    unaccounted, credit = (0, 0, 0), (0, 0, 0)
                else:
                    unaccounted, credit = consume_counts(delta, credit)
                if initial_legacy == (turn, last):
                    initial_legacy = None
                legacy_credit[turn] = credit
                pending_modern = tuple(a + b for a, b in zip(pending_modern, unaccounted))
                if any(unaccounted):
                    pending_last = (turn, last)
                own_started = own_started or any(delta)
                if session["include"]:
                    add(daily, timestamp, "codex", model,
                        (delta[0] - delta[1], delta[2], delta[1], 0), timezone,
                        effort_totals, effort, effort_daily)
                continue
            # Fork history can be copied with fresh timestamps. Match the
            # ancestor's turn and counters, not its persisted timestamp.
            if not own_started and (signature in inherited or total in inherited_totals):
                previous = total
                signatures.add(signature)
                snapshots.add(total)
                continue
            if signature in seen:
                if previous != total:
                    pending_modern = (0, 0, 0)
                    pending_last = initial_legacy = None
                previous = total  # A restored snapshot rebases later deltas.
                continue
            seen.add(signature)
            initial_checkpoint = previous is None
            checkpoint_changed = initial_checkpoint or total != previous
            bridge_modern = False
            if previous is None:
                if turn_totals:
                    # Modern thread totals can use a different starting
                    # balance. Without a legacy checkpoint only its recorded
                    # last response can be assigned to this legacy turn.
                    if last is None:
                        fail()
                    delta = last
                elif parent:
                    if last is None:
                        fail()
                    baseline = difference(total, last)
                    if baseline is None or (baseline not in inherited_totals and
                                            baseline != (0, 0, 0)):
                        # The first observed fork snapshot may rebroadcast a
                        # missing parent's usage. Establish a conservative
                        # baseline; never guess that inherited last is new.
                        delta = (0, 0, 0)
                        if notices is not None:
                            notices.add("WARNING: Some fork baselines were unavailable; initial snapshots were excluded from totals.")
                    else:
                        delta = last
                else:
                    delta = total
            else:
                delta = difference(total, previous)
                bridge_modern = delta is not None and any(delta)
                if delta is None and total in snapshots:
                    delta = (0, 0, 0)
                elif (last is not None and difference(total, last) in snapshots
                      and difference(total, last) != previous):
                    # Replayed history may restore an older baseline before
                    # a native record resumes from an already-known snapshot.
                    delta = last if total != previous else (0, 0, 0)
                    bridge_modern = False
                if delta is None:
                    if total in snapshots:
                        delta = (0, 0, 0)
                    elif last is not None and (total == last or difference(total, last) in snapshots):
                        delta = last  # A fresh segment or a verifiable rebase.
                    else:
                        fail()  # Do not silently guess an ambiguous rollback.
            if bridge_modern:
                # A gap between legacy checkpoints can include modern-only
                # turns. Remove their already-counted increments, without
                # ever mixing the two formats' cumulative thread balances.
                delta, pending_modern = consume_counts(delta, pending_modern)
            if checkpoint_changed:
                if turn in covered_turns:
                    credit = delta
                    if not bridge_modern:
                        credit = (0, 0, 0) if pending_last == (turn, last) else (last or delta)
                    legacy_credit[turn] = tuple(a + b for a, b in zip(
                        legacy_credit.get(turn, (0, 0, 0)), credit))
                    if initial_checkpoint and any(credit):
                        initial_legacy = (turn, last)
                if not bridge_modern:
                    pending_modern = (0, 0, 0)
                if not any(pending_modern):
                    pending_last = None
            own_started = own_started or any(delta)
            previous = total
            signatures.add(signature)
            snapshots.add(total)
            if session["include"] and turn not in covered_turns:
                add(daily, timestamp, "codex", model,
                    (delta[0] - delta[1], delta[2], delta[1], 0), timezone,
                    effort_totals, effort, effort_daily)
        visiting.remove(sid)
        complete[sid] = signatures, snapshots
        return complete[sid]

    for sid, session in sessions.items():
        if session["include"]:
            process(sid)


# Antigravity appends the effort level to the model name, e.g. "-xhigh".
_EFFORT_SUFFIX = re.compile(
    r"(.+)-(" + "|".join(sorted(EFFORTS - {"unknown"})) + r")\Z", re.ASCII)
ANTIGRAVITY_TRANSCRIPT = Path(".system_generated/logs/transcript.jsonl")


def antigravity_model(value):
    """Split a served model name into an approved model and effort label."""
    if isinstance(value, str):
        match = _EFFORT_SUFFIX.fullmatch(value)
        if match:
            model = normalize_model(match[1], "antigravity")
            if model != "unknown":
                return model, match[2]
    return normalize_model(value, "antigravity"), "unknown"


def collect_antigravity(root, daily, timezone, effort_totals=None, effort_daily=None):
    """Count each Antigravity model call once, from one transcript per conversation.

    Each conversation also keeps transcript_full.jsonl and chunked copies of
    both; those repeat the same calls and are never read. Every usage row is
    one call's own counters, not a running total.
    """
    if not root.is_dir():
        return  # Antigravity is optional; absent data contributes nothing.
    calls = set()
    for conversation in sorted(root.iterdir()):
        path = conversation / ANTIGRAVITY_TRANSCRIPT
        if conversation.is_symlink() or path.is_symlink() or not path.is_file():
            continue
        for record in file_records(path):
            if "input_tokens" not in record:
                continue
            step = record.get("step_index")
            if type(step) is not int or step < 0:
                fail()
            counts = (number(record, "input_tokens"), number(record, "output_tokens"),
                      number(record, "cache_read_tokens"), 0)
            served = record.get("model")
            if served is None and record.get("type") == "CHECKPOINT":
                served = CHECKPOINT
            model, effort = antigravity_model(served)
            # A retried step can hold several distinct calls under one step
            # index, so a repeated row collapses only when every field matches.
            calls.add((conversation.name, step, instant(record.get("created_at")),
                       model, counts, effort))
    for _, _, timestamp, model, counts, effort in sorted(calls, key=lambda call: call[:3]):
        add(daily, timestamp, "antigravity", model, counts, timezone,
            effort_totals, effort, effort_daily)


def merge_claude_history(daily, history):
    """Select one complete snapshot per day; never add overlapping days.

    Keep the larger daily total; ties prefer fresh rows in ``daily``. This
    preserves deleted history without duplicating model reclassifications or
    combining counters from different snapshots. Repeated runs are idempotent.
    """
    validate_claude_archive(history)
    fresh, retained = defaultdict(list), defaultdict(list)
    for key in daily:
        if key[1] == "claude":
            fresh[key[0]].append(key)
    for row in history["daily"]:
        retained[row["date"]].append(row)
    for day, rows in retained.items():
        keys = fresh[day]
        if keys and sum(daily[key]["total"] for key in keys) >= sum(row["total"] for row in rows):
            continue
        for key in keys:
            del daily[key]
        for row in rows:
            daily[(day, "claude", row["model"])] = {key: row[key] for key in COUNTERS}


def archive_from_stats(data):
    validate_stats(data)
    result = {"daily": [
        {key: row[key] for key in ("date", "model") + COUNTERS}
        for row in data["daily"] if row["agent"] == "claude"
    ]}
    validate_claude_archive(result)
    return result


def collect(claude_root, codex_root, timezone, archive_root=None, notices=None,
            claude_history=None, antigravity_root=None):
    daily = defaultdict(empty_counts)
    effort_totals = defaultdict(empty_counts)
    effort_daily = defaultdict(empty_counts)
    account_totals = defaultdict(empty_counts)
    collect_claude(claude_root, daily, timezone, effort_totals, effort_daily, account_totals)
    collect_codex(codex_root, daily, timezone, archive_root, notices, effort_totals, effort_daily)
    if antigravity_root is not None:
        collect_antigravity(antigravity_root, daily, timezone, effort_totals, effort_daily)
    if claude_history is not None:
        merge_claude_history(daily, claude_history)
    rows = [{"date": day, "agent": agent, "model": model, **counts}
            for (day, agent, model), counts in sorted(daily.items())]
    agents, models, grand = {}, {}, empty_counts()
    for row in rows:
        destinations = (agents.setdefault(row["agent"], empty_counts()),
                        models.setdefault(row["model"], empty_counts()), grand)
        for destination in destinations:
            for key in COUNTERS:
                destination[key] += row[key]
    result = {"daily": rows, "effort_totals": [
        {"agent": agent, "effort": effort, **counts}
        for (agent, effort), counts in sorted(effort_totals.items())
    ], "effort_daily": [
        {"date": day, "agent": agent, "effort": effort, **counts}
        for (day, agent, effort), counts in sorted(effort_daily.items())
    ], "account_totals": [
        {"agent": agent, "account": account, **counts}
        for (agent, account), counts in sorted(account_totals.items())
    ], "totals": {
        "agents": [{"agent": key, **value} for key, value in sorted(agents.items())],
        "models": [{"model": key, **value} for key, value in sorted(models.items())],
        "grand": grand,
    }}
    validate_stats(result)
    return result


def write_aggregate(data, output, validator):
    validator(data)  # No unvalidated bytes reach any output file.
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent,
                                         prefix=".stats-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(data, stream, indent=2, allow_nan=False)
            stream.write("\n")
        os.replace(temporary, output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def write_stats(data, output):
    write_aggregate(data, output, validate_stats)


def write_claude_archive(data, output):
    write_aggregate(data, output, validate_claude_archive)


class PrivateParser(argparse.ArgumentParser):
    def error(self, message):
        raise CollectionError("Invalid command arguments.")


def main():
    parser = PrivateParser(description="Collect aggregate token usage without exporting log content.")
    parser.add_argument("--timezone", default="Europe/London", metavar="IANA_ZONE",
                        help="calendar timezone (default: Europe/London)")
    parser.add_argument("--archive-baselines", action="store_true",
                        help="also read archived Codex logs to verify inherited fork baselines")
    args = parser.parse_args()
    timezone = ZoneInfo(args.timezone)
    home = Path.home()
    archives = home / ".codex/archived_sessions" if args.archive_baselines else None
    directory = Path(__file__).resolve().parent
    archive_path, stats_path = directory / "claude_archive.json", directory / "stats.json"
    # Seed from the last validated public snapshot too, so enabling retention
    # does not discard already-collected days that have since left the logs.
    history = defaultdict(empty_counts)
    if stats_path.exists():
        merge_claude_history(history, archive_from_stats(load_stats(stats_path)))
    if archive_path.exists():
        merge_claude_history(history, load_claude_archive(archive_path))
    retained = {"daily": [
        {"date": day, "model": model, **counts}
        for (day, _, model), counts in sorted(history.items())
    ]}
    notices = set()
    data = collect(claude_roots(home), home / ".codex/sessions", timezone,
                   archives, notices, retained, home / ".gemini/antigravity/brain")
    write_claude_archive(archive_from_stats(data), archive_path)
    write_stats(data, stats_path)
    for notice in sorted(notices):
        print(notice, file=sys.stderr)
    # This allowlisted aggregate is the only log-derived terminal output.
    print(json.dumps(data["totals"], indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("Collection interrupted; no private details displayed.", file=sys.stderr)
        sys.exit(130)
    except Exception:
        print("ERROR: Collection failed; private details suppressed. Existing statistics were not replaced.",
              file=sys.stderr)
        sys.exit(1)
