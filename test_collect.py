#!/usr/bin/env python3
"""Synthetic accounting and privacy regressions; never read personal logs."""

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

import collect
from check_output import (
    load_claude_archive, load_stats, validate_claude_archive, validate_stats,
)


def metadata(session, parent=None):
    payload = {"id": session}
    if parent:
        payload["forked_from_id"] = parent
    return {"type": "session_meta", "payload": payload}


def context(turn, model="gpt-6-sol", effort=None):
    payload = {"turn_id": turn, "model": model}
    if effort is not None:
        payload["effort"] = effort
    return {"type": "turn_context", "payload": payload}


def settings(session):
    return {"type": "event_msg", "payload": {
        "type": "thread_settings_applied", "thread_id": session,
    }}


def usage(total, last, second, timestamp=None):
    def counts(value):
        return {
            "input_tokens": value, "cached_input_tokens": value // 2,
            "output_tokens": value // 10, "reasoning_output_tokens": value // 20,
            "total_tokens": value + value // 10,
        }

    return {
        "type": "event_msg",
        "timestamp": timestamp or f"2026-01-01T00:00:{second:02d}Z",
        "payload": {"type": "token_count", "info": {
            "total_token_usage": counts(total), "last_token_usage": counts(last),
        }},
    }


def modern(session, turn, response, amount, turn_total, thread_total, second):
    def counts(value):
        return {"input_tokens": value, "cached_input_tokens": value // 2,
                "output_tokens": value // 10, "reasoning_output_tokens": value // 20,
                "total_tokens": value + value // 10}

    return {"type": "token_usage_record", "timestamp": f"2026-01-01T00:00:{second:02d}Z",
            "payload": {"thread_id": session, "turn_id": turn, "response_id": response,
                        "usage": counts(amount), "turn_token_usage": counts(turn_total),
                        "thread_token_usage": counts(thread_total)}}


def claude(message="message", request="request", model="claude-opus-4-6", amount=10,
           effort=None):
    result = {
        "type": "assistant", "timestamp": "2026-07-01T23:30:00Z",
        "message": {"role": "assistant", "model": model, "usage": {
            "input_tokens": amount, "output_tokens": 2,
            "cache_read_input_tokens": 3, "cache_creation_input_tokens": 4,
        }},
    }
    if message:
        result["message"]["id"] = message
    if request:
        result["requestId"] = request
    if effort is not None:
        result["effort"] = effort
    return result


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.claude_root = self.root / "claude"
        self.codex_root = self.root / "codex"
        self.claude_root.mkdir()
        self.codex_root.mkdir()
        self.timezone = ZoneInfo("Europe/London")

    def write(self, root, name, records):
        (root / name).write_text(
            "".join(json.dumps(record) + "\n" for record in records), encoding="utf-8",
        )

    def result(self, **kwargs):
        return collect.collect(self.claude_root, self.codex_root, self.timezone, **kwargs)

    def effort_totals(self, data):
        return {(row["agent"], row["effort"]): row["total"]
                for row in data.get("effort_totals", [])}

    def codex_total(self, files):
        for name, records in files.items():
            self.write(self.codex_root, name, records)
        return self.result()["totals"]["grand"]["total"]

    def test_claude_duplicate_partial_records_and_summer_midnight(self):
        self.write(self.claude_root, "first.jsonl", [claude(amount=5)])
        self.write(self.claude_root, "resumed.jsonl", [claude(amount=10)])
        result = self.result()
        self.assertEqual(result["totals"]["grand"], {
            "input": 10, "output": 2, "cache_read": 3, "cache_write": 4, "total": 19,
        })
        self.assertEqual(result["daily"][0]["date"], "2026-07-02")

    def test_claude_alias_bridge_recovers_model(self):
        self.write(self.claude_root, "aliases.jsonl", [
            claude(request=None, model="unknown"), claude(message=None),
            claude(model="unknown"),
        ])
        result = self.result()
        self.assertEqual(result["totals"]["grand"]["total"], 19)
        self.assertEqual(result["daily"][0]["model"], "claude-opus-4-6")

    def test_claude_cache_write_breakdown_is_not_added_twice(self):
        record = claude()
        record["message"]["usage"]["cache_creation"] = {
            "ephemeral_5m_input_tokens": 1, "ephemeral_1h_input_tokens": 3,
        }
        self.write(self.claude_root, "usage.jsonl", [record])
        self.assertEqual(self.result()["totals"]["grand"]["cache_write"], 4)
        del record["message"]["usage"]["cache_creation_input_tokens"]
        self.write(self.claude_root, "usage.jsonl", [record])
        self.assertEqual(self.result()["totals"]["grand"]["cache_write"], 4)

    def second_account(self):
        root = self.root / "claude-uni"
        root.mkdir()
        return root

    def test_claude_second_account_is_added_to_claude_totals(self):
        school = self.second_account()
        self.write(self.claude_root, "personal.jsonl", [claude()])
        self.write(school, "school.jsonl", [claude("school", "school-request", amount=20)])
        result = collect.collect([("personal", self.claude_root), ("school", school)],
                                 self.codex_root, self.timezone)
        self.assertEqual(result["totals"]["agents"], [{
            "agent": "claude", "input": 30, "output": 4, "cache_read": 6,
            "cache_write": 8, "total": 48,
        }])
        self.assertEqual(len(result["daily"]), 1)
        self.assertEqual(result["account_totals"], [
            {"agent": "claude", "account": "personal", "input": 10, "output": 2,
             "cache_read": 3, "cache_write": 4, "total": 19},
            {"agent": "claude", "account": "school", "input": 20, "output": 2,
             "cache_read": 3, "cache_write": 4, "total": 29},
        ])

    def test_claude_message_copied_between_accounts_counts_once(self):
        school = self.second_account()
        self.write(self.claude_root, "personal.jsonl", [claude(amount=5)])
        # A copy may keep only one of the two identities and a later counter.
        self.write(school, "copied.jsonl", [claude(request=None, amount=10, effort="high")])
        result = collect.collect([("personal", self.claude_root), ("school", school)],
                                 self.codex_root, self.timezone)
        self.assertEqual(result["totals"]["grand"]["total"], 19)
        self.assertEqual(self.effort_totals(result), {("claude", "high"): 19})
        # The copy stays with the account whose root was read first.
        self.assertEqual([(row["account"], row["total"]) for row in result["account_totals"]],
                         [("personal", 19)])

    def test_claude_archive_retains_both_accounts(self):
        school = self.second_account()
        self.write(self.claude_root, "personal.jsonl", [claude()])
        self.write(school, "school.jsonl", [claude("school", "school-request")])
        roots = [("personal", self.claude_root), ("school", school)]
        original = collect.collect(roots, self.codex_root, self.timezone)
        archive = collect.archive_from_stats(original)
        self.assertEqual(original["totals"]["grand"]["total"], 38)
        merged = collect.collect(roots, self.codex_root, self.timezone, claude_history=archive)
        self.assertEqual(merged, original)  # Re-running never adds the archive again.
        (school / "school.jsonl").unlink()
        retained = collect.collect(roots, self.codex_root, self.timezone, claude_history=archive)
        self.assertEqual(retained["totals"]["grand"]["total"], 38)
        # Retained history has no account; the split covers surviving logs only.
        self.assertEqual([(row["account"], row["total"]) for row in retained["account_totals"]],
                         [("personal", 19)])

    def test_claude_roots_finds_extra_config_directories_safely(self):
        home = self.root / "home"
        default = home / ".claude/projects"
        school = home / ".claude-uni/projects"
        for path in (default, school, home / ".claude-empty"):
            path.mkdir(parents=True)
        (home / ".claude.json").write_text("{}", encoding="utf-8")
        (home / ".claude-file").write_text("", encoding="utf-8")
        (home / ".claude-alias").symlink_to(home / ".claude-uni")
        (home / ".claude-same").mkdir()
        (home / ".claude-same/projects").symlink_to(default)
        (home / ".claude-work/projects").mkdir(parents=True)
        self.assertEqual(collect.claude_roots(home), [
            ("personal", default), ("school", school), ("other", home / ".claude-work/projects"),
        ])

    def test_claude_roots_keeps_requiring_the_default_root(self):
        home = self.root / "home"
        (home / ".claude-uni/projects").mkdir(parents=True)
        roots = collect.claude_roots(home)
        self.assertEqual(roots[0], ("personal", home / ".claude/projects"))
        with self.assertRaises(collect.CollectionError):
            collect.collect(roots, self.codex_root, self.timezone)

    def test_claude_account_labels_are_an_allowlist(self):
        with self.assertRaises(collect.CollectionError):
            collect.collect([("uni", self.claude_root)], self.codex_root, self.timezone)

    def test_account_totals_must_reconcile_with_live_claude_counters(self):
        school = self.second_account()
        self.write(self.claude_root, "personal.jsonl", [claude()])
        self.write(school, "school.jsonl", [claude("school", "school-request")])
        good = collect.collect([("personal", self.claude_root), ("school", school)],
                               self.codex_root, self.timezone)
        validate_stats(good)
        mutations = [
            lambda data: data["account_totals"][1].update(account="uni"),
            lambda data: data["account_totals"][1].update(agent="codex"),
            lambda data: data["account_totals"][1].update(path="private"),
            lambda data: data["account_totals"].append(dict(data["account_totals"][0])),
            lambda data: data["account_totals"].pop(),
            lambda data: data["account_totals"][0].update(input=11, total=20),
            lambda data: data.pop("effort_totals") and data.pop("effort_daily"),
        ]
        for mutate in mutations:
            data = copy.deepcopy(good)
            mutate(data)
            with self.assertRaises(ValueError):
                validate_stats(data)
        older = copy.deepcopy(good)
        del older["account_totals"]
        validate_stats(older)  # Files written before accounts were split stay valid.

    def test_claude_missing_identity_fails(self):
        self.write(self.claude_root, "missing.jsonl", [claude(message=None, request=None)])
        with self.assertRaises(collect.CollectionError):
            self.result()

    def test_codex_repeated_cumulative_snapshot(self):
        total = self.codex_total({"session.jsonl": [
            metadata("root"), context("turn"), usage(100, 100, 1),
            usage(100, 100, 2), usage(150, 50, 3),
        ]})
        self.assertEqual(total, 165)
        counts = self.result()["totals"]["grand"]
        self.assertEqual((counts["input"], counts["cache_read"], counts["output"]),
                         (75, 75, 15))

    def test_overlapping_formats_count_each_response_once(self):
        second_response = modern("root", "new", "response-b", 50, 150, 150, 5)
        total = self.codex_total({"overlap.jsonl": [
            metadata("root"), context("new"), usage(100, 100, 1),
            modern("root", "new", "response-a", 100, 100, 100, 2),
            usage(100, 100, 3), usage(150, 50, 4), second_response,
            copy.deepcopy(second_response), usage(150, 50, 6),
            context("old"), usage(180, 30, 7),
        ]})
        # Two modern responses (110 + 55), plus one legacy response (33).
        self.assertEqual(total, 198)
        self.assertEqual(self.result()["totals"]["grand"], {
            "input": 90, "cache_read": 90, "output": 18, "cache_write": 0, "total": 198,
        })

    def test_modern_turn_final_keeps_missing_earlier_response_usage(self):
        total = self.codex_total({"partial.jsonl": [
            metadata("root"), context("new"),
            modern("root", "new", "last-response", 50, 150, 1150, 1),
            context("old"), usage(1180, 30, 2),
        ]})
        self.assertEqual(total, 198)

    def test_modern_only_turn_bridges_independent_cumulative_baselines(self):
        total = self.codex_total({"transition.jsonl": [
            metadata("root"), context("old-before"), usage(100, 100, 1),
            context("new"), modern("root", "new", "response", 30, 30, 30, 2),
            context("old-after"), usage(160, 30, 3),
        ]})
        self.assertEqual(total, 176)

    def test_modern_checkpoint_does_not_hide_multiple_legacy_responses(self):
        total = self.codex_total({"gap.jsonl": [
            metadata("root"), context("old-before"), usage(100, 100, 1),
            context("new"), modern("root", "new", "response", 30, 30, 30, 2),
            context("old-after"), usage(200, 20, 3),
        ]})
        self.assertEqual(total, 220)

    def test_legacy_checkpoint_can_only_acknowledge_a_modern_turn(self):
        total = self.codex_total({"checkpoint.jsonl": [
            metadata("root"), context("old-before"), usage(100, 100, 1),
            context("new"), modern("root", "new", "response", 30, 30, 30, 2),
            context("old-after"), usage(130, 30, 3), usage(160, 30, 4),
        ]})
        self.assertEqual(total, 176)

    def test_equal_responses_in_every_format_order(self):
        from itertools import combinations
        for modern_positions in combinations(range(4), 2):
            with self.subTest(order=modern_positions):
                modern_records = iter([
                    modern("root", "new", "a", 30, 30, 30, 2),
                    modern("root", "new", "b", 30, 60, 60, 3),
                ])
                legacy_records = iter([usage(130, 30, 2), usage(160, 30, 3)])
                interleaved = [next(modern_records if i in modern_positions else legacy_records) for i in range(4)]
                total = self.codex_total({"interleaved.jsonl": [
                    metadata("root"), context("old-before"), usage(100, 100, 1), context("new"),
                    *interleaved, context("old-after"), usage(190, 30, 4),
                ]})
                self.assertEqual(total, 209)

    def test_partial_legacy_checkpoint_keeps_unacknowledged_modern_usage(self):
        total = self.codex_total({"partial-checkpoint.jsonl": [
            metadata("root"), context("old-before"), usage(100, 100, 1), context("new"),
            modern("root", "new", "a", 30, 30, 30, 2),
            modern("root", "new", "b", 30, 60, 60, 3),
            usage(130, 30, 4), context("old-after"), usage(190, 30, 5),
        ]})
        self.assertEqual(total, 209)

    def test_initial_legacy_checkpoint_matches_partial_modern_turn(self):
        total = self.codex_total({"partial-overlap.jsonl": [
            metadata("root"), context("new"), usage(1150, 50, 1),
            modern("root", "new", "response", 50, 150, 150, 2),
            context("old-after"), usage(1180, 30, 3),
        ]})
        self.assertEqual(total, 198)

    def test_copied_parent_metadata_does_not_replace_child_owner(self):
        parent_response = modern("parent", "parent-turn", "parent-response", 100, 100, 100, 1)
        total = self.codex_total({
            "parent.jsonl": [metadata("parent"), context("parent-turn"), parent_response, usage(100, 100, 2)],
            "child.jsonl": [metadata("child", "parent"), metadata("parent"), context("parent-turn"),
                            copy.deepcopy(parent_response), usage(100, 100, 3), settings("child"),
                            context("child-turn", "gpt-6-astra"), usage(130, 30, 4),
                            modern("child", "child-turn", "child-response", 30, 30, 130, 5)],
        })
        self.assertEqual(total, 143)
        self.assertEqual({r["model"]: r["total"] for r in self.result()["daily"]},
                         {"gpt-6-sol": 110, "gpt-6-astra": 33})

    def test_copied_parent_metadata_legacy_only_keeps_boundary(self):
        total = self.codex_total({
            "parent.jsonl": [metadata("parent"), context("parent"), usage(100, 100, 1)],
            "child.jsonl": [metadata("child", "parent"), metadata("parent"), context("parent"),
                            usage(100, 100, 2), settings("child"), context("child"), usage(130, 30, 3)],
        })
        self.assertEqual(total, 143)

    def test_modern_response_duplicate_across_files_counts_once(self):
        records = [metadata("root"), context("turn"), modern("root", "turn", "response", 100, 100, 100, 1)]
        self.assertEqual(self.codex_total({"first.jsonl": records, "copy.jsonl": copy.deepcopy(records)}), 110)

    def test_conflicting_response_duplicate_fails_safely(self):
        self.write(self.codex_root, "conflict.jsonl", [
            metadata("root"), context("turn"), modern("root", "turn", "response", 100, 100, 100, 1),
            modern("root", "turn", "response", 120, 120, 120, 2),
        ])
        with self.assertRaises(collect.CollectionError):
            self.result()

    def test_codex_restamped_forks_keep_independent_sibling_usage(self):
        files = {"parent.jsonl": [
            metadata("parent"), context("parent-turn"), usage(100, 100, 1), usage(150, 50, 2),
        ]}
        for child in ("first", "second"):
            files[child + ".jsonl"] = [
                metadata(child, "parent"), context("parent-turn"),
                usage(100, 100, 3), usage(150, 50, 4),
                settings(child), context(child), usage(180, 30, 5),
            ]
        self.assertEqual(self.codex_total(files), 231)

    def test_codex_fork_without_copied_prefix_uses_verified_parent_baseline(self):
        total = self.codex_total({
            "parent.jsonl": [metadata("parent"), context("parent"), usage(150, 150, 1)],
            "child.jsonl": [metadata("child", "parent"), context("child"), usage(180, 30, 2)],
        })
        self.assertEqual(total, 198)

    def test_codex_log_order_survives_clock_moving_backwards(self):
        total = self.codex_total({"session.jsonl": [
            metadata("root"), context("turn"), usage(100, 100, 10), usage(150, 50, 5),
        ]})
        self.assertEqual(total, 165)

    def test_codex_shared_root_baseline_uses_stream_order(self):
        child_metadata = metadata("child", "missing-parent")
        child_metadata["payload"]["session_id"] = "root"
        total = self.codex_total({
            "root.jsonl": [metadata("root"), context("root"), usage(150, 150, 1)],
            "child.jsonl": [child_metadata, settings("child"), context("child"),
                            usage(180, 30, 5), usage(200, 20, 3)],
        })
        self.assertEqual(total, 220)

    def test_codex_unverifiable_fork_excludes_initial_snapshot_with_notice(self):
        self.write(self.codex_root, "child.jsonl", [
            metadata("child", "missing"), settings("child"), context("child"),
            usage(100, 30, 1), usage(150, 50, 2),
        ])
        notices = set()
        result = collect.collect(self.claude_root, self.codex_root, self.timezone, notices=notices)
        self.assertEqual(result["totals"]["grand"]["total"], 55)
        self.assertEqual(notices, {
            "WARNING: Some fork baselines were unavailable; initial snapshots were excluded from totals."
        })

    def test_codex_missing_parent_without_own_boundary_fails(self):
        self.write(self.codex_root, "child.jsonl", [
            metadata("child", "missing"), context("child"), usage(150, 50, 1),
        ])
        with self.assertRaises(collect.CollectionError):
            self.result()

    def test_codex_initial_inherited_snapshot_under_child_turn_adds_nothing(self):
        self.write(self.codex_root, "parent.jsonl", [
            metadata("parent"), context("parent"), usage(150, 150, 1),
        ])
        self.write(self.codex_root, "child.jsonl", [
            metadata("child", "parent"), settings("child"), context("child"),
            usage(150, 150, 2), usage(180, 30, 3),
        ])
        notices = set()
        result = collect.collect(self.claude_root, self.codex_root, self.timezone, notices=notices)
        self.assertEqual(result["totals"]["grand"]["total"], 198)
        self.assertEqual(notices, set())

    def test_codex_missing_parent_with_prefix_and_own_settings(self):
        total = self.codex_total({"child.jsonl": [
            metadata("child", "missing"), context("parent"),
            usage(100, 100, 1), usage(150, 50, 2), settings("child"),
            context("child"), usage(180, 30, 3),
        ]})
        self.assertEqual(total, 33)

    def test_archive_baselines_do_not_add_archive_only_usage(self):
        archive_root = self.root / "archive"
        archive_root.mkdir()
        self.write(archive_root, "parent.jsonl", [
            metadata("parent"), context("parent"), usage(150, 150, 1),
        ])
        self.write(archive_root, "unrelated.jsonl", [
            metadata("unrelated"), context("unrelated"), usage(500, 500, 1),
        ])
        self.write(self.codex_root, "child.jsonl", [
            metadata("child", "parent"), settings("child"), context("child"), usage(180, 30, 2),
        ])
        result = collect.collect(self.claude_root, self.codex_root, self.timezone, archive_root)
        self.assertEqual(result["totals"]["grand"]["total"], 33)
        self.assertEqual(len(result["daily"]), 1)

    def test_codex_rollback_then_new_usage(self):
        total = self.codex_total({"session.jsonl": [
            metadata("root"), context("turn"), usage(100, 100, 1),
            usage(150, 50, 2), usage(100, 100, 3), usage(130, 30, 4),
        ]})
        self.assertEqual(total, 198)

    def test_codex_rollback_under_new_turn_does_not_recount_snapshot(self):
        total = self.codex_total({"session.jsonl": [
            metadata("root"), context("first"), usage(100, 100, 1),
            usage(150, 50, 2), usage(200, 50, 3), context("second"),
            usage(150, 50, 4), usage(180, 30, 5),
        ]})
        self.assertEqual(total, 253)

    def test_codex_replay_then_resume_does_not_recount_gap(self):
        total = self.codex_total({"session.jsonl": [
            metadata("root"), context("first"), usage(100, 100, 1),
            context("second"), usage(200, 100, 2), context("first"),
            usage(100, 100, 3), context("third"), usage(220, 20, 4),
        ]})
        self.assertEqual(total, 242)

    def test_codex_reset_counts_new_segment(self):
        total = self.codex_total({"session.jsonl": [
            metadata("root"), context("first"), usage(100, 100, 1), usage(150, 50, 2),
            context("second"), usage(30, 30, 3), usage(50, 20, 4),
        ]})
        self.assertEqual(total, 220)

    def test_model_switch_and_winter_midnight(self):
        self.write(self.codex_root, "session.jsonl", [
            metadata("root"), context("first"),
            usage(100, 100, 1, "2026-01-01T23:30:00Z"),
            context("second", "gpt-6-astra"),
            usage(150, 50, 2, "2026-01-02T00:30:00Z"),
        ])
        rows = self.result()["daily"]
        self.assertEqual([(row["date"], row["model"], row["total"]) for row in rows], [
            ("2026-01-01", "gpt-6-sol", 110), ("2026-01-02", "gpt-6-astra", 55),
        ])

    def test_claude_archive_overlap_is_idempotent_and_deleted_day_survives(self):
        self.write(self.claude_root, "usage.jsonl", [claude(effort="high")])
        original = self.result()
        archive = collect.archive_from_stats(original)
        merged = self.result(claude_history=archive)
        self.assertEqual(merged["daily"], original["daily"])
        self.assertEqual(merged["totals"]["grand"]["total"], 19)
        self.assertEqual(collect.archive_from_stats(merged), archive)
        self.assertEqual(self.result(claude_history=collect.archive_from_stats(merged)), merged)

        (self.claude_root / "usage.jsonl").unlink()
        retained = self.result(claude_history=archive)
        self.assertEqual(retained["daily"], original["daily"])
        self.assertEqual(retained["totals"]["grand"]["total"], 19)
        # Effort describes current logs; deleted history has no stored effort.
        self.assertEqual(sum(self.effort_totals(retained).values()), 0)
        self.assertEqual(self.result(claude_history=collect.archive_from_stats(retained)), retained)

    def test_claude_archive_retains_complete_larger_day_when_live_logs_are_partial(self):
        self.write(self.claude_root, "usage.jsonl", [claude(amount=20)])
        archive = collect.archive_from_stats(self.result())
        partial = claude(amount=10)
        partial["message"]["usage"]["output_tokens"] = 8
        self.write(self.claude_root, "usage.jsonl", [partial])
        result = self.result(claude_history=archive)
        self.assertEqual(result["totals"]["grand"], {
            "input": 20, "output": 2, "cache_read": 3, "cache_write": 4, "total": 29,
        })
        self.assertEqual(len(result["daily"]), 1)
        # Effort counts remain from current logs, whose counter mix may differ
        # from the retained whole-day snapshot without exceeding its total.
        self.assertEqual(self.effort_totals(result), {("claude", "unknown"): 25})

    def test_claude_archive_larger_fresh_snapshot_preserves_new_days_and_models(self):
        self.write(self.claude_root, "usage.jsonl", [claude()])
        archive = collect.archive_from_stats(self.result())
        new_model = claude("new-model", "new-request", model="claude-sonnet-4-6", amount=20)
        new_day = claude("new-day", "new-day-request")
        new_day["timestamp"] = "2026-07-02T23:30:00Z"
        self.write(self.claude_root, "usage.jsonl", [claude(), new_model, new_day])
        result = self.result(claude_history=archive)
        self.assertEqual({(r["date"], r["model"]): r["total"] for r in result["daily"]}, {
            ("2026-07-02", "claude-opus-4-6"): 19,
            ("2026-07-02", "claude-sonnet-4-6"): 29,
            ("2026-07-03", "claude-opus-4-6"): 19,
        })
        self.assertEqual(result["totals"]["grand"]["total"], 67)

    def test_claude_archive_equal_day_replaces_unknown_model_without_double_counting(self):
        self.write(self.claude_root, "usage.jsonl", [claude(model="unknown")])
        archive = collect.archive_from_stats(self.result())
        self.write(self.claude_root, "usage.jsonl", [claude()])
        result = self.result(claude_history=archive)
        self.assertEqual([(row["model"], row["total"]) for row in result["daily"]],
                         [("claude-opus-4-6", 19)])
        self.assertEqual(result["totals"]["grand"]["total"], 19)
        self.assertEqual(collect.archive_from_stats(result)["daily"][0]["model"],
                         "claude-opus-4-6")

    def test_claude_archive_counter_shift_uses_one_coherent_snapshot(self):
        self.write(self.claude_root, "usage.jsonl", [claude(amount=20)])
        archive = collect.archive_from_stats(self.result())
        fresh = claude(amount=10)
        fresh["message"]["usage"]["output_tokens"] = 12
        self.write(self.claude_root, "usage.jsonl", [fresh])
        result = self.result(claude_history=archive)
        # Both snapshots total 29. Per-counter maxima would fabricate 39.
        self.assertEqual(result["totals"]["grand"], {
            "input": 10, "output": 12, "cache_read": 3, "cache_write": 4, "total": 29,
        })

    def test_claude_archive_contains_only_claude_daily_model_counts(self):
        self.write(self.claude_root, "usage.jsonl", [claude(effort="high")])
        self.write(self.codex_root, "usage.jsonl", [
            metadata("root"), context("turn", effort="ultra"), usage(100, 100, 1),
        ])
        archive = collect.archive_from_stats(self.result())
        self.assertEqual(set(archive), {"daily"})
        self.assertEqual(len(archive["daily"]), 1)
        self.assertEqual(set(archive["daily"][0]), {
            "date", "model", "input", "output", "cache_read", "cache_write", "total",
        })
        self.assertEqual(archive["daily"][0]["total"], 19)
        output = self.root / "archive.json"
        collect.write_claude_archive(archive, output)
        self.assertEqual(load_claude_archive(output), archive)

    def test_invalid_claude_archive_never_replaces_existing_data_or_echoes_content(self):
        self.write(self.claude_root, "usage.jsonl", [claude()])
        archive = collect.archive_from_stats(self.result())
        output = self.root / "archive.json"
        collect.write_claude_archive(archive, output)
        original = output.read_bytes()
        private = "synthetic-private-archive-content"
        invalid = copy.deepcopy(archive)
        invalid["daily"][0]["content"] = private
        for operation in (
            lambda: validate_claude_archive(invalid),
            lambda: collect.write_claude_archive(invalid, output),
            lambda: self.result(claude_history=invalid),
        ):
            with self.assertRaises(Exception) as raised:
                operation()
            self.assertNotIn(private, str(raised.exception))
            self.assertNotIn(str(self.root), str(raised.exception))
        self.assertEqual(output.read_bytes(), original)

    def test_claude_archive_rejects_invalid_dates_models_duplicates_and_counters(self):
        self.write(self.claude_root, "usage.jsonl", [claude()])
        archive = collect.archive_from_stats(self.result())
        changes = (
            ("date", "2026-02-30"), ("model", "synthetic-private-model"),
            ("input", -1), ("output", True), ("total", 0),
        )
        for key, value in changes:
            invalid = copy.deepcopy(archive)
            invalid["daily"][0][key] = value
            with self.assertRaises(ValueError):
                validate_claude_archive(invalid)
        invalid = copy.deepcopy(archive)
        invalid["daily"].append(copy.deepcopy(invalid["daily"][0]))
        with self.assertRaises(ValueError):
            validate_claude_archive(invalid)
        output = self.root / "invalid-archive.json"
        output.write_text('{"daily": [], "daily": []}', encoding="utf-8")
        with self.assertRaises(ValueError):
            load_claude_archive(output)

    def test_claude_effort_deduplicates_partial_records_and_recovers_missing_level(self):
        self.write(self.claude_root, "first.jsonl", [claude(amount=5)])
        self.write(self.claude_root, "resumed.jsonl", [
            claude(amount=10, effort="high"),
            claude("second", "second-request", amount=20, effort="medium"),
        ])
        result = self.result()
        self.assertEqual(self.effort_totals(result), {("claude", "high"): 19, ("claude", "medium"): 29})
        self.assertEqual(sum(self.effort_totals(result).values()), result["totals"]["grand"]["total"])
        self.assertEqual([(row["date"], row["effort"], row["total"])
                          for row in result["effort_daily"]],
                         [("2026-07-02", "high", 19), ("2026-07-02", "medium", 29)])

    def test_unrecognized_effort_is_unknown_and_never_exported(self):
        private = "synthetic-private-effort"
        self.write(self.claude_root, "usage.jsonl", [claude(effort=private)])
        self.write(self.codex_root, "usage.jsonl", [
            metadata("root"), context("turn", effort=private), usage(100, 100, 1),
        ])
        result = self.result()
        self.assertEqual(self.effort_totals(result), {("claude", "unknown"): 19, ("codex", "unknown"): 110})
        output = self.root / "stats.json"
        collect.write_stats(result, output)
        self.assertNotIn(private, output.read_text(encoding="utf-8"))

    def test_codex_effort_uses_actual_turn_and_context_recorded_later(self):
        self.write(self.codex_root, "usage.jsonl", [
            metadata("root"), context("other", effort="low"),
            modern("root", "actual", "first-response", 100, 100, 100, 1),
            context("actual", effort="high"), context("without-effort"),
            modern("root", "without-effort", "second-response", 30, 30, 130, 2),
        ])
        self.assertEqual(self.effort_totals(self.result()), {("codex", "high"): 110, ("codex", "unknown"): 33})

    def test_codex_legacy_effort_is_not_carried_to_next_turn(self):
        self.write(self.codex_root, "usage.jsonl", [
            metadata("root"), context("first", effort="high"), usage(100, 100, 1),
            context("second"), usage(130, 30, 2),
        ])
        self.assertEqual(self.effort_totals(self.result()), {("codex", "high"): 110, ("codex", "unknown"): 33})

    def test_overlapping_formats_and_duplicate_responses_count_effort_once(self):
        response = modern("root", "new", "response-b", 50, 150, 150, 5)
        self.write(self.codex_root, "usage.jsonl", [
            metadata("root"), context("new", effort="high"), usage(100, 100, 1),
            modern("root", "new", "response-a", 100, 100, 100, 2),
            usage(100, 100, 3), usage(150, 50, 4), response,
            copy.deepcopy(response), usage(150, 50, 6),
            context("old", effort="low"), usage(180, 30, 7),
        ])
        result = self.result()
        self.assertEqual(result["totals"]["grand"]["total"], 198)
        self.assertEqual(self.effort_totals(result), {("codex", "high"): 165, ("codex", "low"): 33})
        self.assertEqual([(row["date"], row["effort"], row["total"])
                          for row in result["effort_daily"]],
                         [("2026-01-01", "high", 165), ("2026-01-01", "low", 33)])

    def test_daily_effort_uses_local_dates_and_reconciles_across_days(self):
        first = modern("root", "first", "response-a", 100, 100, 100, 1)
        first["timestamp"] = "2026-07-01T23:30:00Z"
        second = modern("root", "second", "response-b", 30, 30, 130, 2)
        second["timestamp"] = "2026-07-02T23:30:00Z"
        self.write(self.codex_root, "usage.jsonl", [
            metadata("root"), context("first", effort="high"), first,
            context("second", effort="high"), second,
        ])
        self.write(self.claude_root, "usage.jsonl", [claude(effort="medium")])
        data = self.result()
        self.assertEqual([(r["date"], r["agent"], r["effort"], r["total"])
                          for r in data["effort_daily"]], [
            ("2026-07-02", "claude", "medium", 19),
            ("2026-07-02", "codex", "high", 110),
            ("2026-07-03", "codex", "high", 33),
        ])
        self.assertEqual(self.effort_totals(data), {
            ("claude", "medium"): 19, ("codex", "high"): 143,
        })
        validate_stats(data)
        # Earlier exported schemas remain readable.
        del data["account_totals"]
        validate_stats(data)
        del data["effort_daily"]
        validate_stats(data)
        del data["effort_totals"]
        validate_stats(data)

    def test_daily_effort_validator_rejects_private_fields_and_invalid_rows(self):
        self.write(self.claude_root, "usage.jsonl", [claude(effort="high")])
        data = self.result()
        private = "synthetic-private-daily-effort"
        for key, value in (("content", private), ("effort", private), ("agent", private),
                           ("date", private), ("date", "2026-02-30"),
                           ("input", True), ("total", -1)):
            invalid = copy.deepcopy(data)
            invalid["effort_daily"][0][key] = value
            with self.assertRaises(ValueError) as raised:
                validate_stats(invalid)
            self.assertNotIn(private, str(raised.exception))
        cases = []
        invalid = copy.deepcopy(data)
        invalid["effort_daily"].append(copy.deepcopy(invalid["effort_daily"][0]))
        cases.append(invalid)
        invalid = copy.deepcopy(data)
        del invalid["effort_totals"]
        cases.append(invalid)
        invalid = copy.deepcopy(data)
        invalid["effort_daily"][0]["date"] = "2026-07-03"
        cases.append(invalid)
        invalid = copy.deepcopy(data)
        # Same total, different counters must still fail reconciliation.
        invalid["effort_daily"][0]["input"] -= 1
        invalid["effort_daily"][0]["output"] += 1
        cases.append(invalid)
        for invalid in cases:
            with self.assertRaises(ValueError):
                validate_stats(invalid)

    def test_daily_effort_cannot_move_usage_between_days(self):
        self.write(self.codex_root, "usage.jsonl", [
            metadata("root"), context("first", effort="high"), usage(100, 100, 1),
            context("second", effort="high"), usage(130, 30, 2, "2026-01-02T12:00:00Z"),
        ])
        data = self.result()
        # Preserve total effort exactly while moving all counters into one day.
        invalid = copy.deepcopy(data)
        first, second = invalid["effort_daily"]
        for key in collect.COUNTERS:
            first[key] += second[key]
        invalid["effort_daily"].pop()
        with self.assertRaises(ValueError):
            validate_stats(invalid)
        invalid = copy.deepcopy(data)
        invalid["effort_daily"] = []
        invalid["effort_totals"] = []
        with self.assertRaises(ValueError):
            validate_stats(invalid)
        # Claude permits smaller current-log snapshots, but not an oversized day.
        self.write(self.claude_root, "usage.jsonl", [claude(effort="high")])
        data = self.result()
        invalid = copy.deepcopy(data)
        daily = next(row for row in invalid["effort_daily"] if row["agent"] == "claude")
        total = next(row for row in invalid["effort_totals"] if row["agent"] == "claude")
        for row in (daily, total):
            row["input"] += 1
            row["total"] += 1
        with self.assertRaises(ValueError):
            validate_stats(invalid)

    def test_daily_effort_keeps_live_claude_counters_under_retained_model_total(self):
        self.write(self.claude_root, "usage.jsonl", [claude(amount=30, effort="high")])
        archive = collect.archive_from_stats(self.result())
        fresh = claude(amount=10, effort="high")
        fresh["message"]["usage"]["output_tokens"] = 12
        self.write(self.claude_root, "usage.jsonl", [fresh])
        data = self.result(claude_history=archive)
        self.assertEqual(data["daily"][0]["total"], 39)
        self.assertEqual(data["daily"][0]["output"], 2)
        self.assertEqual(data["effort_daily"][0]["total"], 29)
        self.assertEqual(data["effort_daily"][0]["output"], 12)
        validate_stats(data)

    def test_copied_parent_metadata_keeps_child_effort_separate(self):
        parent_response = modern("parent", "parent-turn", "parent-response", 100, 100, 100, 1)
        self.write(self.codex_root, "parent.jsonl", [
            metadata("parent"), context("parent-turn", effort="high"), parent_response, usage(100, 100, 2),
        ])
        self.write(self.codex_root, "child.jsonl", [
            metadata("child", "parent"), metadata("parent"), context("parent-turn", effort="high"),
            copy.deepcopy(parent_response), usage(100, 100, 3), settings("child"),
            context("child-turn", effort="ultra"), usage(130, 30, 4),
            modern("child", "child-turn", "child-response", 30, 30, 130, 5),
        ])
        self.assertEqual(self.effort_totals(self.result()), {("codex", "high"): 110, ("codex", "ultra"): 33})

    def test_effort_validator_rejects_private_fields_and_inconsistent_counts(self):
        self.write(self.claude_root, "usage.jsonl", [claude(effort="high")])
        data = self.result()
        for key, value in (("effort", "synthetic-private-effort"), ("content", "synthetic-private-content")):
            invalid = copy.deepcopy(data)
            invalid["effort_totals"][0][key] = value
            with self.assertRaises(ValueError) as raised:
                validate_stats(invalid)
            self.assertNotIn(value, str(raised.exception))
        invalid = copy.deepcopy(data)
        invalid["effort_totals"][0]["input"] += 1
        invalid["effort_totals"][0]["total"] += 1
        with self.assertRaises(ValueError):
            validate_stats(invalid)
        invalid = copy.deepcopy(data)
        invalid["effort_totals"].append(copy.deepcopy(invalid["effort_totals"][0]))
        with self.assertRaises(ValueError):
            validate_stats(invalid)

    def antigravity_call(self, step, model="gemini-4-neon-xhigh", amount=100,
                         created="2026-11-26T23:30:00Z", kind="PLANNER_RESPONSE"):
        return {"type": kind, "step_index": step, "model": model, "created_at": created,
                "input_tokens": amount, "output_tokens": 7, "cache_read_tokens": 50,
                "content": "synthetic-private-" + "text", "status": "DONE"}

    def antigravity(self, conversations):
        root = self.root / "brain"
        for conversation, rows in conversations.items():
            logs = root / conversation / ".system_generated/logs"
            (logs / "chunks/transcript").mkdir(parents=True, exist_ok=True)
            (logs / "chunks/transcript_full").mkdir(parents=True, exist_ok=True)
            lines = [{"type": "USER_INPUT", "content": "synthetic"}] + rows
            # The full transcript and both chunk sets repeat the same calls.
            for name in ("transcript.jsonl", "transcript_full.jsonl",
                         "chunks/transcript/00000000.jsonl",
                         "chunks/transcript_full/00000000.jsonl"):
                self.write(logs, name, lines)
        return root

    def test_antigravity_counts_each_call_once_with_model_and_effort(self):
        root = self.antigravity({
            "a": [self.antigravity_call(0), self.antigravity_call(1, "claude-opus-5-5-high", 10),
                  self.antigravity_call(2, None, 1, kind="CHECKPOINT")],
            "b": [self.antigravity_call(0, "gemini-4-carbon", 20, "2026-11-27T09:00:00Z")],
        })
        data = self.result(antigravity_root=root)
        rows = {(r["date"], r["model"]): (r["input"], r["output"], r["cache_read"], r["cache_write"])
                for r in data["daily"] if r["agent"] == "antigravity"}
        # 23:30 UTC is still 26 November in London in winter.
        self.assertEqual(rows, {
            ("2026-11-26", "gemini-4-neon"): (100, 7, 50, 0),
            ("2026-11-26", "claude-opus-5-5"): (10, 7, 50, 0),
            ("2026-11-26", "checkpoint"): (1, 7, 50, 0),
            ("2026-11-27", "gemini-4-carbon"): (20, 7, 50, 0),
        })
        self.assertEqual(self.effort_totals(data), {
            ("antigravity", "xhigh"): 157, ("antigravity", "high"): 67,
            ("antigravity", "unknown"): 135,
        })
        self.assertEqual(data["totals"]["agents"], [
            {"agent": "antigravity", "input": 131, "output": 28, "cache_read": 200,
             "cache_write": 0, "total": 359}])
        validate_stats(data)

    def test_antigravity_is_optional_and_retried_steps_count_each_distinct_call(self):
        self.assertEqual(self.result(antigravity_root=self.root / "missing")["daily"], [])
        repeated = self.antigravity_call(0)
        retry = self.antigravity_call(0, "claude-opus-5-5-high", 99, "2026-11-26T23:31:00Z")
        root = self.antigravity({"a": [repeated, repeated, retry]})
        totals = self.result(antigravity_root=root)["totals"]["agents"]
        self.assertEqual([(row["agent"], row["input"]) for row in totals], [("antigravity", 199)])

    def test_antigravity_malformed_counts_fail_safely(self):
        call = self.antigravity_call(0)
        call["input_tokens"] = -1
        root = self.antigravity({"a": [call]})
        with self.assertRaises(collect.CollectionError):
            self.result(antigravity_root=root)

    def test_antigravity_checkpoint_label_needs_a_checkpoint_without_a_model(self):
        root = self.antigravity({"a": [
            self.antigravity_call(0, None, 1),
            self.antigravity_call(1, "gemini-4-neon-high", 2, kind="CHECKPOINT"),
            self.antigravity_call(2, None, 3, kind="CHECKPOINT")]})
        data = self.result(antigravity_root=root)
        self.assertEqual({row["model"]: row["input"] for row in data["daily"]},
                         {"unknown": 1, "gemini-4-neon": 2, "checkpoint": 3})
        from check_output import normalize_model
        self.assertEqual(normalize_model("checkpoint", "antigravity"), "checkpoint")
        for agent in ("claude", "codex"):
            self.assertEqual(normalize_model("checkpoint", agent), "unknown")

    def test_antigravity_private_text_and_model_names_are_never_exported(self):
        private = "synthetic-private-" + "model"
        root = self.antigravity({"a": [self.antigravity_call(0, private + "-high"),
                                       self.antigravity_call(1, "gemini-4-" + private)]})
        data = self.result(antigravity_root=root)
        output = self.root / "stats.json"
        collect.write_stats(data, output)
        text = output.read_text(encoding="utf-8")
        self.assertTrue(private not in text and "synthetic-private-text" not in text,
                        "Private synthetic text reached aggregate output.")
        self.assertEqual({r["model"] for r in data["daily"]}, {"unknown"})
        # An unrecognized prefix keeps its effort private too.
        self.assertEqual(self.effort_totals(data), {("antigravity", "unknown"): 314})

    def test_antigravity_effort_must_reconcile_with_its_daily_totals(self):
        root = self.antigravity({"a": [self.antigravity_call(0)]})
        data = self.result(antigravity_root=root)
        invalid = copy.deepcopy(data)
        invalid["effort_totals"][0]["input"] -= 1
        invalid["effort_totals"][0]["total"] -= 1
        invalid["effort_daily"][0]["input"] -= 1
        invalid["effort_daily"][0]["total"] -= 1
        with self.assertRaises(ValueError):
            validate_stats(invalid)

    def test_fable_and_codex_auto_review_are_recognized_models(self):
        from check_output import normalize_model
        self.assertEqual(normalize_model("claude-fable-5-2", "claude"), "claude-fable-5-2")
        self.assertEqual(normalize_model("claude-fable-5-2", "antigravity"), "claude-fable-5-2")
        self.assertEqual(normalize_model("codex-auto-review", "codex"), "codex-auto-review")
        for value, agent in (("claude-fable-5-2-x", "claude"), ("codex-auto-review", "claude"),
                             ("codex-auto-reviewer", "codex"), ("<synthetic>", "claude")):
            self.assertEqual(normalize_model(value, agent), "unknown")

    def test_only_aggregates_are_written(self):
        private = "synthetic-private-text-" + "never-export"
        record = claude(model=private)
        record["message"]["content"] = private
        record["cwd"] = private
        record["project"] = private
        self.write(self.claude_root, "content.jsonl", [record])
        data = self.result()
        output = self.root / "stats.json"
        collect.write_stats(data, output)
        self.assertTrue(private not in output.read_text(encoding="utf-8"),
                        "Private synthetic text reached aggregate output.")
        self.assertEqual(data["daily"][0]["model"], "unknown")
        load_stats(output)

    def test_validator_rejects_content_and_inconsistent_counts(self):
        self.write(self.claude_root, "usage.jsonl", [claude()])
        data = self.result()
        invalid = copy.deepcopy(data)
        invalid["daily"][0]["content"] = "synthetic-private-text"
        with self.assertRaises(ValueError):
            validate_stats(invalid)
        invalid = copy.deepcopy(data)
        invalid["totals"]["grand"]["input"] += 1
        invalid["totals"]["grand"]["total"] += 1
        with self.assertRaises(ValueError):
            validate_stats(invalid)
        invalid = copy.deepcopy(data)
        invalid["daily"][0]["input"] = True
        with self.assertRaises(ValueError):
            validate_stats(invalid)

    def test_validator_rejects_duplicate_json_keys(self):
        output = self.root / "invalid.json"
        output.write_text('{"daily": [], "daily": [], "totals": {}}', encoding="utf-8")
        with self.assertRaises(ValueError):
            load_stats(output)

    def test_cli_failures_never_echo_private_arguments(self):
        private = "synthetic-private-argument-" + "never-echo"
        scripts = Path(collect.__file__).resolve().parent
        commands = [
            [sys.executable, "-B", str(scripts / "collect.py"), "--" + private],
            [sys.executable, "-B", str(scripts / "check_output.py"), str(self.root / private)],
        ]
        for command in commands:
            result = subprocess.run(command, capture_output=True, text=True, check=False)
            output = result.stdout + result.stderr
            self.assertTrue(result.returncode != 0, "Invalid command unexpectedly succeeded.")
            self.assertTrue(private not in output, "Private synthetic argument reached terminal output.")
            self.assertTrue("Traceback" not in output, "Failure exposed a traceback.")


if __name__ == "__main__":
    unittest.main()
