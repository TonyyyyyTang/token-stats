# The Token Almanac

A small personal token-usage almanac: one static HTML file and Python standard
library scripts, with no packages or build tools. Google Fonts supplies EB
Garamond and Cormorant Garamond; all other resources are local.

The grand total combines official Codex lifetime tokens with retained Claude
Code tokens and local Google Antigravity tokens. The dot plate and streaks use their combined daily counts, through
today in Europe/London. Model and effort shares use local logs alone. The edition
follows the system colour scheme until a Day/Night choice is saved locally.
The Forecast uses the last seven days of dated local effort counts, falling
back to the reference text when two effort levels are unavailable. The colophon
uses the latest date in the data.

Plate II uses Sunday-to-Saturday weeks aligned with Plate I, ending in the
current, possibly partial week. Weekly and cumulative views remember their
selection locally. All three views use official Codex daily counts plus retained
Claude daily counts. Local logs supply model and effort attribution where the
day's detail fits its agent's total; the remainder is labelled **Unattributed**.
If local detail exceeds that day's total, the whole agent-day is Unattributed;
counts are never scaled, truncated, or shifted to another date. Local Codex days
without an official bucket contribute no tokens until official counts arrive.
Models name the four largest of all time together with the four largest of this
week and last, at most eight, so new models appear at once; the rest are Others
and Unattributed stays separate. The figures omit any series the shown period
did not use. Each period label shows the exact sum of its selected column.
The figures beneath the chart use the latest column in the selected view:
the current week's counts in Weekly, or running totals in Cumulative. Hovering
or focusing another column shows its figures and an explicit period label.
Axis labels preserve fractional thousands, millions, and billions.
Effort uses `effort_daily` from surviving local logs; lifetime effort totals
are never spread across weeks or presented as measured daily usage. Missing
dated effort history, including retained Claude days, is Unattributed. All three
charts reconcile per day and week. Their final cumulative sum matches the
headline when the official daily buckets cover the official lifetime total.

## Refresh and view

Use macOS, Python 3.9+, and the ChatGPT/Codex desktop app or a `codex` CLI signed
in with your ChatGPT account. The fetcher uses `codex` on PATH when available,
otherwise it finds the CLI bundled inside the desktop app in Applications.
Install the command and automatic Claude archival once, from this folder:

```sh
python3 token-stats --install
```

Open a new terminal, then run this from any folder:

```sh
token-stats
```

Each launch retains Claude history, collects local details, fetches official
Codex usage, validates all aggregates, and opens the refreshed almanac in your
default browser. A failure stops the launch instead of opening stale data.
The lightweight server runs on loopback, reuses its port until logout/restart,
and serves only the HTML and two validated public JSON files. It writes no
request logs. Keep this repository in place after installation.

The installer adds `~/.local/bin` to your zsh PATH and registers the user
LaunchAgent `com.tonytang.token-stats`. It archives Claude daily at noon in the
Mac's local time and when loaded at login; no Codex app, browser, or model run
is needed. With `--install --publish` it instead runs every hour and also
refreshes and publishes the page's data (see *Publish automatically every
hour*). A scheduled run missed during sleep runs after wake. If the Mac is
off or you are logged out, collection resumes when you log in. The job reads
all surviving Claude logs, so you do not need to check usage every day.
It saves only validated daily per-model aggregates, with diagnostics discarded.
Background and interactive runs share a lock to protect the archive.

Without installing, `python3 token-stats` refreshes and opens the page.
For a data-only refresh:

```sh
python3 collect.py --timezone Europe/London --archive-baselines && python3 fetch_usage.py && python3 check_output.py
```

## Data sources

- **Codex profile:** `fetch_usage.py` calls the local `codex app-server` method
  `account/usage/read`, using its existing login. It writes `codex_usage.json`
  containing only `lifetimeTokens`, `peakDailyTokens`, and `dailyUsageBuckets`
  with `startDate` and `tokens`. These official counts supply Codex's contribution
  to the grand total and daily plate. No conversation or model inference is started.
- **Local detail:** `collect.py` writes `stats.json` from Claude Code and Codex
  logs. Claude Code usage from every local account is one `claude` agent: the
  default account's `~/.claude/projects/` (required) plus `projects/` in each
  further config directory `~/.claude-<name>/` (for example `~/.claude-uni/`,
  used by an account launched with `CLAUDE_CONFIG_DIR="$HOME/.claude-uni"`).
  Symlinked config directories and roots that resolve to one already read are
  skipped. Claude's contribution includes retained history. Model and effort tables
  show shares **of local logs since 23 Jul 2026** for the current data, separate
  from official totals. Local Codex counts are never added to the official total.
