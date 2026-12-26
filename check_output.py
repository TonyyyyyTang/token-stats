#!/usr/bin/env python3
"""Validate the public, aggregate-only token statistics format."""

import json
import re
import sys
from datetime import date
from pathlib import Path


TOKEN_KEYS = ("input", "output", "cache_read", "cache_write")
COUNTERS = TOKEN_KEYS + ("total",)
AGENTS = frozenset(("antigravity", "claude", "codex"))
# Agents whose effort rows must account for every counted token.
FULL_EFFORT_AGENTS = frozenset(("antigravity", "codex"))
# Claude Code accounts, by fixed public label; never a directory name.
ACCOUNTS = frozenset(("personal", "school", "other"))
ACCOUNT_AGENTS = frozenset(("claude",))
EFFORTS = frozenset(("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "unknown"))
MAX_INTEGER = 2**53 - 1  # The display uses JavaScript numbers.
ERROR = "Invalid aggregate statistics."
USAGE_ERROR = "Invalid official usage statistics."
ARCHIVE_ERROR = "Invalid Claude aggregate archive."

# Only recognizable provider identifiers may cross the privacy boundary.
# New model families must be explicitly added; arbitrary log strings become
# "unknown" instead of being copied into a public file.
_CLAUDE_BASE = re.compile(
    r"claude-(?:(?:opus|sonnet|haiku|fable)-[1-9][0-9]?(?:-[0-9]{1,2})?"
    r"|[1-9][0-9]?(?:-[0-9]{1,2})?-(?:opus|sonnet|haiku|fable))\Z", re.ASCII
)
_CODEX_BASE = re.compile(
    r"(?:gpt-[1-9][0-9]?(?:\.[0-9]{1,2})?(?:o)?"
    r"(?:-(?:codex|max|mini|nano|pro|sol|astra|terra|luna|fast|preview|latest|high))*"
    r"|o[134](?:-(?:mini|pro|preview))*|codex-mini-latest"
    # Codex's approval reviewer; its logs do not name the model behind it.
    r"|codex-auto-review)\Z", re.ASCII
)
# Antigravity serves Gemini models under release codenames; only these words
# may appear after the version, so arbitrary log strings stay private.
_GEMINI_BASE = re.compile(
    r"gemini-[1-9][0-9]?(?:\.[0-9]{1,2})?"
    r"(?:-(?:pro|flash|lite|nano|ultra|neon|carbon|hydrogen|tiered|preview|exp|latest))*\Z",
    re.ASCII,
)
# Antigravity compacts a long conversation without logging which model did so.
CHECKPOINT = "checkpoint"
_CLAUDE_VERSION = re.compile(r"(.+)-(\d{8}|latest)\Z", re.ASCII)
_CODEX_VERSION = re.compile(r"(.+)-(\d{4}-\d{2}-\d{2})\Z", re.ASCII)
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}\Z", re.ASCII)


def empty_counts():
    """Return a new zeroed counter object."""
    return dict.fromkeys(COUNTERS, 0)


def normalize_model(value, agent):
    """Return an approved identifier, never an arbitrary input string."""
    if not isinstance(value, str) or not isinstance(agent, str):
        return "unknown"
    if value == "unknown":
        return value
    if agent == "claude":
        base, version = _CLAUDE_BASE, _CLAUDE_VERSION
    elif agent == "codex":
        base, version = _CODEX_BASE, _CODEX_VERSION
    elif agent == "antigravity":
        if len(value) > 100:
            return "unknown"
        if (value == CHECKPOINT or _GEMINI_BASE.fullmatch(value)
                or _CLAUDE_BASE.fullmatch(value)):
            return value
        return "unknown"
    else:
        return "unknown"
    if len(value) > 100:
        return "unknown"
    if base.fullmatch(value):
        return value
    match = version.fullmatch(value)
    if match and base.fullmatch(match[1]):
        suffix = match[2]
        if suffix == "latest":
            return value
        try:
            date.fromisoformat(
                suffix if "-" in suffix else
                f"{suffix[:4]}-{suffix[4:6]}-{suffix[6:]}"
            )
        except ValueError:
            return "unknown"
        return value
    return "unknown"


def normalize_effort(value):
    """Never copy arbitrary source strings into the public effort labels."""
    return value if type(value) is str and value in EFFORTS else "unknown"


def _fail():
    raise ValueError(ERROR)


def _keys(value, expected):
    if type(value) is not dict or set(value) != set(expected):
        _fail()


def _counts(value):
    for key in COUNTERS:
        number = value[key]
        if type(number) is not int or not 0 <= number <= MAX_INTEGER:
            _fail()
    if value["total"] != sum(value[key] for key in TOKEN_KEYS):
        _fail()


def _model(value, agent=None):
    if type(value) is not str:
        _fail()
    agents = (agent,) if agent is not None else AGENTS
    if not any(normalize_model(value, candidate) == value for candidate in agents):
        _fail()


def _add(destination, row):
    for key in COUNTERS:
        destination[key] += row[key]


def validate_stats(data):
    """Enforce the allowlist and independently recompute all supplied totals.

    All validation errors use fixed text so rejected input never reaches the
    terminal. No input string is incorporated into an exception message.
    """
    if type(data) is not dict:
        _fail()
    _keys(data, ("daily", "totals") + tuple(
        key for key in ("effort_totals", "effort_daily", "account_totals") if key in data))
    _keys(data["totals"], ("agents", "models", "grand"))
    if type(data["daily"]) is not list:
        _fail()

    agents, models, grand, seen = {}, {}, empty_counts(), set()
    daily_agents = {}
    for row in data["daily"]:
        _keys(row, ("date", "agent", "model") + COUNTERS)
        _counts(row)
        day = row["date"]
        if type(day) is not str or not _DATE.fullmatch(day):
            _fail()
        try:
            date.fromisoformat(day)
        except ValueError:
            _fail()
        agent, model = row["agent"], row["model"]
        if type(agent) is not str or agent not in AGENTS:
            _fail()
        _model(model, agent)
        group = (day, agent, model)
        if group in seen:
            _fail()
        seen.add(group)
        _add(agents.setdefault(agent, empty_counts()), row)
        _add(daily_agents.setdefault((day, agent), empty_counts()), row)
        _add(models.setdefault(model, empty_counts()), row)
        _add(grand, row)

    for name, identifier, expected in (
        ("agents", "agent", agents), ("models", "model", models)
    ):
        rows = data["totals"][name]
        if type(rows) is not list:
            _fail()
        actual = {}
        for row in rows:
            _keys(row, (identifier,) + COUNTERS)
            _counts(row)
            label = row[identifier]
            if identifier == "agent":
                if type(label) is not str or label not in AGENTS:
                    _fail()
            else:
                _model(label)
            if label in actual:
                _fail()
            actual[label] = {key: row[key] for key in COUNTERS}
        if actual != expected:
            _fail()

    _keys(data["totals"]["grand"], COUNTERS)
    _counts(data["totals"]["grand"])
    if data["totals"]["grand"] != grand:
        _fail()

    # Effort covers surviving logs only. Claude's retained daily archive can
    # make its overall model totals larger than its current effort breakdown.
    if "effort_totals" in data:
        if type(data["effort_totals"]) is not list:
            _fail()
        effort_agents, effort_totals = {}, {}
        for row in data["effort_totals"]:
            _keys(row, ("agent", "effort") + COUNTERS)
            _counts(row)
            agent, effort = row["agent"], row["effort"]
            if type(agent) is not str or agent not in agents:
                _fail()
            if type(effort) is not str or effort not in EFFORTS:
                _fail()
            group = (agent, effort)
            if group in effort_totals:
                _fail()
            effort_totals[group] = {key: row[key] for key in COUNTERS}
            _add(effort_agents.setdefault(agent, empty_counts()), row)
        for agent, counts in effort_agents.items():
            if counts["total"] > agents[agent]["total"]:
                _fail()
            if agent in FULL_EFFORT_AGENTS and counts != agents[agent]:
                _fail()

    if "effort_daily" in data:
        if "effort_totals" not in data or type(data["effort_daily"]) is not list:
            _fail()
        actual, effort_days, seen = {}, {}, set()
        for row in data["effort_daily"]:
            _keys(row, ("date", "agent", "effort") + COUNTERS)
            _counts(row)
            day, agent, effort = row["date"], row["agent"], row["effort"]
            if type(day) is not str or not _DATE.fullmatch(day):
                _fail()
            try:
                date.fromisoformat(day)
            except ValueError:
                _fail()
            if type(agent) is not str or agent not in AGENTS:
                _fail()
            if type(effort) is not str or effort not in EFFORTS:
                _fail()
            group = (day, agent, effort)
            if group in seen or (day, agent) not in daily_agents:
                _fail()
            seen.add(group)
            _add(actual.setdefault((agent, effort), empty_counts()), row)
            _add(effort_days.setdefault((day, agent), empty_counts()), row)
        if actual != effort_totals:
            _fail()
        for group, counts in daily_agents.items():
            effort_counts = effort_days.get(group, empty_counts())
            if effort_counts["total"] > counts["total"]:
                _fail()
            if group[1] in FULL_EFFORT_AGENTS and effort_counts != counts:
                _fail()

    # Accounts split the same surviving, deduplicated Claude records that the
    # effort rows count, so both breakdowns must reconcile exactly.
    if "account_totals" in data:
        if "effort_totals" not in data or type(data["account_totals"]) is not list:
            _fail()
        account_agents, seen = {}, set()
        for row in data["account_totals"]:
            _keys(row, ("agent", "account") + COUNTERS)
            _counts(row)
            agent, account = row["agent"], row["account"]
            if type(agent) is not str or agent not in ACCOUNT_AGENTS:
                _fail()
            if type(account) is not str or account not in ACCOUNTS:
                _fail()
            if (agent, account) in seen or row["total"] == 0:
                _fail()
            seen.add((agent, account))
            _add(account_agents.setdefault(agent, empty_counts()), row)
        for agent in ACCOUNT_AGENTS:
            if account_agents.get(agent, empty_counts()) != effort_agents.get(agent, empty_counts()):
                _fail()


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            _fail()
        result[key] = value
    return result


def _reject_constant(_value):
    _fail()


def load_stats(path="stats.json"):
    """Load JSON without ambiguous keys or non-finite constants, and validate."""
    try:
        with open(path, encoding="utf-8") as source:
            data = json.load(
                source, object_pairs_hook=_unique_object,
                parse_constant=_reject_constant,
            )
        validate_stats(data)
        return data
    except Exception:
        raise ValueError(ERROR) from None


def validate_claude_archive(data):
    """Validate retained daily model aggregates; no log identities or text."""
    try:
        _keys(data, ("daily",))
        if type(data["daily"]) is not list:
            _fail()
        seen = set()
        for row in data["daily"]:
            _keys(row, ("date", "model") + COUNTERS)
            _counts(row)
            day, model = row["date"], row["model"]
            if type(day) is not str or not _DATE.fullmatch(day):
                _fail()
            date.fromisoformat(day)
            _model(model, "claude")
            group = (day, model)
            if group in seen:
                _fail()
            seen.add(group)
    except Exception:
        raise ValueError(ARCHIVE_ERROR) from None


def load_claude_archive(path="claude_archive.json"):
    try:
        with open(path, encoding="utf-8") as source:
            data = json.load(source, object_pairs_hook=_unique_object,
                             parse_constant=_reject_constant)
        validate_claude_archive(data)
        return data
    except Exception:
        raise ValueError(ARCHIVE_ERROR) from None


def validate_usage(data):
    """Allow only official lifetime/peak counts and unique daily buckets."""
    try:
        _keys(data, ("lifetimeTokens", "peakDailyTokens", "dailyUsageBuckets"))
        for key in ("lifetimeTokens", "peakDailyTokens"):
            value = data[key]
            if type(value) is not int or not 0 <= value <= MAX_INTEGER:
                _fail()
        if type(data["dailyUsageBuckets"]) is not list:
            _fail()
        seen = set()
        for bucket in data["dailyUsageBuckets"]:
            _keys(bucket, ("startDate", "tokens"))
            day, tokens = bucket["startDate"], bucket["tokens"]
            if type(day) is not str or not _DATE.fullmatch(day):
                _fail()
            date.fromisoformat(day)
            if day in seen or type(tokens) is not int or not 0 <= tokens <= MAX_INTEGER:
                _fail()
            seen.add(day)
    except Exception:
        raise ValueError(USAGE_ERROR) from None


def load_usage(path="codex_usage.json"):
    """Load strict aggregate JSON without echoing rejected data or paths."""
    try:
        with open(path, encoding="utf-8") as source:
            data = json.load(
                source, object_pairs_hook=_unique_object,
                parse_constant=_reject_constant,
            )
        validate_usage(data)
        return data
    except Exception:
        raise ValueError(USAGE_ERROR) from None


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv in (["-h"], ["--help"]):
        print("Usage: python3 check_output.py [stats.json]")
        return 0
    if len(argv) > 1 or (argv and argv[0].startswith("-")):
        print("ERROR: Expected one aggregate statistics file.", file=sys.stderr)
        return 1
    try:
        stats_path = Path(argv[0] if argv else "stats.json")
        load_stats(stats_path)
    except Exception:
        print("ERROR: Aggregate statistics failed privacy or integrity validation.",
              file=sys.stderr)
        return 1
    try:
        load_usage(stats_path.with_name("codex_usage.json"))
    except Exception:
        print("ERROR: Official usage statistics failed privacy validation.", file=sys.stderr)
        return 1
    try:
        archive_path = stats_path.with_name("claude_archive.json")
        if archive_path.exists():
            load_claude_archive(archive_path)
    except Exception:
        print("ERROR: Claude aggregate archive failed privacy validation.", file=sys.stderr)
        return 1
    print("Local and official statistics passed privacy and integrity validation.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("Validation interrupted.", file=sys.stderr)
        sys.exit(130)
    except Exception:
        print("ERROR: Aggregate statistics validation failed.", file=sys.stderr)
        sys.exit(1)
