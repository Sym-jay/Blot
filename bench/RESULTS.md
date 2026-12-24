# Bench results

Measured 2026-10-30 with `blot bench`, on Windows 11, Python 3.12.

## Cases: 33/33 correct

| Check | Cases | Precision | Recall |
|---|---|---|---|
| removed-fix | 24 (16 warn, 8 quiet) | 100% | 100% |
| readded-bug | 6 (4 warn, 2 quiet) | 100% | 100% |
| forgot-related-file | 3 (3 quiet) | n/a | n/a |

A quiet case now fails if its scripted edit can't be applied (it used to pass without running).

The 21 cases added in this round are real commits from the labelled replays below: each one replays
that commit's own hunk on its parent. Quiet cases pin the noise patterns fixed here so they stay fixed.

## Replay: last 500 non-merge commits of 5 repos, every warning labelled

Each commit is checked as if it were being committed at that moment, using only the history before
it. Every warning was then labelled by hand as **useful** or **noise** (rules in
[README.md](README.md#labels-precision-you-can-re-measure)); the labels live in [`labels/`](labels/),
so these numbers can be re-measured after any rule change. "Before" is Blot 0.4.0; "after" is this
release.

| Repo | Labelled at | Commits | Warnings / 10 commits, before → after | Precision, before → after |
|---|---|---|---|---|
| pallets/flask | `d086db856` | 500 | 0.10 → **0.08** | 3/5 (60%) → **3/4 (75%)** |
| psf/requests | `611c6162c` | 500 | 0.16 → **0.16** | 2/8 (25%) → **2/8 (25%)** |
| expressjs/express | `0dee2c52c` | 498 | 0.18 → **0.18** | 5/9 (56%) → **5/9 (56%)** |
| django/django | `79502d084` | 497 | 1.29 → **1.19** | 40/64 (63%) → **40/59 (68%)** |
| facebook/react | `9ffcb463b` | 483 | 1.26 → **0.60** | 7/61 (11%) → **7/29 (24%)** |
| **All** | | 2,478 | 0.59 → **0.44** | 57/147 (39%) → **57/109 (52%)** |

The rule changes removed 38 warnings, all of them labelled noise; no useful warning was lost.

**Against the PRD targets:** at most 1 warning per 10 commits is met everywhere except Django (1.19).
Precision of 80% is **not** met: 52% overall, 68% on Django, where most warnings are fixes touching
code from earlier fixes and CVEs.

### What a useful warning looks like

- Django `8fd29079e` relaxed the POST permission check that the CVE-2019-19118 fix added.
- Django `7ff7fcc05` redid the `parse_header_parameters` simplification that an earlier commit had
  reverted as a bug (#36520). Both `removed-fix` and `readded-bug` fired.
- Flask `cabda59` changed `bp_subdomain is None` to `is not None` on a line from fix #4834; a later
  commit had to fix the behaviour.
- Express `697547cd` reverted the CVE-2024-51999 patch. That revert was deliberate (the advisory,
  GHSA-pj86-cfqh-vqx6, was later withdrawn), so it is useful as "a security fix is being undone",
  not as a caught regression.

### Noise this release removed

| Noise (warnings) | Fix |
|---|---|
| React feature-flag forks, per-bundler and per-platform copies of one file (27) | co-change skips variants: same name stem and extension (`ReactFeatureFlags.native-fb.js` ↔ `ReactFeatureFlags.js`); `foo.c` ↔ `foo.h` still pair |
| deleting a whole file (4) | `removed-fix` skips deleted files |
| commits cited as fixes that weren't: `Fixed #21189: Cleaned up ...`, `Fixed #12882 - Moved ...`, `[DevTools] upgrade to Manifest V3`, `Change Flask.__init__ to accept ...`, error-message wording (6) | `Fixed #N:` / `Fixed #N -` ticket styles judged by their description; cleanups count as refactors; `[Tag]` prefixes and "change" subjects count as features; error messages are routine |
| docstrings with `backticks` or (asides) (1) | they count as prose |

### Since 0.6.0: real docstrings (#40, by @Sandro850)

`removed-fix` now parses the old Python file (`ast`, only when a warning is already on its way) and skips
lines inside real module, class and function docstrings. That removed one Django noise warning. It also
exposed two of **our** labels as wrong: in Flask `c2705ffd` and Django `ebcb13b3`, the warning used to point at
a docstring line, but the same change also edits the fix's code (Flask's `copy()` passing
`session=self.session`, from fix #2935; Django's `isinstance(normalized, (dict, str))` check, from the
CVE-2026-15307 fix). Now the warning points at the code, and both are relabelled useful.

| Repo | Before | After |
|---|---|---|
| pallets/flask | 3/4 (75%) | **4/4 (100%)** |
| django/django | 40/59 (68%) | **41/58 (71%)** |
| requests, Express, React | unchanged | unchanged |
| **All five** | 57/109 (52.3%) | **59/108 (54.6%)** |

### Since 0.7.0: a structural matcher (#45, by @Sandro850)

`removed-fix` decides whether a removed line survives among the added lines (`KeptLines`). The old
matcher accepted any inserted token outside `_LOGIC`, which flagged an appended keyword argument (it
inserts `=`) but let real edits through: `value` → `value.strip()`, arguments inserted mid-list,
matches stitched across hunks. The new matcher is structural: the fix's existing arguments stay token
for token, new arguments may only be appended to that same call (a `def` only gains parameters with a
default), and anything it can't verify counts as an edit.

| Repo | Before | After |
|---|---|---|
| pallets/flask | 4/4 (100%) | 4/4 (100%) |
| psf/requests | 2/8 (25%) | 2/10 (20%) |
| expressjs/express | 5/9 (56%) | 5/9 (56%) |
| django/django | 41/58 (71%), 1.17 / 10 commits | 49/71 (69%), 1.43 / 10 commits |
| facebook/react | 7/29 (24%) | 9/30 (30%) |
| **All five** | 59/108 (54.6%) | **69/124 (55.6%)** |

The three #36 noise warnings are gone and no useful warning was lost. The stricter matcher adds 19
warnings (10 useful, e.g. two Django CVE fixes whose code gained `.strip()`; 9 noise). Re-measured
independently on all five repos before merging. Cost: Django is further over the ≤ 1 / 10 target.

### Noise still there (55 warnings)

| Pattern | Warnings | Why there's no rule yet |
|---|---|---|
| co-change partner not needed (React) | 9 | **0 of 45 co-change warnings across all five repos were useful.** See below. |
| renames, equivalent API swaps (`substr` → `slice`, `req.connection` → `req.socket`) | 11 | a rename and a switch to a different variable look the same on one line |
| formatter reflows with f-strings, joined lines or re-split strings (requests' Black commit) | 6 | dropping parentheses can change precedence |
| deleting a legacy module or feature in pieces (React) | 6 | intentional, but only the commit message says so |
| colour-only template changes (Django's dark mode, `3d34265d`) | 5 | the line really changed; only a reader knows it's cosmetic |
| other: code moved to another file, fix behaviour kept while restructuring, generic re-added lines | 18 | case by case |

**`forgot-related-file` has shown no useful warning yet**: 0/45 before this release, 0/9 after. It
became opt-in after 0.7.3 (see below).

## Does `--github` help? (measured 2026-11-01)

`blot bench --replay 500 --github` reads issue and PR labels the way `blot index --github` does.
Flask, requests, Express and React track bugs on GitHub; Django's GitHub Issues are off (it uses
Trac), so it is unchanged. New warnings were labelled with the same rules.

| Repo | Without `--github` | With `--github` | Commits re-judged by labels |
|---|---|---|---|
| pallets/flask | 3/4 (75%) | 3/4 (75%) | 0 |
| psf/requests | 2/8 (25%) | **4/10 (40%)** | 15 upgraded |
| expressjs/express | 5/9 (56%) | 5/9 (56%) | 25 upgraded |
| facebook/react | 7/29 (24%) | **12/40 (30%)** | 154 upgraded, 4 demoted |
| **All five, with Django** | 57/109 (52.3%) | **64/122 (52.5%)** | |

**`--github` doesn't raise precision; it finds more useful warnings** (7 more, with 5 more noise).
Labels almost never demote a commit (4 of ~3,200 issues and PRs looked up). What they do is
upgrade commits like `ReactDOM: Fix missing form data ... (#28056)`, which Blot rates as unclear
without labels: "Fix" isn't at the start, and there's no "fixes #N" or strong defect word. 

Caveat: labels are read as they are today, so a label added after a commit was made counts too.

### Tried and dropped: "a fix word plus a PR number" (2026-11-01)

Could a rule do offline what the `bug` label does? Rule tried: a fix word anywhere in the subject
plus an issue or PR number makes a commit a fix. It added **85 warnings** (React went from 0.60 to
1.95 per 10 commits), because almost every React and Express subject ends in its PR number. Of 46
labelled (all of requests' and Express's, 20 of React's), **10 were useful (22%)**. Most were
`fix(deps): …@^2.0.0` bumps, "Fix Flow type" commits and import lines. Overall precision would fall
from 52% to about 39%, so the rule was not kept. Its 46 labels stay in `labels/` for any narrower
attempt. A label written by a maintainer says more than a keyword can.

### Tried and dropped: tracing past unchanged lines (2026-11-18)

**The gap.** At Flask HEAD, `blot why` and `blot map src/flask/ctx.py` don't link `copy()` to fix
#2935 (`e08bcf9`). Blame stops at `c2705ffd` ("merge app and request context"), and tracing only goes
past commits classified as refactors.

**Diagnosis: `c2705ffd` really rewrote those lines.** It changed `request=self.request,` /
`session=self.session,` to `request=self._request,` / `session=self._session,` (the session became
a lazy property backed by `_session`), dropped `environ=self.request.environ,`, and changed the
signature to `def copy(self) -> te.Self:`. `git blame -w -M -C -C` also stops at `c2705ffd`. No
normalized or KeptLines match exists in the parent, so no rule of the form "the line survived
unchanged" can reach #2935 here. The fix's intent survives; its tokens don't. Replay already warns on
`c2705ffd` itself (labelled useful), which is when it matters most.

**Rule tried anyway, to measure it:** when blame lands on a non-refactor commit that removed a line
from the same file with the same normalized text (or one the line only reformats, per `KeptLines`),
hop to the parent like a refactor hop, within `MAX_HOPS`.

| Repo | Warnings | Precision, before → with the rule | Lost (useful) | New (useful) |
|---|---|---|---|---|
| pallets/flask | 4 → 4 | 4/4 → 3/4 | 1 (1) | 1 (0) |
| psf/requests | 8 → 9 | 2/8 → 2/9 | 0 | 1 (0) |
| expressjs/express | 9 → 7 | 5/9 → 4/7 | 2 (1) | 0 |
| django/django | 58 → 58 | 41/58 → 40/58 | 4 (2) | 4 (1) |
| facebook/react | 29 → 28 | 7/29 → 7/28 | 1 (0) | 0 |
| **All five** | **108 → 106** | **59/108 (54.6%) → 56/106 (52.8%)** | **8 (4)** | **6 (1)** |

It loses useful warnings because `KeptLines` treats an inserted call as cosmetic, so the rule hops
past fixes that wrapped a value. Express `76eaa32` changed `this.set('Location', loc)` to
`this.set('Location', encodeUrl(loc))`, so the warning on the later open-redirect fix
(`0867302dd`) disappeared. Flask lost the `c2705ffd` warning: `e08bcf9` only added a comma to
`request=self.request`, and the line it did add, `session=self.session`, gained a trailing comma
in Black's `025589ee`, which the exact-match refactor hop can't follow. The one useful new warning
is Django `1b4d021b6`. Cost: `blot check` on the Flask demo went from ~470 to ~485 ms (median of 6),
and `blot map src/flask/app.py` from 1.4 s to 3.5 s.

An **exact-text-only variant** (no `KeptLines`) changed **no warning** on any of the five repos and still cost ~35 ms per check. Neither version was kept. The six new warnings stay
labelled in `labels/` (reasons prefixed "trace-past-unchanged experiment"). `tests/test_trace.py`
pins both behaviours: a rewritten line stops the trace, and a fix that wraps a value stays the
explanation.

Two narrower leads came out of this, both unmeasured: let the refactor hop match with `KeptLines`
(Black's trailing commas, as in `025589ee`), and follow renamed attributes (`self.session` →
`self._session`).

### Kept: following Black's trailing commas (#58, by @Sandro850, 2026-11-29)

The first lead, done narrowly. When the refactor hop finds no exact match, it now checks whether the
line differs only by a trailing comma on the last keyword argument of a Python call, and verifies
that the two versions of the file have equal ASTs and that the call is the same call. In Flask, the
`session=self.session` line from fix #2935 can now be followed through Black's `025589ee`.

| | Before | After |
|---|---|---|
| Precision, all five | 69/125 (55.2%) | **70/126 (55.6%)**: one new useful Flask warning, every other warning identical |
| Recall | 12/71 | 12/71: all 137 regression pairs unchanged |

Simpler versions were measured too and gave the same benchmark results, but they could blame the
wrong fix when two identical calls change or swap places in one commit (Sandro found this; the first
version of the PR had the same flaw). The kept version rejects calls whose origin is ambiguous. A
related weakness in the exact-text hop (identical lines that move) predates #58; #62 fixes it (below).

### Kept: a stricter diff parser and corroborated refactor hops (#61, #62, by @Sandro850, 2026-12-05)

Two correctness fixes that change no measured result.

- **#61, diff parser.** Removed lines starting with `-- ` and added lines starting with `++ ` (SQL
  comments, for example) were read as file headers, which shifted every later line number in the file
  and could hide a `removed-fix` warning. The parser now follows the `@@` hunk counts, reads Git's output
  as bytes, and splits rows only on LF.
- **#62, exact refactor hop.** The hop used to take the first removed line with the same normalized
  text, so it could cite a different statement's fix when identical lines moved. It now needs the
  refactor's own diff to back the match: the line was rewritten in the same hunk, or its nearest
  substantive neighbours moved with it. A tie stops the trail at the refactor instead of guessing.
  Among 162 historical hops judged by hand, all 32 wrong ones are gone; 3 correct hops now stop.

| | Before | After #61 and #62 |
|---|---|---|
| Precision, all five | 70/126 (55.6%) | 70/126: every warning identical, re-run independently |
| Recall | 12/71 | 12/71: every verdict identical |
| Flask `blot check` | ~123 ms | ~124 ms |

The cost is in large traces: #62 measured a Django forced check 21% slower and retained memory about
2.5x. A clean A/B of the replays (alternating runs, same machine) found them only 1–2% slower (requests 81 → 83 s, Django 278 → 283 s). Tracked in #63.

### Kept: `forgot-related-file` is opt-in (2026-12-06)

The co-change check never produced a useful warning: 0 of 54 labelled across all five repos (45 before
0.6.0, 9 since, all in React, e.g. a change to one test renderer without its sibling). It is now off
unless listed in `enabled-checks = ["forgot-related-file"]`. Computed from the 0.7.3 replays, since
turning a check off only drops its warnings:

| | Before | After |
|---|---|---|
| Precision, all five | 70/126 (55.6%) | **70/117 (59.8%)** |
| facebook/react | 9/31 (29%), 0.64 / 10 commits, 4.6% of commits | **9/22 (41%), 0.46 / 10 commits, 3.5%** |
| Other four repos | no co-change warnings | unchanged |
| Recall | 12/71 | 12/71: the one recall pair where it warned (React `e9b2028b`) was already a miss outside the model |

`blot guard` already left it out. The check, its config keys and its bench cases stay.

### Tried and dropped: Django's Trac ticket types (2026-12-06)

Django tracks bugs in Trac, so `--github` can't help it. The idea: read each `Fixed #N` ticket's type
from Trac's public CSV export and treat it like a GitHub label (Bug → `bug`, New feature → `feature`,
Cleanup/optimization → `cleanup`), through the same `adjust_for_labels` rule. 17,225 tickets were
looked up (5,444 Bug, 3,955 Cleanup, 1,562 New feature, 4,670 untyped; older `defect`/`enhancement`
types were left unmapped). Measured on the labelled Django replay and the 40 Django recall pairs:

| Django | Now | With ticket types |
|---|---|---|
| Warnings / 10 commits | 1.43 | **2.39** (54 of the 57 new warnings cite Bug tickets) |
| Labelled warnings demoted away | | 9: **5 useful**, 4 noise |
| Recall on target | 10/39 | 10/39 (one miss gained, one hit lost) |

Both halves fail. Demoting loses more useful warnings than noise, because Django files many real fixes
as "Cleanup/optimization" (#36560, "Prevented UpdateCacheMiddleware from caching responses with
no-cache", cost three useful warnings, and #26001 cost a recall hit). Upgrading Bug tickets adds 67%
more warnings to the one repo already over the volume target, for no net recall. Not kept, not even as
an opt-in. A ticket's type says how Django triaged the request, not whether the code is load-bearing.

### Tried and dropped: a per-commit warning budget (2026-11-25)

Idea: show at most N warnings per commit, ranked by strength (strong defect or CVE wording first, then
a linked issue), to bring Django under 1 warning per 10 commits. Simulated on the labelled replays
(after #45), with no new runs:

| Budget | Precision | Django, warnings / 10 commits | Useful warnings hidden |
|---|---|---|---|
| none | 69/124 (55.6%) | 1.43 | 0 |
| 3 | 68/114 (59.6%) | 1.37 | 1 |
| 2 | 65/107 (60.7%) | 1.31 | 4 |
| 1 | 55/89 (61.8%) | 1.09 | 14 |

It doesn't fix the volume: 71 of the 89 commits that warn have a single warning, so Django's rate
comes from many commits warning once (a Django fix often touches an earlier fix, and 69% of those
warnings are useful). It also hides useful warnings, because the ranking can't tell them apart: at a
budget of 2, a requests commit would show two noise warnings and hide its one useful one. The
precision gain is only noise from a few huge commits being cut. Not kept. If anything, long lists
could be collapsed in the output ("+4 more") without dropping a warning.

## A sixth repo: Vite, untuned (measured 2026-12-09)

Every rule above was tuned on the same five repos, and none of them writes conventional commits
(`fix(scope): …`, `feat: …`), the most common style on GitHub. So vitejs/vite was added with no rule
change: the last 500 commits at `e6dcf986d`, every warning labelled with the same rules, and the
regression pairs collected and judged the same way.

| | Vite | Five tuned repos |
|---|---|---|
| Warnings / 10 commits | 0.62 (25 of 497 commits, 5.0%); 0.56 after `playground/` below | 0.08–1.43 |
| Precision | 14/31 (45%); 14/28 (50%) after `playground/` | 70/117 (60%) |
| Recall on target | 1/10 real bugs (1/4 within model) | 12/71 (12/27) |

**Six repos together: precision 84/148 (56.8%), 84/145 (57.9%) after `playground/` and 84/142 (59.2%) after Python reflows below; recall 13/81 on target (13/31, 42%, within model).**

The 17 noise warnings are the familiar kinds, not something new: code moved into a helper or within
the file (5), equivalent rewrites and renames (`find` → `some`, `[].every()`, a lexer API rename;
5), Vite's `playground/` e2e fixtures, which the test-path patterns don't cover (3), deleting dead
code (1), dropping a normalization everywhere (1), a generic re-added line (1), and one `feat(...)`
commit that says "fix #21973" in its subject (1).

**Conventional commits: precision is fine, recall shows a gap.** `fix:` subjects classify sensibly:
the useful warnings all cite them, and only one noise warning came from the commit style. But all
three in-model misses are the same case: a real fix written as `fix: <description>` with no defect
word ("do not shim process with actual object", "do not attempt to transform html requests", "dev mode
reduce unnecessary restart") is severity 1, so changing its lines doesn't warn. In a conventional-commit
repo `fix:` is itself the author's statement that this was a bug. Treating it like `[Bugfix]` (#56)
is the obvious next experiment, measured on all six repos, since it will also add warnings.

### Tried and dropped: conventional `fix:` as a bug-fix marker (2026-12-10)

The experiment above: `fix:` / `fix(scope):` made a commit severity 2 unless its description or scope
was routine (`fix(docs):`, typos), and other conventional types (`feat:`, `perf:`, `chore:`) stopped
counting as fixes even when they said "fix #N". Measured on Vite first, because it's the only repo
with conventional commits:

| Vite | Now | With the rule |
|---|---|---|
| Warnings | 31 | **270** (240 new) |
| Warnings / 10 commits | 0.62 | **5.43**; 24% of commits would warn |
| Real bugs warned | 1/10 | 4/10 (the three misses above, not yet judged on target) |

It caught exactly the three misses it was aimed at, but in a conventional-commit repo almost every
commit is `fix:` or `feat:`, so the type stops telling fixes apart: every line any `fix:` touched
becomes load-bearing. The warning rate is 9x over the ≤ 1 / 10 target, which no precision could
redeem, so the 240 new warnings weren't labelled and the other five repos weren't re-run. Not kept.
A narrower signal would be needed: for example `fix:` plus a linked issue labelled as a bug
(`--github` already does that part).

### `playground/` counts as test code (2026-12-14)

Three of Vite's noise warnings came from `playground/`, the folder of small apps its e2e tests run
against. They're test fixtures, so `playground/*` and `*/playground/*` now join the test-path
patterns (skipped unless `check-tests` is on). Only Vite and React touch such paths in the replayed
window; the other four repos can't change.

| | Before | After |
|---|---|---|
| Vite precision | 14/31 (45%) | **14/28 (50%)**, 0.56 warnings / 10 commits |
| React precision | 9/22 | 9/22 (unchanged) |
| Vite recall | 3/23 culprits warned | 3/23 (unchanged) |
| **Six repos** | 84/148 (56.8%) | **84/145 (57.9%)** |

No useful warning lost.

### Tried and dropped: treating renames as kept lines (2026-12-21)

Renames and equivalent rewrites are the largest group of noise, so two rules were tried. Both skip a
removed line that comes back in the same file with exactly one name swapped for another.

| Extra condition | Labelled warnings it matched | Result |
|---|---|---|
| The same swap on at least two lines | 10 noise, **8 useful** | rejected |
| The name's definition is renamed in the same file | 3 noise, 0 useful | 2 noise warnings gone: 84/145 (57.9%) → 84/143 (58.7%) |

Repeating a swap doesn't make it a rename. `MutableMapping` → `Mapping` (requests), `GeometryField` →
`BaseSpatialField` (Django) and `url` → `urlPath` (Vite) all repeat, and all are real changes to a fix.
Whether the old name disappears from the file doesn't separate them either.

The second rule loses no labelled useful warning and recall on target stays 13/81, but it was still
dropped. It takes about 50 lines of code to remove 2 warnings, both in Django, and it was narrowed
after looking at the labels, so even that gain may not carry over. It also silenced a warning on each
of two Django commits that did cause regressions (`1a8fd5cf75`, `b1ffa9a9d7`); neither warning pointed
at the bug. The third match still warns, at another line of the same fix.

Measured by running the check with the rule on and off on every labelled or recall commit it matches;
it can only silence warnings, so no other commit can change.

### Tried and dropped: raised dependency versions (2026-12-22)

Raising a dependency further than a fix did (`qs` `^6.14.2` → `^6.15.2`, Express `a08da78e6`) can't undo
that fix. A rule for this has to leave out upper bounds, and fixes that lowered or pinned a version to
avoid a bad release, which took about 55 lines. It removed that one warning: 84/145 → 84/144. In 337
recent commits touching `package.json` or `pyproject.toml` across the six repos it changed nothing
else, so it was dropped. The older labels of this kind no longer fire.

### Python reflows count as kept (#48, 2026-12-22)

`KeptLines` compares one removed line at a time, so it can't verify a statement joined onto one line or
a string split somewhere else. For Python there is an exact test: if a statement parses to the same
syntax tree before and after, only its layout changed. `removed-fix` now ignores those lines. Compound
statements are compared by their header, and an `elif` never matches an `if`, which parses the same but
runs differently.

| | Before | After |
|---|---|---|
| requests | 2/10 (20%) | **2/7 (29%)** |
| **Six repos** | 84/145 (57.9%) | **84/142 (59.2%)** |
| Formatting commits outside the replays (8 warnings in 4 of them) | 8 | **1** |

The three warnings gone are the ones #48 lists, all from requests' Black commit `2a6f290b`. No useful
warning is lost and no warning on a known regression changes. The other three warnings on that commit
stay: they rename a variable or switch to f-strings, which are edits.

The formatting commits are a check on code the rule wasn't written for: Flask `025589ee` (4 → 0) and
`524fd0bc` (pyupgrade, 1 → 1), Django `097e3a70c` (2 → 0) and `305757aec` (1 → 0). Three more had no
warnings to begin with.

Measured by running the check with the rule on and off on every replay commit with a warning in a Python
file, and every Django, Flask and requests regression pair. The rule can only silence warnings, and only
in Python files. It took about 40 ms per commit on Django.

## Speed: blaming files in parallel (2026-12-22)

`blot check` should take about 500 ms. On big commits in big repos it took several seconds. Most of
that was `git blame -C`, run once per changed file, one file after another (about 0.3 s each on
React). `removed-fix` now runs each file's first blame side by side, up to 8 at a time, as the
refactor-hop blames already did. Database lookups stay on one thread.

Timed on the 20 slowest commits of the Vite and React replays, `removed-fix` only, old and new
alternating on each commit:

| | Serial (before) | Parallel (after) | Slowest commit |
|---|---|---|---|
| Vite, 20 commits | 25.8 s | **14.2 s** (1.8x) | 3.0 s → 1.4 s |
| React, 20 commits | 36.2 s | **15.9 s** (2.3x) | 10.2 s → 3.1 s |

Every warning is the same on all 40 commits, and the 33 cases still pass. What's left is the blame
itself: a React commit touching 37 files still makes 31 blames, about 2 s even 8 at a time.

The replays looked slower than this because `bench --replay` checks each `readded-bug` match with
`git merge-base --is-ancestor`, to hide fixes newer than the replayed commit. A real `blot check`
never makes that call.

## Speed: `blot map` (#49, 2026-12-24)

Three costs that didn't need paying, none of which changes a result:

- One database lookup per line of the file (1,968 on Flask's `app.py`), now one per commit.
- One `git show` per refactor (17 on `app.py`), now at most 8 calls per hop, several commits each.
- Slow handling of huge diffs: Django's Black commit (15 MB) took 0.45 s to load, now 0.32 s.

Whole command, median of 7 runs, old and new alternating:

| File | Before | After |
|---|---|---|
| Flask `src/flask/app.py` | 1.42 s | **1.24 s** (-13%) |
| Django `django/db/models/sql/query.py` | 2.74 s | **2.35 s** (-14%) |
| Django `django/db/models/query.py` | 2.55 s | **2.21 s** (-13%) |
| requests `src/requests/models.py` | 0.67 s | **0.56 s** (-16%) |

The maps are identical on all 23 files in Flask's `src/flask/`, the 16 biggest in Django and 8 in React.
So are the loaded diffs of 1,389 refactor commits across the six repos.

The rest is git itself. On `app.py` the biggest piece is one 0.4 s blame past the file split. Leaving out
`-C` there would be the obvious cut, but it changes the map of Django's `related_descriptors.py`.

## Recall: real regressions (measured 2026-11-25)

Precision asks "when Blot warns, is it worth reading?". Recall asks the other half: **of the commits
that later turned out to cause a bug, how many did Blot warn on when they were committed?** This is
the first time it has been measured on real history rather than scripted cases.

**Pairs.** [`regressions.py`](regressions.py) reads each reference repo's whole history (at the
labelled heads above) for fix commits that name their culprit by sha: `This reverts commit <sha>`,
Django's `Regression in <sha>.`, "regression introduced by / caused by / broken in <sha>",
`Fixes: <sha>`, and React's `Reverts facebook/react#N` / "regression from #N" (mapped to the one
commit whose subject ends in `(#N)`). From 1,067 references:

| Dropped | Count |
|---|---|
| older than the 40 newest pairs per repo (Django and React only) | 614 |
| culprit already named by an earlier fix | 118 |
| touches no file Blot checks (tests, docs, generated) | 88 |
| sha not found, or not an ancestor of the fix | 45 |
| more than 50 files (the replay's `--max-files`) | 25 |
| culprit is itself a revert (a re-land, not a bug) | 19 |
| merge commit | 16 |
| PR number not mapped to exactly one commit | 5 |
| **kept** | **137** |

**Replay.** Each culprit is checked at its parent with only its ancestors visible, as
`blot bench --replay` does: `_ReplayStore` hides fixes that weren't ancestors, and co-change counts
come from the culprit's own ancestors. Blot's checks were not changed.

**Judgement.** Every pair was judged by hand (notes in [`regressions/`](regressions/)):

- `bug`: did the culprit really cause a bug? A revert counts only if the message, PR, changelog
  or ticket says what broke. 66 of the 137 were reverted for other reasons (wrong branch, flag
  rollouts, design changes, "just kidding"), mostly in requests and React. They are left out.
- `hit-on-target`: Blot warned, and on the code the later fix was about. `hit-elsewhere`: it
  warned, but about something else. To help decide, each warning records `near_fix`: whether
  the fix changed what the culprit wrote in that hunk.
- `miss-gap`: no warning, but the culprit changed a line from a real earlier fix, and a warning
  there would have been on target. `miss-outside`: the bug is outside Blot's model (new code, or
  lines that came from features).

| Repo | Pairs | Real bugs | Warned | On target | Recall, raw | Within Blot's model | Recall within model |
|---|---|---|---|---|---|---|---|
| pallets/flask | 7 | 3 | 0 | 0 | 0/3 | 1 | 0/1 |
| psf/requests | 31 | 4 | 0 | 0 | 0/4 | 2 | 0/2 |
| expressjs/express | 19 | 8 | 1 | 1 | 1/8 (12%) | 2 | 1/2 |
| django/django | 40 | 39 | 17 | 10 | 10/39 (26%) | 19 | 10/19 (53%) |
| facebook/react | 40 | 17 | 1 | 0 | 0/17 | 1 | 0/1 |
| **All** | 137 | **71** | 19 | **11** | **11/71 (15%)** | 25 | **11/25 (44%)** |

"Within Blot's model" = hits + `miss-gap`. Raw recall counts only on-target hits. Counting every
warning, 19/71 (27%) of culprits got one.

**What it means.** Blot catches regressions of one kind: a change that undoes part of an earlier,
recognisable fix. In Django, where every fix says `Fixed #N --` and regressions often rework
recent fixes, 10 of 39 regressions were flagged on the right code. Some of them:

- `0246f4788` deprecated `constant_time_compare()` and replaced its calls added by fixes #34384
  and #32800. The change broke mixed-type callers (#36572, a release blocker) and was reverted.
- `7d9aab8da` moved the `_prepare_related_fields_for_save()` call from fix #29497. The fix for
  #37234 moved it back.
- `821619aa8` simplified away the `hints=` plumbing from fix #13724. The regression (#37300) lost
  instance hints on prefetch querysets.
- Express `2bba69f63` removed the default OPTIONS response from fix 9c87eed. Issue #1690
  ("Default OPTIONS Not Functioning") followed, and the change was reverted.

Of the 8 `hit-elsewhere` warnings, 6 cite a real fix in another file or function. In the other 2,
a generic re-added line (`for field in fields:`) happened to sit in the code the fix changed, but
the cited fix had nothing to do with it.

**Why the rest were missed** (52 real-bug misses):

| Reason | Misses |
|---|---|
| outside the model: changed lines came from features or other non-fix commits | 23 |
| outside the model: the bug is in new code (pure additions, new functions or checks) | 18 |
| **classification: the culprit changed lines from a real fix that Blot didn't recognise as one** | **6** |
| outside the model: build, dependency or CI breakage (`pyproject.toml`, `package.json`, `tox.ini`) | 5 |

All 6 in-model misses are classification gaps, and each fix lacks a fix word:
requests `b149be5` "loosen URL handling for non-native URL schemes", requests `641f461` "Make sure
proxies have their scheme attached.", Express `3afbcd0` "JSON and JSONP default to UTF-8 … Closes
#632", Flask `d4076cf` "strip the ending slash for static_url_path", Django `44dd91e` "Fixed #4015
-- Changed login() and logout() …" (severity 1: "Changed"), and Django `857b104` "Fixed #34619 --
Associated FilteredSelectMultiple elements to their label". No miss was caused by tracing or the
matcher. The Black reformat `9c19aff7` stopped tracing on 5 lines, but each of those culprits was
caught through another line.

React is 0/17. Its regressions were in new code or in lines from feature commits, and most
reverts there are flag rollouts, which have no bug to catch.

Caveats: the newest 40 pairs per repo for Django and React, so fixes from 2025-08 on (Django)
and 2020-08 on (React); a single judge; reverts without a stated reason count as "not a bug", which
may undercount real regressions in requests and React.

```bash
python bench/regressions.py collect --repo <clone> --out bench/regressions/<owner>-<repo>.json  # finds pairs, keeps judgements
python bench/regressions.py run --repo <clone> --file bench/regressions/<owner>-<repo>.json      # replays culprits (Django ~2.5 min)
python bench/regressions.py report bench/regressions/*.json
```

### `--github` on both measures (2026-11-27)

Re-run on today's code (after #45) for the four GitHub-tracked repos, with issue and PR labels
(`blot bench --replay 500 --github`, `regressions.py run --github`). Django is unchanged, since its
GitHub Issues are off.

| | Without `--github` | With `--github` |
|---|---|---|
| Precision, all five | 69/124 (55.6%) | 78/143 (54.5%): +9 useful, +10 noise |
| Real regressions warned on target | 11/71 | 12/71 |

Labels mostly *upgrade* commits (194 upgraded, 4 demoted), so they widen coverage at about the same
precision. The one regression gained is React `553440bd1`: the warning lands on the hunk the later
fix touched, citing `9d67847` "[Bugfix] Dropped updates inside a suspended tree". That fix is
plain from its subject, but without labels Blot misses it because it reads `[Bugfix]` as a project
tag like `[DevTools]`, an offline classification gap worth measuring on its own. `--github` stays an
opt-in, not a default. The 6 new replay warnings are labelled (reasons prefixed "--github replay").

### Kept: explicit bug-fix markers (2026-11-27)

The lead above, measured on both sides. `[Bugfix] Dropped updates …` was rated a feature: the `[Tag]`
skip added for `[DevTools] upgrade …` read `[Bugfix]` as a project tag, then "Dropped" as a feature
verb. Now an explicit marker at the start (`[Bugfix]`, `[Bug fix]`, `[Bug]`, `[Hotfix]`, `[Fix]`,
`Bugfix:`, `Hotfix:`) makes a commit a fix unless it is routine (docs, tests). About 60 commits in the
five repos carry one, almost all in React; Django has none, so its results can't change and it wasn't
re-run.

| | Before | With the rule |
|---|---|---|
| Real regressions warned on target | 11/71 | **12/71 (17%)** |
| Within Blot's model | 11/25 | 12/27 (44%) |
| Precision | 69/124 (55.6%) | 69/125 (55.2%) |

Three React regressions changed. Two were "outside the model" only because their removed lines came
from `Bugfix:` commits that Blot hadn't recognised: `553440bd1` (removing blocking mode) is now
warned on target, since the bug was the removal itself and Blot flags removing code from fix #19164;
`6c4bbc783` now warns, but its revert names no bug location, so it counts as elsewhere, the convention
#53 set for such reverts. `0f1856c49` gained a second warning and stays elsewhere. The one new replay
warning is noise (an assignment chain reflowed). Precision slips by that one warning, but the rule is
narrow and the recall gain is real, so it is kept: the first rule judged on recall as well as
precision.

## Reproduce

```bash
git clone https://github.com/pallets/flask && cd flask && git checkout d086db856
blot bench --replay 500 --labels path/to/Blot/bench/labels/pallets-flask.json
```
