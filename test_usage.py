#!/usr/bin/env python3
"""Synthetic official-usage protocol, export, and privacy checks."""

import contextlib
import copy
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import fetch_usage
from check_output import empty_counts, load_usage, validate_usage


PRIVATE = "SYNTHETIC_PRIVATE_CONTENT"
PUBLIC = {
    "lifetimeTokens": 1000,
    "peakDailyTokens": 300,
    "dailyUsageBuckets": [
        {"startDate": "2026-10-22", "tokens": 200},
        {"startDate": "2026-10-24", "tokens": 300},
    ],
}


def response():
    return {
        "summary": {"lifetimeTokens": 1000, "peakDailyTokens": 300,
                    "private": PRIVATE},
        "dailyUsageBuckets": [dict(row, private=PRIVATE)
                              for row in reversed(PUBLIC["dailyUsageBuckets"])],
        "private": PRIVATE,
    }


class UsageTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.output = self.root / "codex_usage.json"

    def fake_fetch(self, result=None, *, rpc_error=False, stall=False, oversized=False):
        """Exercise actual stdio pipes against a synthetic Python app-server."""
        fixture = response() if result is None else result
        server = """
import json, sys, time
def send(value):
    print(json.dumps(value), flush=True)
first = json.loads(sys.stdin.readline())
assert first['method'] == 'initialize'
assert first['id'] == 1
print('SYNTHETIC_PRIVATE_CONTENT', file=sys.stderr, flush=True)
send({'method': 'notification', 'params': {'private': 'SYNTHETIC_PRIVATE_CONTENT'}})
send({'id': 1, 'result': {'private': 'SYNTHETIC_PRIVATE_CONTENT'}})
assert json.loads(sys.stdin.readline())['method'] == 'initialized'
assert json.loads(sys.stdin.readline()) == {'id': 2, 'method': 'account/usage/read'}
"""
        if stall:
            server += "time.sleep(30)\n"
        elif oversized:
            server += "print('x' * 4096, flush=True)\n"
        elif rpc_error:
            server += "send({'id': 2, 'error': {'message': 'SYNTHETIC_PRIVATE_CONTENT'}})\n"
        else:
            server += "send({'id': 2, 'result': " + repr(fixture) + "})\n"
        server += "assert sys.stdin.read() == ''\n"
        original = subprocess.Popen
        calls = []

        def launch(command, **kwargs):
            calls.append(command)
            self.assertEqual(command, ["synthetic-codex", "app-server", "--listen", "stdio://"])
            self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
            return original([sys.executable, "-u", "-c", server], **kwargs)

        with patch.object(fetch_usage.shutil, "which", return_value="synthetic-codex"), \
                patch.object(fetch_usage.subprocess, "Popen", side_effect=launch):
            try:
                return fetch_usage.fetch_usage()
            finally:
                self.assertEqual(len(calls), 1)

    def test_protocol_exports_only_counts_and_dates(self):
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured), contextlib.redirect_stderr(captured):
            data = self.fake_fetch()
        self.assertEqual(data, PUBLIC)
        self.assertEqual(captured.getvalue(), "")
        self.assertNotIn(PRIVATE, json.dumps(data))
        # An absent day remains absent, never manufactured as a zero.
        self.assertNotIn("2026-10-23", [row["startDate"] for row in data["dailyUsageBuckets"]])

    def test_rpc_errors_do_not_expose_server_message(self):
        with self.assertRaises(fetch_usage.UsageError) as caught:
            self.fake_fetch(rpc_error=True)
        self.assertEqual(str(caught.exception), fetch_usage.ERROR)

    def test_timeout_and_output_limit_fail_safely(self):
        with patch.object(fetch_usage, "TIMEOUT", 0.2):
            with self.assertRaises(fetch_usage.UsageError):
                self.fake_fetch(stall=True)
        with patch.object(fetch_usage, "MAX_RESPONSE_BYTES", 2048):
            with self.assertRaises(fetch_usage.UsageError):
                self.fake_fetch(oversized=True)

    def test_missing_cli_fails_without_private_output(self):
        with patch.object(fetch_usage.shutil, "which", return_value=None), \
                patch.object(fetch_usage, "APP_BUNDLES", ()):
            with self.assertRaises(fetch_usage.UsageError) as caught:
                fetch_usage.fetch_usage()
        self.assertEqual(str(caught.exception), fetch_usage.ERROR)

    def test_cli_on_path_takes_precedence_over_app_bundle(self):
        bundle = self.root / "Synthetic.app"
        binary = bundle / "Contents/Resources/bin/codex"
        binary.parent.mkdir(parents=True)
        binary.touch()
        binary.chmod(0o700)
        with patch.object(fetch_usage.shutil, "which", return_value="synthetic-path-codex"), \
                patch.object(fetch_usage, "APP_BUNDLES", (bundle,)):
            self.assertEqual(fetch_usage.find_codex(), "synthetic-path-codex")

    def test_missing_path_cli_falls_back_to_executable_in_app_bundle(self):
        bundle = self.root / "Synthetic.app"
        candidates = [bundle / "Contents/Resources" / folder / "codex"
                      for folder in ("a/bin", "z/bin")]
        for binary in candidates:
            binary.parent.mkdir(parents=True)
            binary.touch()
            binary.chmod(0o700)
        with patch.object(fetch_usage.shutil, "which", return_value=None), \
                patch.object(fetch_usage, "APP_BUNDLES", (self.root / "Missing.app", bundle)):
            self.assertEqual(Path(fetch_usage.find_codex()), candidates[0])

    def test_bundle_search_skips_nonexecutables_and_directories(self):
        bundle = self.root / "Synthetic.app"
        resources = bundle / "Contents/Resources"
        (resources / "a/codex").mkdir(parents=True)
        not_executable = resources / "b/codex"
        not_executable.parent.mkdir()
        not_executable.touch()
        not_executable.chmod(0o600)
        binary = resources / "c/codex"
        binary.parent.mkdir()
        binary.touch()
        binary.chmod(0o700)
        with patch.object(fetch_usage.shutil, "which", return_value=None), \
                patch.object(fetch_usage, "APP_BUNDLES", (bundle,)):
            self.assertEqual(Path(fetch_usage.find_codex()), binary)
            binary.unlink()
            self.assertIsNone(fetch_usage.find_codex())

    def test_cli_discovery_returns_none_when_neither_source_exists(self):
        with patch.object(fetch_usage.shutil, "which", return_value=None), \
                patch.object(fetch_usage, "APP_BUNDLES", (self.root / "Missing.app",)):
            self.assertIsNone(fetch_usage.find_codex())

    def test_unavailable_or_invalid_account_data_is_rejected(self):
        cases = []
        for key in ("lifetimeTokens", "peakDailyTokens"):
            for value in (None, True, -1, 1.5, PRIVATE, 2**53):
                fixture = response()
                fixture["summary"][key] = value
                cases.append(fixture)
            fixture = response()
            del fixture["summary"][key]
            cases.append(fixture)
        for value in (None, PRIVATE, {}):
            fixture = response()
            fixture["dailyUsageBuckets"] = value
            cases.append(fixture)
        for field, value in (("startDate", PRIVATE), ("startDate", "2026-02-30"),
                             ("tokens", None), ("tokens", True), ("tokens", -1)):
            fixture = response()
            fixture["dailyUsageBuckets"][0][field] = value
            cases.append(fixture)
        fixture = response()
        fixture["dailyUsageBuckets"].append(fixture["dailyUsageBuckets"][0])
        cases.append(fixture)
        for fixture in cases:
            with self.assertRaises(fetch_usage.UsageError) as caught:
                fetch_usage.project_usage(fixture)
            self.assertEqual(str(caught.exception), fetch_usage.ERROR)

    def test_empty_available_bucket_list_is_preserved(self):
        fixture = response()
        fixture["dailyUsageBuckets"] = []
        self.assertEqual(fetch_usage.project_usage(fixture)["dailyUsageBuckets"], [])

    def test_export_is_atomic_and_invalid_data_preserves_previous_file(self):
        fetch_usage.write_usage(PUBLIC, self.output)
        before = self.output.read_bytes()
        self.assertEqual(load_usage(self.output), PUBLIC)
        invalid = dict(PUBLIC, private=PRIVATE)
        with self.assertRaises(fetch_usage.UsageError):
            fetch_usage.write_usage(invalid, self.output)
        self.assertEqual(self.output.read_bytes(), before)
        with patch.object(fetch_usage.os, "replace", side_effect=OSError(PRIVATE)):
            with self.assertRaises(fetch_usage.UsageError) as caught:
                fetch_usage.write_usage(PUBLIC, self.output)
        self.assertEqual(str(caught.exception), fetch_usage.ERROR)
        self.assertEqual(self.output.read_bytes(), before)
        self.assertEqual(list(self.root.iterdir()), [self.output])

    def test_main_failure_emits_only_fixed_diagnostic(self):
        self.output.write_text(json.dumps(PUBLIC), encoding="utf-8")
        captured = io.StringIO()
        with patch.object(fetch_usage, "fetch_usage", side_effect=RuntimeError(PRIVATE)), \
                contextlib.redirect_stdout(captured), contextlib.redirect_stderr(captured):
            status = fetch_usage.main([])
        self.assertEqual(status, 1)
        self.assertNotIn(PRIVATE, captured.getvalue())
        self.assertNotIn("Traceback", captured.getvalue())
        self.assertNotIn(str(self.root), captured.getvalue())
        self.assertEqual(load_usage(self.output), PUBLIC)

    def test_main_success_prints_only_approved_totals(self):
        captured = io.StringIO()
        with patch.object(fetch_usage, "fetch_usage", return_value=PUBLIC), \
                patch.object(fetch_usage, "write_usage") as writer, \
                contextlib.redirect_stdout(captured), contextlib.redirect_stderr(captured):
            status = fetch_usage.main([])
        self.assertEqual(status, 0)
        writer.assert_called_once()
        self.assertEqual(json.loads(captured.getvalue()), {
            "lifetimeTokens": 1000, "peakDailyTokens": 300,
        })

    def test_saved_file_rejects_extra_fields_and_duplicate_json_keys(self):
        cases = [dict(PUBLIC, private=PRIVATE)]
        extra_bucket = copy.deepcopy(PUBLIC)
        extra_bucket["dailyUsageBuckets"][0]["private"] = PRIVATE
        cases.append(extra_bucket)
        for data in cases:
            with self.assertRaises(ValueError):
                validate_usage(data)
        for text in (json.dumps(PUBLIC).replace('"lifetimeTokens": 1000',
                                               '"lifetimeTokens": 1000, "lifetimeTokens": 1000'),
                     json.dumps(PUBLIC).replace('"lifetimeTokens": 1000',
                                               '"lifetimeTokens": NaN')):
            self.output.write_text(text, encoding="utf-8")
            with self.assertRaises(ValueError):
                load_usage(self.output)

    def test_checker_requires_both_public_files(self):
        stats = self.root / "stats.json"
        stats.write_text(json.dumps({"daily": [], "totals": {
            "agents": [], "models": [], "grand": empty_counts(),
        }}), encoding="utf-8")
        checker = Path(__file__).with_name("check_output.py")

        def check():
            return subprocess.run([sys.executable, "-B", str(checker), str(stats)],
                                  capture_output=True, text=True, check=False)

        self.assertNotEqual(check().returncode, 0)
        fetch_usage.write_usage(PUBLIC, self.output)
        self.assertEqual(check().returncode, 0)
        self.output.write_text(json.dumps(dict(PUBLIC, private=PRIVATE)), encoding="utf-8")
        rejected = check()
        self.assertNotEqual(rejected.returncode, 0)
        self.assertNotIn(PRIVATE, rejected.stdout + rejected.stderr)
        self.assertNotIn(str(self.root), rejected.stdout + rejected.stderr)
        self.assertNotIn("Traceback", rejected.stdout + rejected.stderr)


if __name__ == "__main__":
    unittest.main()