- **Antigravity:** `collect.py` reads only each conversation's
  `~/.gemini/antigravity/brain/<id>/.system_generated/logs/transcript.jsonl`.
  Each usage row is one model call (`input_tokens`, `output_tokens`,
  `cache_read_tokens`, `model`, `created_at`); output includes thinking and
  cache writes are zero. `transcript_full.jsonl` and the `chunks/` folders
  repeat the same calls and are never read. A call is collapsed only when its
  conversation, step, time, model and counts all match, so retried steps count
  each distinct call. The model's effort suffix (for example `-xhigh`) becomes
  its effort label; Gemini models must match an explicit codename allowlist.
  Calls of type `CHECKPOINT` that log no model, its automatic summaries of long
  conversations, are labelled `checkpoint`; Plate II keeps them Unattributed.
  Antigravity has no official usage service, so its local counts are its total;
  they are not retained once Antigravity deletes a conversation.
- **Effort:** Claude assistant records supply `effort`; Codex turn contexts
  supply `payload.effort` (or
  `payload.collaboration_mode.settings.reasoning_effort`). Counted responses
  contribute once to `effort_totals`. Codex contexts are joined by session and
  turn, including contexts appearing later in a log. Only approved effort
  labels are exported; missing or unrecognized labels become `unknown`.
  Effort counts cover currently surviving logs, with their own share denominator.
  The `effort_daily` rows add the local date to those same deduplicated counters;
  their sums must reconcile with `effort_totals`. Retained Claude model history
  does not manufacture missing effort history.
- **Claude accounts:** `account_totals` splits those same surviving, deduplicated
  Claude records by account under fixed labels: `personal` (`~/.claude/`),
  `school` (`~/.claude-uni/`) and `other` (any further `~/.claude-<name>/`).
  Config directory names are never exported. A message found in more than one
  account's root counts once, for the default account. Its sum must equal
  Claude's `effort_totals`; retained history has no account. The page names
  non-default accounts' tokens in the grand-total sentence and, when more than
  one account has usage, adds a "Claude Code, by account" list under By Model.

## Retain Claude history

Each collection, and the launcher's daily archival, saves validated daily
per-model Claude counters, from all Claude accounts combined, in the local,
Git-ignored `claude_archive.json`. The first run also retains Claude aggregates
already present in `stats.json`. The published `stats.json` includes this history,
so the page needs no access to the archive.

For each date, merging selects one complete per-model snapshot: fresh rows
replace retained rows when their daily total is at least as large; otherwise
the retained day stays. Equal totals prefer fresh model attribution. Overlapping
days are never added, and counters from different snapshots are never combined.
Repeated runs do not increase totals, and deleting logs cannot lower a retained
daily total. These are the largest observed daily snapshots, not an event ledger:
they cannot recover usage deleted before collection, or exactly combine partial
old logs with late additions. Automatic archival must run before logs are
removed; it cannot recover history already deleted before collection. Keep the
same timezone and retain a backup of this aggregate archive.
The archive stores no message IDs, source paths, or conversation content.
It retains model totals; effort breakdowns remain current-log data.

