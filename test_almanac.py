#!/usr/bin/env python3
"""Exercise the page's actual chart and Easter-egg JavaScript synthetically."""

import json
import shutil
import subprocess
import unittest
from html.parser import HTMLParser
from pathlib import Path


class MathScript(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.active = False
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.active = dict(attrs).get("id") == "almanac-math"

    def handle_endtag(self, tag):
        if tag == "script":
            self.active = False

    def handle_data(self, data):
        if self.active:
            self.parts.append(data)


class AlmanacMathTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        parser = MathScript()
        parser.feed(Path(__file__).with_name("index.html").read_text(encoding="utf-8"))
        cls.script = "".join(parser.parts)
        if not cls.script.strip():
            raise AssertionError("The page's Easter-egg script is missing.")
        node, osascript = shutil.which("node"), shutil.which("osascript")
        if node:
            cls.command, cls.wrapper = [node], "console.log(JSON.stringify(%s));"
        elif osascript:
            # Pure JavaScript computation only; no application or UI automation.
            cls.command, cls.wrapper = [osascript, "-l", "JavaScript"], "JSON.stringify(%s);"
        else:
            raise unittest.SkipTest("These tests need Node.js or the macOS JavaScript runtime.")

    def evaluate(self, expression):
        result = subprocess.run(
            self.command, input=self.script + "\n" + self.wrapper % expression,
            text=True, capture_output=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, "Synthetic JavaScript execution failed.")
        return json.loads(result.stdout)

    def test_digit_sum_and_grand_title(self):
        self.assertEqual(self.evaluate("[digitSum(18),digitSum(20),digitSum(0),grandTitle(18),grandTitle(20),numberWords(135)]"), [
            9, 2, 0, "Divisible by nine: its digits sum to nine.",
            "Its digits sum to two.", "one hundred and thirty-five",
        ])

    def test_claude_accounts_use_fixed_labels_and_phrases(self):
        stats = {"account_totals": [
            {"agent": "claude", "account": "school", "total": 7},
            {"agent": "claude", "account": "personal", "total": 90},
            {"agent": "claude", "account": "other", "total": 3},
        ]}
        self.assertEqual(self.evaluate(f"[claudeAccounts({json.dumps(stats)}), accountPhrases(claudeAccounts({json.dumps(stats)}))]"), [
            [{"account": "personal", "name": "Personal", "tokens": 90},
             {"account": "school", "name": "School", "tokens": 7},
             {"account": "other", "name": "Other", "tokens": 3}],
            [[7, " of them on the school account"], [3, " on other accounts"]],
        ])
        self.assertEqual(self.evaluate("[accountPhrases(claudeAccounts({})), accountPhrases(claudeAccounts({account_totals:[{agent:'claude',account:'personal',total:5}]}))]"), [[], []])
        for bad in ("{agent:'claude',account:'uni',total:1}", "{agent:'codex',account:'school',total:1}",
                    "{agent:'claude',account:'school',total:-1}"):
            self.assertEqual(self.evaluate(f"(() => {{ try {{ claudeAccounts({{account_totals:[{bad}]}}); return 'accepted'; }} catch {{ return 'rejected'; }} }})()"), "rejected")

    def test_nearest_power_uses_numeric_distance_and_percentage_of_power(self):
        values = self.evaluate("[nearestPowerOfTwo(100),nearestPowerOfTwo(150),nearestPowerOfTwo(8),nearestPowerOfTwo(6),nearestPowerOfTwo(0)]")
        self.assertEqual(values, [
            {"exponent": 7, "power": 128, "percent": 21.875, "direction": "shy of"},
            {"exponent": 7, "power": 128, "percent": 17.1875, "direction": "above"},
            {"exponent": 3, "power": 8, "percent": 0, "direction": "exact"},
            {"exponent": 2, "power": 4, "percent": 50, "direction": "above"},
            None,
        ])

    def test_peak_title_rounding_and_spelled_exponent(self):
        self.assertEqual(self.evaluate("[peakTitle(100),peakTitle(150),peakTitle(8),peakTitle(129397694),peakTitle(0)]"), [
            "Some 21.9 per cent shy of two to the seventh.",
            "Some 17.2 per cent above two to the seventh.",
            "Exactly two to the third.",
            "Some 3.6 per cent shy of two to the twenty-seventh.",
            "",
        ])

    def test_prime_and_triangular_checks(self):
        self.assertEqual(self.evaluate("[0,1,2,6,21,28,49].map(n => [isPrime(n),isTriangular(n)])"), [
            [False, True], [False, True], [True, False], [False, True],
            [False, True], [False, True], [False, False],
        ])

    def test_streak_rule_precedence(self):
        self.assertEqual(self.evaluate("[21,7,28,6,8,0].map(streakTitle)"), [
            "Three weeks exactly, and the sum of the faces of a die.",
            "A prime, as streaks ought to be.",
            "Four weeks exactly.",
            "A triangular number.", "", "",
        ])

    def test_growth_last_cumulative_column_equals_all_weekly_values_per_series(self):
        result = self.evaluate("""(() => {
          const rows = [
            ['2026-02-21','A',1000], ['2026-02-28','A',3],
            ['2026-03-01','A',7], ['2026-03-07','B',5],
            ['2026-03-08','A',11], ['2026-03-09','B',13],
            ['2026-04-04','B',17], ['2026-04-05','A',19],
            ['2026-04-06','A',2000], ['2026-03-01','unlisted',3000]
          ].map(([date,series,tokens]) => ({date,series,tokens}));
          const series = ['A','B','C'];
          const weekly = growthColumns(rows, series, '2026-02-22', '2026-04-05');
          const cumulative = growthColumns(rows, series, '2026-02-22', '2026-04-05', true);
          return { weekly, cumulative, sums: series.map((_, i) => weekly.reduce((sum, column) => sum + column.values[i], 0)) };
        })()""")
        self.assertEqual([column["date"] for column in result["weekly"]], [
            "2026-02-22", "2026-03-01", "2026-03-08", "2026-03-15",
            "2026-03-22", "2026-03-29", "2026-04-05",
        ])
        self.assertEqual([column["values"] for column in result["weekly"]], [
            [3, 0, 0], [7, 5, 0], [11, 13, 0], [0, 0, 0],
            [0, 0, 0], [0, 17, 0], [19, 0, 0],
        ])
        self.assertEqual(result["cumulative"][-1]["values"], result["sums"])
        self.assertEqual(result["sums"], [40, 35, 0])
        self.assertEqual(result["cumulative"][3]["values"], [21, 18, 0])

    def test_growth_anchors_sunday_and_includes_only_elapsed_days(self):
        self.assertEqual(self.evaluate("growthColumns([{date:'2026-11-05',series:'A',tokens:9},{date:'2026-11-06',series:'A',tokens:99}], ['A'], '2026-11-04', '2026-11-05')"), [
            {"date": "2026-11-01", "values": [9]},
        ])
        self.assertEqual(self.evaluate("growthColumns([], ['A'], '2026-11-01', '2026-11-05', true)"), [
            {"date": "2026-11-01", "values": [0]},
        ])

    @staticmethod
    def attribution_fixture():
        # Deliberately incomplete local attribution, with one conflicting day.
        stats = {
            "daily": [
                {"date": "2026-10-25", "agent": "codex", "model": "model-a", "total": 30},
                {"date": "2026-10-25", "agent": "codex", "model": "unknown", "total": 10},
                {"date": "2026-11-01", "agent": "codex", "model": "model-a", "total": 25},
                {"date": "2026-11-01", "agent": "codex", "model": "model-b", "total": 5},
                {"date": "2026-11-02", "agent": "codex", "model": "model-a", "total": 5},
                {"date": "2026-11-03", "agent": "codex", "model": "model-a", "total": 9},
                {"date": "2026-10-25", "agent": "claude", "model": "model-c", "total": 12},
                {"date": "2026-11-01", "agent": "claude", "model": "model-c", "total": 8},
            ],
            "effort_daily": [
                {"date": "2026-10-25", "agent": "codex", "effort": "high", "total": 30},
                {"date": "2026-10-25", "agent": "codex", "effort": "unknown", "total": 10},
                {"date": "2026-11-01", "agent": "codex", "effort": "high", "total": 30},
                {"date": "2026-11-02", "agent": "codex", "effort": "high", "total": 5},
                {"date": "2026-11-03", "agent": "codex", "effort": "high", "total": 9},
                {"date": "2026-10-25", "agent": "claude", "effort": "medium", "total": 5},
            ],
        }
        usage = {"dailyUsageBuckets": [
            {"startDate": "2026-10-25", "tokens": 100},
            {"startDate": "2026-10-26", "tokens": 50},
            {"startDate": "2026-11-01", "tokens": 20},
            {"startDate": "2026-11-02", "tokens": 0},
        ]}
        return stats, usage

    def test_growth_attribution_conserves_each_day_week_and_cumulative_total(self):
        stats, usage = self.attribution_fixture()
        result = self.evaluate("""(() => {
          const [stats, usage] = %s;
          const before = JSON.stringify([stats, usage]);
          const groups = ['model', 'effort', 'agent'].map(group => {
            const rows = growthRows(stats, usage, group);
            const series = [...new Set(rows.map(row => row.series))];
            const weekly = growthColumns(rows, series, '2026-10-25', '2026-11-05');
            const cumulative = growthColumns(rows, series, '2026-10-25', '2026-11-05', true);
            return {group, rows, weekly, cumulative,
              sums: series.map((_, i) => weekly.reduce((sum, column) => sum + column.values[i], 0))};
          });
          return {groups, unchanged: before === JSON.stringify([stats, usage])};
        })()""" % json.dumps([stats, usage]))
        self.assertTrue(result["unchanged"])
        expected_series = {
            "model": {"model-a": 30, "model-c": 20, "Unattributed": 140},
            "effort": {"high": 30, "medium": 5, "Unattributed": 155},
            "agent": {"Codex": 170, "Claude Code": 20},
        }
        for group in result["groups"]:
            with self.subTest(group=group["group"]):
                days, series = {}, {}
                for row in group["rows"]:
                    self.assertGreaterEqual(row["tokens"], 0)
                    self.assertIsInstance(row["tokens"], int)
                    if row["tokens"]:
                        days[row["date"]] = days.get(row["date"], 0) + row["tokens"]
                        series[row["series"]] = series.get(row["series"], 0) + row["tokens"]
                self.assertEqual(days, {"2026-10-25": 112, "2026-10-26": 50, "2026-11-01": 28})
                self.assertEqual(series, expected_series[group["group"]])
                self.assertEqual([sum(column["values"]) for column in group["weekly"]], [162, 28])
                self.assertEqual([sum(column["values"]) for column in group["cumulative"]], [162, 190])
                self.assertEqual(group["cumulative"][-1]["values"], group["sums"])

    def test_growth_missing_effort_history_is_unattributed(self):
        stats, usage = self.attribution_fixture()
        del stats["effort_daily"]
        rows = self.evaluate("growthRows(%s, %s, 'effort')" % (json.dumps(stats), json.dumps(usage)))
        self.assertEqual(sum(row["tokens"] for row in rows), 190)
        self.assertTrue(all(row["series"] == "Unattributed" for row in rows if row["tokens"]))
        self.assertEqual(self.evaluate("['model','effort','agent'].map(group => growthRows({daily:[]}, {dailyUsageBuckets:[]}, group))"), [[], [], []])

    def test_growth_complete_attribution_keeps_exact_counts(self):
        stats = {
            "daily": [
                {"date": "2026-11-01", "agent": "codex", "model": "model-a", "total": 7},
                {"date": "2026-11-01", "agent": "claude", "model": "model-c", "total": 3},
            ],
            "effort_daily": [
                {"date": "2026-11-01", "agent": "codex", "effort": "high", "total": 7},
                {"date": "2026-11-01", "agent": "claude", "effort": "low", "total": 3},
            ],
        }
        usage = {"dailyUsageBuckets": [{"startDate": "2026-11-01", "tokens": 7}]}
        results = self.evaluate("['model','effort'].map(group => growthRows(%s, %s, group))" % (json.dumps(stats), json.dumps(usage)))
        for rows, expected in zip(results, [{"model-a": 7, "model-c": 3}, {"high": 7, "low": 3}]):
            self.assertEqual({row["series"]: row["tokens"] for row in rows if row["tokens"]}, expected)

    def test_growth_counts_antigravity_local_totals_in_every_view(self):
        stats = {
            "daily": [
                {"date": "2026-11-01", "agent": "claude", "model": "claude-opus-5-5", "total": 3},
                {"date": "2026-11-01", "agent": "antigravity", "model": "gemini-4-neon", "total": 5},
                {"date": "2026-11-02", "agent": "antigravity", "model": "claude-opus-5-5", "total": 4},
            ],
            "effort_daily": [
                {"date": "2026-11-01", "agent": "antigravity", "effort": "xhigh", "total": 5},
                {"date": "2026-11-02", "agent": "antigravity", "effort": "high", "total": 4},
            ],
        }
        usage = {"dailyUsageBuckets": [{"startDate": "2026-11-01", "tokens": 7}]}
        results = self.evaluate("['model','effort','agent'].map(group => growthRows(%s, %s, group))" % (json.dumps(stats), json.dumps(usage)))
        expected = [
            {"claude-opus-5-5": 7, "gemini-4-neon": 5, "Unattributed": 7},
            {"xhigh": 5, "high": 4, "Unattributed": 10},
            {"Codex": 7, "Claude Code": 3, "Antigravity": 9},
        ]
        for rows, want in zip(results, expected):
            totals = {}
            for row in rows:
                totals[row["series"]] = totals.get(row["series"], 0) + row["tokens"]
            self.assertEqual(totals, want)

    def test_checkpoints_are_named_within_unknown_effort_and_conserve_tokens(self):
        def named(efforts, tokens):
            return dict(self.evaluate("[...nameCheckpoints(new Map(%s), %d)]" % (json.dumps(efforts), tokens)))
        self.assertEqual(named([["high", 9], ["unknown", 5]], 5), {"high": 9, "checkpoint": 5})
        self.assertEqual(named([["high", 9], ["unknown", 5]], 3), {"high": 9, "checkpoint": 3, "unknown": 2})
        self.assertEqual(named([["unknown", 5]], 8), {"checkpoint": 5})
        self.assertEqual(named([["high", 9]], 0), {"high": 9})

    def test_growth_checkpoints_have_no_known_model(self):
        stats = {"daily": [{"date": "2026-11-01", "agent": "antigravity", "model": "checkpoint", "total": 4}]}
        self.assertEqual(self.evaluate("growthRows(%s, {dailyUsageBuckets:[]}, 'model')" % json.dumps(stats)),
                         [{"date": "2026-11-01", "series": "Unattributed", "tokens": 4}])

    def named_models(self, rows, today):
        data = [{"date": day, "series": name, "tokens": tokens} for day, name, tokens in rows]
        return self.evaluate("growthNamedModels(%s, %s)" % (json.dumps(data), json.dumps(today)))

    def test_growth_names_recent_models_beside_the_largest_of_all_time(self):
        old = [("2026-11-02", name, tokens) for name, tokens in
               (("a", 900), ("b", 800), ("c", 700), ("d", 600), ("e", 500))]
        # 2026-12-26 is a Saturday: the window opens on Sunday 13 December.
        rows = old + [("2026-12-12", "early", 90), ("2026-12-13", "new", 50),
                      ("2026-12-26", "newer", 10), ("2026-12-26", "Unattributed", 5000),
                      ("2026-12-27", "future", 9999), ("2026-12-26", "idle", 0)]
        self.assertEqual(self.named_models(rows, "2026-12-26"), ["a", "b", "c", "d", "new", "newer"])
        # Once a small model falls out of the window it returns to Others.
        settled = [row for row in rows if row[1] != "future"]
        self.assertEqual(self.named_models(settled, "2027-01-10"), ["a", "b", "c", "d"])

    def test_growth_named_models_never_exceed_the_eight_fills(self):
        rows = [("2026-11-02", "old%d" % i, 1000 + i) for i in range(6)]
        rows += [("2026-12-26", "new%d" % i, 10 + i) for i in range(6)]
        named = self.named_models(rows, "2026-12-26")
        self.assertEqual(named, ["old5", "old4", "old3", "old2", "new5", "new4", "new3", "new2"])
        self.assertEqual(self.named_models([], "2026-12-26"), [])

    def test_growth_axis_rounds_up_to_clean_maximum(self):
        self.assertEqual(self.evaluate("[0,1,2,3,5,6,20,21,238353421].map(growthMaximum)"),
                         [1, 1, 2, 3, 5, 6, 20, 25, 250000000])

    def test_growth_legend_uses_selected_view_and_caps_partial_week(self):
        result = self.evaluate("""(() => {
          const rows = [
            ['2026-10-26','A',10], ['2026-11-01','A',3],
            ['2026-11-01','B',4], ['2026-11-05','A',2],
            ['2026-11-05','B',5]
          ].map(([date,series,tokens]) => ({date,series,tokens}));
          const weekly = growthColumns(rows, ['A','B'], '2026-10-18', '2026-11-05');
          const cumulative = growthColumns(rows, ['A','B'], '2026-10-18', '2026-11-05', true);
          return { weekly: growthLegend(weekly, '2026-11-05'),
                   cumulative: growthLegend(cumulative, '2026-11-05') };
        })()""")
        self.assertEqual(result["weekly"], {
            "start": "2026-11-01", "end": "2026-11-05", "values": [5, 9],
        })
        self.assertEqual(result["cumulative"], {
            "start": "2026-11-01", "end": "2026-11-05", "values": [15, 9],
        })
        # A changes across views; B has only current-week usage and correctly agrees.
        self.assertNotEqual(result["weekly"]["values"][0], result["cumulative"]["values"][0])
        self.assertEqual(result["weekly"]["values"][1], result["cumulative"]["values"][1])

    def test_growth_legend_selects_old_and_zero_weeks_without_fallback(self):
        result = self.evaluate("""(() => {
          const columns = growthColumns([
            {date:'2026-10-26',series:'A',tokens:10},
            {date:'2026-11-05',series:'A',tokens:5}
          ], ['A','B'], '2026-10-18', '2026-11-05');
          const zero = growthLegend(columns, '2026-11-05', 0);
          const old = growthLegend(columns, '2026-11-05', 1);
          const copy = growthLegend(columns, '2026-11-05', 0);
          copy.values[0] = 999;
          return { zero, old, original: columns[0].values };
        })()""")
        self.assertEqual(result, {
            "zero": {"start": "2026-10-18", "end": "2026-10-24", "values": [0, 0]},
            "old": {"start": "2026-10-25", "end": "2026-10-31", "values": [10, 0]},
            "original": [0, 0],
        })

    def test_growth_legend_has_no_values_for_missing_columns(self):
        self.assertEqual(self.evaluate("""(() => {
          const columns = [{date:'2026-11-01',values:[5]}];
          return [growthLegend([], '2026-11-05'),
            ...[-1, 1, 0.5].map(index => growthLegend(columns, '2026-11-05', index))];
        })()"""), [None, None, None, None])

    def test_growth_axis_labels_preserve_fractional_ticks(self):
        self.assertEqual(self.evaluate("[2500,1250,1.25e9,750e6,0,.5].map(growthAxisLabel)"),
                         ["2.5k", "1.25k", "1.25B", "750M", "0", "0.5"])
        self.assertEqual(self.evaluate("""(() => {
          const top = growthMaximum(2100);
          return [growthAxisLabel(top), growthAxisLabel(top / 2)];
        })()"""), ["2.5k", "1.25k"])


if __name__ == "__main__":
    unittest.main()
