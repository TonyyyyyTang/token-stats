#!/usr/bin/env python3
"""Synthetic launcher tests; never use personal logs, accounts, or services."""

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from check_output import empty_counts, load_claude_archive

loader = importlib.machinery.SourceFileLoader(
    "token_stats_launcher", str(Path(__file__).with_name("token-stats")),
)
spec = importlib.util.spec_from_loader(loader.name, loader)
launcher = importlib.util.module_from_spec(spec)
loader.exec_module(launcher)


def row(day, tokens):
    return {"date": day, "model": "claude-opus-4-6", **empty_counts(),
            "input": tokens, "total": tokens}


def stats(rows):
    counts = {**empty_counts(), "input": sum(r["total"] for r in rows),
              "total": sum(r["total"] for r in rows)}
    return {"daily": [{"agent": "claude", **r} for r in rows], "totals": {
        "agents": [{"agent": "claude", **counts}],
        "models": [{"model": "claude-opus-4-6", **counts}], "grand": counts,
    }}


class LauncherTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.site = self.root / "site"
        self.home = self.root / "home"
        self.site.mkdir()
        self.logs = self.home / ".claude/projects"
        self.logs.mkdir(parents=True)
        (self.site / "token-stats").touch()

    def write_json(self, name, data):
        (self.site / name).write_text(json.dumps(data), encoding="utf-8")

    def fresh(self, day, tokens):
        record = {"type": "assistant", "timestamp": day + "T12:00:00Z",
                  "message": {"role": "assistant", "id": day,
                              "model": "claude-opus-4-6",
                              "usage": {"input_tokens": tokens}}}
        (self.logs / (day + ".jsonl")).write_text(json.dumps(record) + "\n", encoding="utf-8")

    def test_archive_retains_both_snapshots_and_never_adds_overlapping_days(self):
        self.write_json("stats.json", stats([row("2026-01-02", 20)]))
        self.write_json("claude_archive.json", {"daily": [
            row("2026-01-01", 30), row("2026-01-02", 15),
        ]})
        self.fresh("2026-01-02", 6)
        self.fresh("2026-01-03", 10)
        # No Codex directory or official data exists: archival is independent.
        launcher.archive_claude(self.site, self.home)
        expected = {"daily": [row("2026-01-01", 30), row("2026-01-02", 20),
                              row("2026-01-03", 10)]}
        self.assertEqual(load_claude_archive(self.site / "claude_archive.json"), expected)
        for source in self.logs.iterdir():
            source.unlink()
        launcher.archive_claude(self.site, self.home)
        self.assertEqual(load_claude_archive(self.site / "claude_archive.json"), expected)

    def test_archive_includes_every_claude_account(self):
        self.fresh("2026-01-02", 6)
        self.logs = self.home / ".claude-uni/projects"
        self.logs.mkdir(parents=True)
        self.fresh("2026-01-03", 10)
        launcher.archive_claude(self.site, self.home)
        self.assertEqual(load_claude_archive(self.site / "claude_archive.json"), {"daily": [
            row("2026-01-02", 6), row("2026-01-03", 10),
        ]})

    def test_hourly_archival_follows_a_growing_day_without_adding_it_twice(self):
        self.fresh("2026-01-02", 6)
        launcher.archive_claude(self.site, self.home)
        launcher.archive_claude(self.site, self.home)
        self.assertEqual(load_claude_archive(self.site / "claude_archive.json"),
                         {"daily": [row("2026-01-02", 6)]})
        self.fresh("2026-01-02", 9)  # The same day, later: its record has grown.
        launcher.archive_claude(self.site, self.home)
        self.assertEqual(load_claude_archive(self.site / "claude_archive.json"),
                         {"daily": [row("2026-01-02", 9)]})

    def test_failed_refresh_preserves_archive_and_never_opens_page(self):
        self.fresh("2026-01-03", 10)
        with patch.object(launcher, "run_quiet", side_effect=[
            None, launcher.LauncherError("Official usage refresh failed."),
        ]) as quiet, patch.object(launcher, "ensure_server") as server:
            with self.assertRaises(launcher.LauncherError):
                launcher.open_page(self.site, self.home)
        self.assertEqual(quiet.call_count, 2)
        server.assert_not_called()
        self.assertEqual(load_claude_archive(self.site / "claude_archive.json"),
                         {"daily": [row("2026-01-03", 10)]})

    def test_refresh_validates_before_server_and_cache_busted_browser_open(self):
        steps = []
        with patch.object(launcher, "archive_claude", side_effect=lambda *a: steps.append("archive")), \
                patch.object(launcher, "run_quiet", side_effect=lambda args, *a, **k: steps.append(args)), \
                patch.object(launcher, "ensure_server", side_effect=lambda *a: steps.append("server") or "http://127.0.0.1:1234"):
            launcher.open_page(self.site, self.home)
        self.assertEqual(steps[0], "archive")
        self.assertEqual([Path(args[2]).name for args in steps[1:4]],
                         ["collect.py", "fetch_usage.py", "check_output.py"])
        self.assertEqual(steps[4], "server")
        self.assertEqual(steps[5][0], "/usr/bin/open")
        self.assertTrue(steps[5][1].startswith("http://127.0.0.1:1234/?refresh="))

    def test_subprocess_output_and_errors_are_suppressed(self):
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            with self.assertRaisesRegex(launcher.LauncherError, "^Fixed failure.$"):
                launcher.run_quiet([sys.executable, "-c",
                    "import sys; print('synthetic-secret'); print('synthetic-secret', file=sys.stderr); sys.exit(2)"],
                    self.site, "Fixed failure.")
        self.assertEqual(output.getvalue() + errors.getvalue(), "")

    def request(self, path):
        handler = object.__new__(launcher.page_handler(self.site))
        handler.path = path
        handler.wfile = io.BytesIO()
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        handler.close_connection = False
        handler.do_GET()
        return handler

    def test_server_allows_only_page_and_validated_public_aggregates(self):
        self.write_json("stats.json", stats([row("2026-01-01", 10)]))
        official = {"lifetimeTokens": 15, "peakDailyTokens": 15,
                    "dailyUsageBuckets": [{"startDate": "2026-01-01", "tokens": 15}]}
        self.write_json("codex_usage.json", official)
        (self.site / "index.html").write_text("<html>synthetic</html>", encoding="utf-8")
        for path in ("/", "/index.html?refresh=12", "/stats.json", "/codex_usage.json"):
            with self.subTest(path=path):
                handler = self.request(path)
                handler.send_response.assert_called_once_with(200)
                handler.send_header.assert_any_call("Cache-Control", "no-store")
                self.assertTrue(handler.wfile.getvalue())
        for path in ("/claude_archive.json", "/token-stats", "/.git/config", "/../stats.json", "/%2e%2e/stats.json"):
            with self.subTest(path=path):
                handler = self.request(path)
                handler.send_response.assert_called_once_with(404)
                self.assertEqual(handler.wfile.getvalue(), b"")
        self.write_json("stats.json", {"unexpected": "synthetic-private-content"})
        handler = self.request("/stats.json")
        self.assertTrue(handler.close_connection)
        self.assertEqual(handler.wfile.getvalue(), b"")
        handler.send_response.assert_not_called()

    def test_server_retires_after_its_code_changes(self):
        handler = self.request("/.token-stats-health")
        handler.send_response.assert_called_once_with(200)
        self.assertEqual(handler.wfile.getvalue(), b"1")
        stale = object.__new__(launcher.page_handler(self.site, (("token-stats", 0, 0),)))
        stale.path, stale.wfile = "/.token-stats-health", io.BytesIO()
        stale.send_response, stale.send_header, stale.end_headers = Mock(), Mock(), Mock()
        stale.server = Mock()
        stale.do_GET()
        stale.send_response.assert_called_once_with(503)
        self.assertEqual(stale.wfile.getvalue(), b"")
        for _ in range(50):
            if stale.server.shutdown.called:
                break
            launcher.time.sleep(.01)
        stale.server.shutdown.assert_called_once_with()

    def test_existing_server_is_reused(self):
        with patch.object(launcher, "server_url", return_value="http://127.0.0.1:1234"), \
                patch.object(launcher.subprocess, "Popen") as spawn:
            self.assertEqual(launcher.ensure_server(self.site), "http://127.0.0.1:1234")
        spawn.assert_not_called()

    def test_install_is_idempotent_and_preserves_shell_configuration(self):
        shell = self.home / ".zshrc"
        shell.write_text("# synthetic existing settings\n", encoding="utf-8")
        with patch.object(launcher.subprocess, "run") as run:
            launcher.install(self.site, self.home)
            launcher.install(self.site, self.home)
        self.assertEqual(shell.read_text().count("# token-stats command"), 1)
        self.assertTrue(shell.read_text().startswith("# synthetic existing settings\n"))
        self.assertEqual((self.home / ".local/bin/token-stats").resolve(), self.site / "token-stats")
        job = plistlib.loads((self.home / "Library/LaunchAgents" / (launcher.LABEL + ".plist")).read_bytes())
        self.assertEqual(job["StartCalendarInterval"], {"Hour": 12, "Minute": 0})
        self.assertTrue(job["RunAtLoad"])
        self.assertEqual(job["ProgramArguments"][-1], "--archive-claude")
        self.assertTrue(Path(job["ProgramArguments"][0]).is_absolute())
        for call in run.call_args_list:
            self.assertEqual(call.kwargs["stdout"], subprocess.DEVNULL)
            self.assertEqual(call.kwargs["stderr"], subprocess.DEVNULL)

    def test_install_rejects_unrelated_command_or_job_before_mutating(self):
        target = self.home / ".local/bin/token-stats"
        target.parent.mkdir(parents=True)
        target.write_text("synthetic existing command", encoding="utf-8")
        with patch.object(launcher.subprocess, "run") as run:
            with self.assertRaises(launcher.LauncherError):
                launcher.install(self.site, self.home)
            self.assertEqual(target.read_text(), "synthetic existing command")
            target.unlink()
            job = self.home / "Library/LaunchAgents" / (launcher.LABEL + ".plist")
            job.parent.mkdir(parents=True)
            job.write_bytes(plistlib.dumps({"Label": "synthetic.other"}))
            with self.assertRaises(launcher.LauncherError):
                launcher.install(self.site, self.home)
            self.assertFalse(target.exists())
            self.assertFalse((self.home / ".zshrc").exists())
        run.assert_not_called()