Official dates are preserved as returned by the service. A missing bucket
contributes no recorded tokens to that day's combined dot; the current day's
official count may be absent. The plate shows recorded usage, not a guarantee
of complete daily coverage. Local log dates use Europe/London, including daylight
saving time. The official interface does not provide model, effort, or
input/output/cache breakdowns. Curiosities use the displayed grand total, including
cache reads, with the stated illustrative length and book-copy conversions.
See the [official usage interface documentation](https://learn.chatgpt.com/docs/app-server#7-token-usage-chatgpt).

## Privacy and validation

The account fetcher keeps raw protocol responses in memory, suppresses server
stderr, and exports only the allowed counts and dates. Credentials, headers,
account identifiers, and other response fields are never printed or exported.
A failed fetch leaves the previous official data file intact.

The collector reads `~/.claude/projects/`, every `~/.claude-<name>/projects/`,
`~/.codex/sessions/`, and
Antigravity transcripts under `~/.gemini/antigravity/brain/` read-only.
`--archive-baselines` also reads `~/.codex/archived_sessions/` to check inherited
fork balances; archive-only Codex usage is excluded. Prompts, responses, code, project
names, source paths, and message identifiers are never printed or exported.
Models must match an explicit provider-identifier allowlist or become `unknown`.

Claude message/request IDs deduplicate resumed copies, including copies in
another account's root. Codex files retain their first session identity;
modern per-turn records take precedence over legacy usage for the same turns, response IDs deduplicate copies, and inherited fork
balances are excluded. Codex detail and effort remain limited to surviving logs.

Local input, output, cache-read, and cache-write counters are disjoint; input
excludes cached input, output includes reasoning, and Codex cache writes are
zero when unreported. Local totals sum these counters.

Both scripts validate before atomically replacing their output. Run
`check_output.py` to validate both public files and the local Claude archive
(when present): unexpected keys, invalid
dates, duplicate JSON keys or buckets, arbitrary strings, negative counts,
noninteger counts, and nonfinite numbers fail with fixed errors that reveal no
source data. Local totals must also reconcile. Official daily sums are not
required to equal lifetime usage because their coverage can differ.

Run the synthetic accounting, protocol, and privacy tests with:

```sh
python3 -B -m unittest -q test_collect test_usage test_almanac test_launcher
```

Tests use no personal logs or live account requests, including synthetic archive
overlap/deletion and effort-attribution cases. `.gitignore` allows only this
README, itself, the scripts/tests, HTML, and the two public aggregate JSON files.
`claude_archive.json` and the launcher's numeric port and lock files remain local
and ignored. The local server never serves them.
The almanac tests execute the page's actual Easter-egg JavaScript using Node.js
when available, or macOS's built-in JavaScript runtime; no packages are needed.

## Publish with GitHub Pages

Refresh and validate the data first. Create an empty GitHub repository, then
replace `YOUR_USERNAME` and `YOUR_REPOSITORY` below (omit `remote add` if set):

```sh
git add .gitignore collect.py fetch_usage.py check_output.py token-stats test_collect.py test_usage.py test_almanac.py test_launcher.py index.html stats.json codex_usage.json README.md
git commit -m "Add personal token usage showcase"
git remote add origin https://github.com/YOUR_USERNAME/YOUR_REPOSITORY.git
git push -u origin main
```

In **Settings → Pages**, choose **Deploy from a branch**, select
**main** and **/(root)**, then save. GitHub shows the published URL.
No build or workflow is needed. See
[GitHub's publishing instructions](https://docs.github.com/en/pages/getting-started-with-github-pages/configuring-a-publishing-source-for-your-github-pages-site).

To update by hand, run the refresh command locally, commit the two updated
aggregate JSON files, and push. The aggregates become public; raw logs and
credentials stay on your computer. Never force-add them to Git.

### Publish automatically every hour

To let the background job publish too (opt-in), install with:

```sh
python3 token-stats --install --publish
```

The same LaunchAgent then runs `token-stats --daily-publish` (the flag keeps its
original name) at the start of every hour and at login. Hours missed while the
Mac sleeps are combined into one run after wake. The public page is therefore
at most about an hour behind the local one. No terminal, Claude session,
browser or model run is needed. Each run:

1. under the shared lock, archives Claude history, runs `collect.py`,
   `fetch_usage.py` and `check_output.py`, and reloads both files through the
   validator;
2. still under the lock, if `stats.json` or `codex_usage.json` changed,
   commits only those two files as `Stats update YYYY-MM-DD HH:MM`
   (Europe/London time), even if other changes are staged;
3. after releasing the lock, fetches `origin` (retrying after 15 and 30
   seconds, since a run just after wake can start before the network is back)
   and pushes to `main`.

Hourly archival is safe: each day keeps its largest complete snapshot, so a
day that grows through the afternoon is replaced, never added twice.

Safety rules:

- A failed collection or validation publishes nothing.
- A failed official fetch (for example, the Codex login has lapsed) keeps the
  last valid `codex_usage.json`. `fetch_usage.py` replaces it only after a
  complete, validated response, and it is validated again with the fresh local
  data, so the Claude and Antigravity figures still publish while the Codex
  figures stay at their last official values.
- It publishes only from `main`, never during a merge or rebase, and pushes only
  when every unpushed commit is a stats commit (`Stats update …`, or an older
  `Daily stats …`) touching only those two files. Your own unpushed commits stop
  the push until you push them; a remote that has moved ahead stops it until
  you pull. It never force-pushes, amends or rebases, so published history is
  never rewritten.
- Offline or failed pushes keep the commits locally; the next run pushes them.

Git runs as `/usr/bin/git` with prompts disabled, so authentication must come
from the macOS keychain credential helper (`credential.helper osxkeychain`,
Git's default on macOS). Push once from a terminal so the keychain holds a
GitHub token; the background job reuses it.

Each run appends exactly one fixed status line to
`~/Library/Logs/token-stats.log` (newest 500 lines, about three weeks of hourly
runs), such as `Published stats update.`, `No change to publish.` or
`Push failed (offline or authentication); will retry next run.` When the
official fetch fails, the same line ends with `Official Codex usage
unavailable; kept the last valid file.` It never records log content, paths or
Git output. To stop publishing but keep daily archival, run
`python3 token-stats --install` again.