class PublishTests(unittest.TestCase):
    """Synthetic repositories only: a local bare remote, never a network service."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.remote = self.root / "remote.git"
        self.repo = self.root / "repo"
        self.home = self.root / "home"
        self.home.mkdir()
        self.run_git(self.root, "init", "--quiet", "--bare", "--initial-branch=main", str(self.remote))
        self.run_git(self.root, "init", "--quiet", "--initial-branch=main", str(self.repo))
        for key, value in (("user.name", "Synthetic"), ("user.email", "synthetic@example.invalid"),
                           ("commit.gpgsign", "false")):
            self.run_git(self.repo, "config", key, value)
        self.run_git(self.repo, "remote", "add", "origin", str(self.remote))
        for name in ("stats.json", "codex_usage.json", "index.html"):
            (self.repo / name).write_text(name + " v1\n", encoding="utf-8")
        self.run_git(self.repo, "add", ".")
        self.run_git(self.repo, "commit", "--quiet", "-m", "Initial")
        self.run_git(self.repo, "push", "--quiet", "origin", "main")

    def run_git(self, directory, *args):
        return subprocess.run([launcher.GIT, *args], cwd=directory, check=True,
                              capture_output=True, text=True).stdout.strip()

    def remote_files(self, *names):
        return {name: self.run_git(self.remote, "show", "main:" + name) for name in names}

    def test_commits_and_pushes_only_published_aggregates(self):
        (self.repo / "stats.json").write_text("stats.json v2\n", encoding="utf-8")
        (self.repo / "index.html").write_text("index.html local edit\n", encoding="utf-8")
        self.run_git(self.repo, "add", "index.html")  # Even staged work stays out.
        self.assertEqual(launcher.publish(self.repo, "2026-01-02 13:00"), "Published stats update.")
        self.assertEqual(self.run_git(self.remote, "log", "-1", "--format=%s", "main"),
                         "Stats update 2026-01-02 13:00")
        self.assertEqual(self.run_git(self.remote, "diff-tree", "--no-commit-id", "--name-only",
                                      "-r", "main"), "stats.json")
        self.assertEqual(self.remote_files("stats.json", "index.html"),
                         {"stats.json": "stats.json v2", "index.html": "index.html v1"})
        self.assertEqual(self.run_git(self.repo, "diff", "--cached", "--name-only"), "index.html")

    def test_nothing_changed_makes_no_commit(self):
        head = self.run_git(self.repo, "rev-parse", "HEAD")
        self.assertEqual(launcher.publish(self.repo, "2026-01-02 13:00"), "No change to publish.")
        self.assertEqual(self.run_git(self.repo, "rev-parse", "HEAD"), head)

    def test_other_unpushed_commits_stop_the_push(self):
        (self.repo / "index.html").write_text("index.html v2\n", encoding="utf-8")
        self.run_git(self.repo, "commit", "--quiet", "-am", "Unpushed page work")
        (self.repo / "codex_usage.json").write_text("codex_usage.json v2\n", encoding="utf-8")
        self.assertEqual(launcher.publish(self.repo, "2026-01-02 13:00"),
                         "Skipped push: other local commits are unpushed; push them yourself.")
        self.assertEqual(self.run_git(self.remote, "log", "-1", "--format=%s", "main"), "Initial")
        self.assertEqual(self.run_git(self.repo, "log", "-1", "--format=%s"), "Stats update 2026-01-02 13:00")

    def test_offline_commits_are_pushed_by_a_later_run_without_rewriting(self):
        self.run_git(self.repo, "remote", "set-url", "origin", str(self.root / "missing.git"))
        (self.repo / "stats.json").write_text("stats.json v2\n", encoding="utf-8")
        # A commit left by the older daily job is still recognized as a stats update.
        self.run_git(self.repo, "commit", "--quiet", "-m", "Daily stats 2026-01-01", "--", "stats.json")
        (self.repo / "stats.json").write_text("stats.json v3\n", encoding="utf-8")
        with patch.object(launcher.time, "sleep") as sleep:
            self.assertEqual(launcher.publish(self.repo, "2026-01-02 13:00"),
                             "Committed stats update; offline or unreachable, will push next run.")
        self.assertEqual([call.args[0] for call in sleep.call_args_list],
                         [0, *launcher.FETCH_RETRY_DELAYS])
        local = self.run_git(self.repo, "rev-list", "HEAD")
        self.run_git(self.repo, "remote", "set-url", "origin", str(self.remote))
        self.assertEqual(launcher.publish(self.repo, "2026-01-02 14:00"), "Published stats update.")
        self.assertEqual(self.run_git(self.remote, "rev-list", "main"), local)  # Same commits, in order.
        self.assertEqual(self.remote_files("stats.json"), {"stats.json": "stats.json v3"})

    def test_fetch_retries_after_wake_until_the_network_returns(self):
        self.run_git(self.repo, "remote", "set-url", "origin", str(self.root / "missing.git"))
        (self.repo / "stats.json").write_text("stats.json v2\n", encoding="utf-8")

        def network_returns(delay):
            if delay:
                self.run_git(self.repo, "remote", "set-url", "origin", str(self.remote))

        with patch.object(launcher.time, "sleep", side_effect=network_returns):
            self.assertEqual(launcher.publish(self.repo, "2026-01-02 13:00"), "Published stats update.")
        self.assertEqual(self.remote_files("stats.json"), {"stats.json": "stats.json v2"})

    def test_diverged_remote_or_other_branch_is_left_alone(self):
        other = self.root / "other"
        self.run_git(self.root, "clone", "--quiet", str(self.remote), str(other))
        for key, value in (("user.name", "Synthetic"), ("user.email", "synthetic@example.invalid"),
                           ("commit.gpgsign", "false")):
            self.run_git(other, "config", key, value)
        (other / "index.html").write_text("index.html remote\n", encoding="utf-8")
        self.run_git(other, "commit", "--quiet", "-am", "Remote work")
        self.run_git(other, "push", "--quiet", "origin", "main")
        (self.repo / "stats.json").write_text("stats.json v2\n", encoding="utf-8")
        self.assertEqual(launcher.publish(self.repo, "2026-01-02 13:00"),
                         "Skipped push: origin/main has commits this clone lacks; pull, then push.")
        self.assertEqual(self.run_git(self.remote, "log", "-1", "--format=%s", "main"), "Remote work")
        self.run_git(self.repo, "switch", "--quiet", "-c", "feature")
        (self.repo / "stats.json").write_text("stats.json v3\n", encoding="utf-8")
        self.assertEqual(launcher.publish(self.repo, "2026-01-03 13:00"),
                         "Skipped publishing: the repository is not on main.")

    def test_failed_official_fetch_keeps_last_file_and_still_publishes(self):
        steps = []

        def quiet(args, directory, message, timeout=300):
            steps.append(Path(args[2]).name)
            if steps[-1] == "fetch_usage.py":
                raise launcher.LauncherError(message)

        with patch.object(launcher, "archive_claude"), \
                patch.object(launcher, "run_quiet", side_effect=quiet), \
                patch.object(launcher, "load_stats"), patch.object(launcher, "load_usage"), \
                patch.object(launcher, "commit_update", return_value=(True, None)) as commit, \
                patch.object(launcher, "push_updates", return_value="Published stats update.") as push:
            launcher.daily_publish(self.repo, self.home)
            launcher.daily_publish(self.repo, self.home)
        self.assertEqual(steps, ["collect.py", "fetch_usage.py", "check_output.py"] * 2)
        self.assertRegex(commit.call_args.args[1], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")
        push.assert_called_with(self.repo, True)
        log = (self.home / "Library/Logs/token-stats.log").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(log), 2)  # One line per run, the Codex note included.
        for line in log:
            self.assertTrue(line.endswith(
                "Published stats update. Official Codex usage unavailable; kept the last valid file."))

    def test_failed_collection_or_validation_publishes_nothing_and_logs_fixed_text(self):
        for failing in ("collect.py", "check_output.py"):
            with self.subTest(failing=failing):
                def quiet(args, directory, message, timeout=300):
                    if Path(args[2]).name == failing:
                        raise launcher.LauncherError(message)

                with patch.object(launcher, "archive_claude"), \
                        patch.object(launcher, "run_quiet", side_effect=quiet), \
                        patch.object(launcher, "commit_update") as commit, \
                        patch.object(launcher, "push_updates") as push:
                    with self.assertRaises(launcher.LauncherError):
                        launcher.daily_publish(self.repo, self.home)
                commit.assert_not_called()
                push.assert_not_called()
                last = (self.home / "Library/Logs/token-stats.log").read_text().splitlines()[-1]
                self.assertTrue(last.endswith("nothing was published."))

    def test_log_keeps_only_recent_fixed_lines(self):
        for index in range(launcher.LOG_LINES + 20):
            launcher.log_event(self.home, "Synthetic event.")
        lines = (self.home / "Library/Logs/token-stats.log").read_text().splitlines()
        self.assertEqual(len(lines), launcher.LOG_LINES)

    def test_install_publish_is_opt_in_and_reversible(self):
        site = self.root / "site"
        site.mkdir()
        (site / "token-stats").touch()
        job = self.home / "Library/LaunchAgents" / (launcher.LABEL + ".plist")
        with patch.object(launcher.subprocess, "run"):
            launcher.install(site, self.home)
            self.assertEqual(plistlib.loads(job.read_bytes())["ProgramArguments"][-1], "--archive-claude")
            launcher.install(site, self.home, publishing=True)
            hourly = plistlib.loads(job.read_bytes())
            self.assertEqual(hourly["ProgramArguments"][-1], "--daily-publish")
            self.assertEqual(hourly["StartCalendarInterval"], {"Minute": 0})
            self.assertTrue(hourly["RunAtLoad"])
            launcher.install(site, self.home)
            daily = plistlib.loads(job.read_bytes())
            self.assertEqual(daily["ProgramArguments"][-1], "--archive-claude")
            self.assertEqual(daily["StartCalendarInterval"], {"Hour": 12, "Minute": 0})


if __name__ == "__main__":
    unittest.main()
