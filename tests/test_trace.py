"""Where tracing must stop. See bench/RESULTS.md, "Tried and dropped: tracing past unchanged lines"."""

from pathlib import Path

import pytest

import blot.trace as trace_module
from blot.checks.removed_fix import RemovedFix
from blot.fixmap import build_map
from blot.git import run_git
from blot.index import build_index
from blot.store import Store
from blot.trace import RefactorOrigins, Trail, trace_lines
from blot.why import explain

from test_checks import run_check, stage

FIX = "Copy current session object in copy() (fixes #2935)"
MERGE = "merge app and request context"


def indexed(repo):
    build_index(str(repo))
    return Store.open(str(repo))


def ctx(session_attr: str, extra: str = "") -> str:
    return (
        "class RequestContext:\n"
        "    def copy(self):\n"
        "        return self.__class__(\n"
        "            self.app,\n"
        f"            session=self.{session_attr},\n"
        "        )\n" + extra
    )


def test_a_rewritten_line_stops_the_trace(make_repo):
    # Flask c2705ffd: `session=self.session,` became `session=self._session,` in a big non-refactor
    # commit. The fix's intent survives, but its tokens don't, so `why` names the rewrite.
    repo = make_repo([
        ("Add contexts", {"ctx.py": "class RequestContext:\n    def copy(self):\n        return self.__class__(\n            self.app,\n        )\n"}),
        (FIX, {"ctx.py": ctx("session")}),
        (MERGE, {"ctx.py": ctx("_session", "\n    @property\n    def session(self):\n        return self._session\n")}),
    ])
    store = indexed(repo)
    _, explained = explain(store, "ctx.py:5")
    (e,) = explained
    assert store.get_commit(e.sha).subject == MERGE
    assert e.via == []


def test_a_fix_that_wraps_a_value_in_a_call_keeps_the_line(make_repo):
    # Express 76eaa32 changed `this.set('Location', loc)` to `this.set('Location', encodeUrl(loc))`.
    # Token-wise the old line survives inside the new one, but the fix is why the line exists:
    # tracing must not hop past it, or the warning on the later open-redirect fix disappears.
    before = "function location(loc) {\n  return this.set('Location', loc);\n}\n"
    after = "function location(loc) {\n  return this.set('Location', encodeUrl(loc));\n}\n"
    repo = make_repo([
        ("Add location", {"response.js": before}),
        ("Encode URL in res.location (fixes #2897)", {"response.js": after}),
    ])
    store = indexed(repo)
    _, explained = explain(store, "response.js:2")
    (e,) = explained
    assert store.get_commit(e.sha).subject.startswith("Encode URL")
    stage(repo, {"response.js": before})
    (finding,) = run_check(RemovedFix(), repo)
    assert "Encode URL" in finding.evidence[0]


def test_traces_black_keyword_comma_to_the_original_fix(make_repo):
    # The opener reflows as in Flask, but the final keyword and closing delimiter stay on
    # their own lines. The later edit changes only the session argument.
    original = "def copy(self):\n    return make(self.app,\n        session=self.session\n    )\n"
    formatted = "def copy(self):\n    return make(\n        self.app,\n        session=self.session,\n    )\n"
    repo = make_repo([
        ("Add contexts", {"ctx.py": "def copy(self):\n    return make(self.app)\n"}),
        (FIX, {"ctx.py": original}),
        ("Reformat with black", {"ctx.py": formatted}),
    ])
    store = indexed(repo)
    fix = run_git(str(repo), "rev-parse", "HEAD^").strip()
    black = run_git(str(repo), "rev-parse", "HEAD").strip()

    assert trace_lines(store, "HEAD", "ctx.py", {4: formatted.splitlines()[3]}) == {
        4: Trail(fix, "ctx.py", 3, [black]),
    }
    _, (explained,) = explain(store, "ctx.py:4")
    assert (explained.sha, explained.via) == (fix, [black])
    (span,) = [span for span in build_map(store, "ctx.py").spans if span.start <= 4 <= span.end]
    assert (span.sha, span.via) == (fix, [black])

    stage(repo, {"ctx.py": formatted.replace("session=self.session", "session=self._session")})
    (finding,) = run_check(RemovedFix(), repo)
    assert (finding.path, finding.line) == ("ctx.py", 4)
    assert finding.evidence[0].startswith(fix[:7])
    assert black[:7] in finding.evidence[1]


ARG = "session=self.session"


def call(argument=ARG, callee="make"):
    return f"{callee}(\n    {argument}\n)\n"


def test_carries_historical_text_to_the_next_hop(make_repo):
    original = call()
    # Git's copy threshold does not credit the argument to the old file on its own.
    repo = make_repo([
        ("Add contexts", {"old.py": "make()\n"}),
        (FIX, {"old.py": original}),
        ("Split out context", {"old.py": "", "ctx.py": original}),
        ("Reformat with black", {"ctx.py": call(ARG + ",")}),
    ])
    store = indexed(repo)
    fix, split, black = [run_git(str(repo), "rev-parse", rev).strip() for rev in ("HEAD^^", "HEAD^", "HEAD")]
    assert trace_lines(store, "HEAD", "ctx.py", {2: ARG + ","}) == {
        2: Trail(fix, "old.py", 2, [black, split]),
    }


def test_traces_removed_comma_after_checking_string_tokens(make_repo):
    arg = 'label="a,b"'
    prefix = 'separator = "a\u2028b"\n'
    repo = make_repo([
        ("Add contexts", {"ctx.py": prefix + "make()\n"}),
        (FIX, {"ctx.py": prefix + call(arg + ",", "créate")}),
        ("Reformat with black", {"ctx.py": prefix + call(arg, "créate")}),
    ])
    store = indexed(repo)
    fix, black = [run_git(str(repo), "rev-parse", rev).strip() for rev in ("HEAD^", "HEAD")]
    assert trace_lines(store, "HEAD", "ctx.py", {3: arg}) == {3: Trail(fix, "ctx.py", 3, [black])}


def test_identical_call_tokens_do_not_establish_an_origin(make_repo):
    # The first call belongs to a feature. The second call supplies the only
    # comma-free text match and has the same tokens as the newly formatted call.
    before = call("k=(v)") + call("k=v")
    after = call("k=v,") + call("k = v")
    repo = make_repo([
        ("Add calls", {"ctx.py": "make()\nmake()\n"}),
        ("Fix crash when k is unset (fixes #1)", {"ctx.py": "make()\n" + call("k=v")}),
        ("Add k to the first call", {"ctx.py": before}),
        ("Reformat with black", {"ctx.py": after}),
    ])
    store = indexed(repo)
    fix, black = [run_git(str(repo), "rev-parse", rev).strip() for rev in ("HEAD^^", "HEAD")]
    assert trace_lines(store, "HEAD^", "ctx.py", {5: "    k=v"}) == {
        5: Trail(fix, "ctx.py", 3, []),
    }
    assert trace_lines(store, "HEAD", "ctx.py", {2: "    k=v,"}) == {
        2: Trail(black, "ctx.py", 2, []),
    }


@pytest.mark.parametrize(("before", "after", "line"), [
    pytest.param("result=value\n", "result=value,\n", 1, id="scalar-tuple"),
    pytest.param("result=(value)\n", "result=(value,)\n", 1, id="singleton-tuple"),
    pytest.param("result=obj[key]\n", "result=obj[key,]\n", 1, id="tuple-subscript"),
    pytest.param(call('label="a"'), call('label="a,"'), 2, id="inside-string"),
    pytest.param("make(\n    mode=one,\n    " + ARG + "\n)\n",
                 "make(\n    mode=two,\n    " + ARG + ",\n)\n", 3, id="changed-sibling-value"),
    pytest.param(call(ARG), call(ARG + ",", "other"), 2, id="changed-callee"),
    pytest.param("make(\n    mode=1,\n    size=2,\n    " + ARG + "\n)\n",
                 "make(\n    size=2,\n    mode=1,\n    " + ARG + ",\n)\n", 4, id="reordered"),
    pytest.param(call(ARG), "make(\n    " + ARG + ",\n    mode=1,\n)\n", 2, id="appended"),
    pytest.param("make(\n    session=(\n        first + second\n    )\n)\n",
                 "make(\n    session=(\n        first + second\n    ),\n)\n", 4, id="multiline-value"),
    pytest.param(call(ARG) + "def invalid(\n", call(ARG + ",") + "def invalid(\n", 2, id="invalid-context"),
    pytest.param("make(\n    session=cached,\n    " + ARG + "\n)\n",
                 "make(\n    session=cached,\n    " + ARG + ",\n)\n", 3, id="duplicate-keyword-syntax"),
    pytest.param(call(ARG) + call(ARG, "other"),
                 call(ARG + ",") + call("session=other.session", "other"), 2, id="duplicate-deletions"),
    pytest.param(call(ARG) + call("session=other.session", "other"),
                 call(ARG + ",") + call(ARG + ",", "other"), 2, id="duplicate-additions"),
    # The only comma-free candidate with the same spacing is from the other call.
    pytest.param(call("session = self.session") + call(ARG, "other"),
                 call(ARG + ",") + call("session = self.session,", "other"), 2, id="distinct-calls"),
    pytest.param("before = " + call(), "after = " + call(ARG + ","), 2, id="changed-statement"),
])
def test_rejects_unverified_comma_origins(make_repo, before, after, line):
    repo = make_repo([
        (FIX, {"ctx.py": before}),
        ("Reformat with black", {"ctx.py": after}),
    ])
    store = indexed(repo)
    black = run_git(str(repo), "rev-parse", "HEAD").strip()
    assert trace_lines(store, "HEAD", "ctx.py", {line: after.splitlines()[line - 1]}) == {
        line: Trail(black, "ctx.py", line),
    }


@pytest.mark.parametrize("path, subject, other", [
    ("ctx.py", "Adjust context call", False),
    ("ctx.txt", "Reformat with black", False),
    ("ctx.py", "Reformat with black", True),
])
def test_requires_a_python_refactor_and_same_file(make_repo, path, subject, other):
    base = {path: "make()\n", "other.py": call()} if other else {path: call()}
    change = {path: call(ARG + ","), "other.py": "make()\n"} if other else {path: call(ARG + ",")}
    repo = make_repo([(FIX, base), (subject, change)])
    store = indexed(repo)
    head = run_git(str(repo), "rev-parse", "HEAD").strip()
    assert trace_lines(store, "HEAD", path, {2: ARG + ","}) == {2: Trail(head, path, 2)}


def test_cross_file_replacement_declines_to_in_place_comma_origin(make_repo):
    repo = make_repo([
        (FIX, {"ctx.py": call(), "other.py": call(ARG + ",")}),
        ("Reformat with black", {"ctx.py": call(ARG + ","), "other.py": "make()\n"}),
    ])
    store = indexed(repo)
    fix, black = [run_git(str(repo), "rev-parse", rev).strip() for rev in ("HEAD^", "HEAD")]

    assert RefactorOrigins(str(repo)).find(black, "ctx.py", 2, ARG + ",") is None
    assert trace_lines(store, "HEAD", "ctx.py", {2: ARG + ","}) == {
        2: Trail(fix, "ctx.py", 2, [black]),
    }


def test_comma_inside_comment_only_matches_through_existing_normalization(make_repo):
    before = ARG + " # retained"
    after = before + ","
    repo = make_repo([(FIX, {"ctx.py": call(before)}), ("Reformat with black", {"ctx.py": call(after)})])
    sha = run_git(str(repo), "rev-parse", "HEAD").strip()
    origins = RefactorOrigins(str(repo))
    assert origins.find(sha, "ctx.py", 2, after) == ("ctx.py", 2)
    assert origins.find_comma(sha, "ctx.py", 2, after) is None


def test_duplicate_heavy_bucket_does_not_load_context(make_repo, monkeypatch):
    before = call() * 128
    after = call(ARG + ",") * 128
    repo = make_repo([(FIX, {"ctx.py": before}), ("Reformat with black", {"ctx.py": after})])
    sha = run_git(str(repo), "rev-parse", "HEAD").strip()
    origins = RefactorOrigins(str(repo))
    assert origins.find(sha, "ctx.py", 2, ARG + ",") is None

    def fail_load(*args):
        pytest.fail("an ambiguous predecessor requested comma context")

    monkeypatch.setattr(RefactorOrigins, "_load_comma_pairs", fail_load)
    for line in range(2, 128 * 3, 3):
        assert origins.find_comma(sha, "ctx.py", line, ARG + ",") is None


def test_comma_cache_reuses_context_and_checks_the_actual_added_row(make_repo, monkeypatch):
    repo = make_repo([
        (FIX, {"ctx.py": call()}),
        ("Reformat with black", {"ctx.py": call(ARG + ",")}),
    ])
    sha = run_git(str(repo), "rev-parse", "HEAD").strip()
    origins = RefactorOrigins(str(repo))
    origins.prefetch([sha, sha])
    commands = []

    read_blob = trace_module.read_blob

    def record_blob(repo, revision, path):
        commands.append((revision, path))
        return read_blob(repo, revision, path)

    monkeypatch.setattr(trace_module, "read_blob", record_blob)
    for _ in range(20):
        assert origins.find(sha, "ctx.py", 2, ARG + ",") is None
        assert origins.find_comma(sha, "ctx.py", 2, ARG + ",") == (2, "    " + ARG)
        assert origins.find_comma(sha, "ctx.py", 3, ARG + ",") is None
        assert origins.find_comma(sha, "ctx.py", 2, "session = self.session,") is None
    assert commands == [(sha + "^", "ctx.py"), (sha, "ctx.py")]


def test_comma_cache_evicts_the_least_recently_used_file_at_eight_entries(make_repo, monkeypatch):
    paths = [f"ctx_{i}.py" for i in range(9)]
    arguments = [f"session=value_{i}" for i in range(9)]
    repo = make_repo([
        (FIX, {path: call(arg) for path, arg in zip(paths, arguments)}),
        ("Reformat with black", {path: call(arg + ",") for path, arg in zip(paths, arguments)}),
    ])
    sha = run_git(str(repo), "rev-parse", "HEAD").strip()
    origins = RefactorOrigins(str(repo))
    origins.prefetch([sha])
    load = origins._load_comma_pairs
    loads = []

    def record_load(commit, path):
        loads.append(path)
        return load(commit, path)

    monkeypatch.setattr(origins, "_load_comma_pairs", record_load)
    for i in (*range(8), 0, 8, 0, 1):
        assert origins.find_comma(sha, paths[i], 2, arguments[i] + ",") == (2, "    " + arguments[i])
    assert loads == [*paths, paths[1]]
    assert len(origins._comma_cache) == 8


def test_missing_comma_context_keeps_attribution_and_is_cached(make_repo, monkeypatch):
    repo = make_repo([(FIX, {"ctx.py": call()}), ("Reformat with black", {"ctx.py": call(ARG + ",")})])
    store = indexed(repo)
    sha = run_git(str(repo), "rev-parse", "HEAD").strip()
    origins = RefactorOrigins(str(repo))
    missing = []

    read_blob = trace_module.read_blob

    def without_blob(repo, revision, path):
        if (revision, path) == (sha + "^", "ctx.py"):
            missing.append(revision)
            raise trace_module.subprocess.CalledProcessError(128, ["git", "show"])
        return read_blob(repo, revision, path)

    monkeypatch.setattr(trace_module, "read_blob", without_blob)
    for _ in range(3):
        assert trace_lines(store, "HEAD", "ctx.py", {2: ARG + ","}, origins=origins) == {
            2: Trail(sha, "ctx.py", 2),
        }
    assert len(missing) == 1


@pytest.mark.parametrize(("before", "after", "line"), [
    pytest.param("make(\n    choice=choose(a=1, *args),\n    " + ARG + "\n)\n",
                 "make(\n    choice=choose(*args, a=1),\n    " + ARG + ",\n)\n", 3,
                 id="argument-order-inside-value"),
    pytest.param(call(ARG).replace("\n)", "\n\n)"), call(ARG + ",").replace("\n)", "\n\n)"),
                 2, id="closing-parenthesis-on-a-later-line"),
])
def test_traces_equivalent_call_layouts(make_repo, before, after, line):
    repo = make_repo([(FIX, {"ctx.py": before}), ("Reformat with black", {"ctx.py": after})])
    store = indexed(repo)
    fix, black = [run_git(str(repo), "rev-parse", rev).strip() for rev in ("HEAD^", "HEAD")]
    assert trace_lines(store, "HEAD", "ctx.py", {line: after.splitlines()[line - 1]}) == {
        line: Trail(fix, "ctx.py", line, [black]),
    }


# Reduced -U0 excerpts retain the competing rows and their original line numbers.
_DJ_FIELDS = "django/db/models/fields/"
_DJ_CSS = "django/contrib/admin/media/css/"
_REACT = "packages/react-dom/src/client/"


@pytest.mark.parametrize("fixture,path,line,text,expected", [
    ("express-80e9ffbf", "lib/router/index.js", 258, "var self = this;", None),
    ("django-005c9fc4", _DJ_FIELDS + "related_descriptors.py", 42,
     "def get_queryset(self, **hints):", (_DJ_FIELDS + "related.py", 579)),
    ("django-005c9fc4", _DJ_FIELDS + "related_descriptors.py", 53,
     "queryset._add_hints(instance=instances[0])", (_DJ_FIELDS + "related.py", 590)),
    ("django-ac0808f7", _DJ_CSS + "base.css", 518,
     "text-align: left;", (_DJ_CSS + "global.css", 514)),
    ("react-b8f82587", _REACT + "ReactDOMRoot.js", 56,
     "tag: RootTag,", (_REACT + "ReactDOM.js", 214)),
    ("react-b8f82587", _REACT + "ReactDOMRoot.js", 57,
     "options: void | RootOptions,", (_REACT + "ReactDOM.js", 215)),
    # Tie-stops: the adjudicated ReactDOM.js origins exist at 663 and 669.
    ("react-b8f82587", _REACT + "ReactDOMRoot.js", 126, "options?: RootOptions,", None),
    ("react-b8f82587", _REACT + "ReactDOMRoot.js", 132, "warnIfReactDOMContainerInDEV(container);", None),
])
def test_historical_exact_origins(fixture, path, line, text, expected, monkeypatch):
    diff = Path(__file__).parent / "fixtures" / "exact_hops" / (fixture + ".diff")
    monkeypatch.setattr(trace_module, "read_git_diff", lambda *args: diff.read_text(encoding="utf-8"))
    assert RefactorOrigins(".").find(fixture, path, line, text) == expected


def test_in_place_match_beats_a_better_moved_block(monkeypatch):
    diff = """--- a/code
+++ b/code
@@ -2,2 +0,0 @@
-context_to_move()
-repeated_statement()
@@ -10 +9,2 @@
-repeated_statement()
+context_to_move()
+repeated_statement()
"""
    monkeypatch.setattr(trace_module, "read_git_diff", lambda *args: diff)
    origins = RefactorOrigins(".")
    assert origins.find("rev", "code", 10, "repeated_statement()") == ("code", 10)


def test_same_file_insertion_and_absent_child_need_corroboration(monkeypatch):
    diff = """--- a/code
+++ b/code
@@ -2,2 +0,0 @@
-context_to_move()
-isolated_statement()
@@ -20,0 +20 @@
+isolated_statement()
@@ -30,0 +30 @@
+context_to_move()
"""
    monkeypatch.setattr(trace_module, "read_git_diff", lambda *args: diff)
    origins = RefactorOrigins(".")
    assert origins.find("rev", "code", 20, "isolated_statement()") is None
    assert origins.find("rev", "code", 31, "isolated_statement()") is None


def test_incomplete_hunk_cannot_supply_a_cross_file_origin(monkeypatch):
    # The first hunk declares three removed rows but the diff holds one.
    diff = """diff --git a/a b/a
--- a/a
+++ b/a
@@ -2,3 +2 @@
-old_statement()
+new_statement()
@@ -12 +11 @@
-later_statement()
+later_statement() # retained
diff --git a/b b/b
--- a/b
+++ b/b
@@ -1,0 +2 @@
+old_statement()
"""
    monkeypatch.setattr(trace_module, "read_git_diff", lambda *args: diff)
    origins = RefactorOrigins(".")
    assert origins.find("rev", "a", 11, "later_statement()") == ("a", 12)
    assert origins.find("rev", "b", 2, "old_statement()") is None


def test_header_like_removed_row_keeps_its_hunk_trusted(monkeypatch):
    # "--- comment" is a removed source row, so the hunk is complete and the file split is followed.
    diff = """diff --git a/a b/a
--- a/a
+++ b/a
@@ -2,2 +2 @@
--- comment
-old_statement()
+new_statement()
@@ -12 +11 @@
-later_statement()
+later_statement() # retained
diff --git a/b b/b
--- a/b
+++ b/b
@@ -1,0 +2 @@
+old_statement()
"""
    monkeypatch.setattr(trace_module, "read_git_diff", lambda *args: diff)
    origins = RefactorOrigins(".")
    assert origins.find("rev", "a", 11, "later_statement()") == ("a", 12)
    assert origins.find("rev", "b", 2, "old_statement()") == ("a", 3)


def test_added_header_like_row_cannot_manufacture_a_destination(monkeypatch):
    diff = """diff --git a/code b/code
--- a/code
+++ b/code
@@ -1 +1 @@
-deleted_statement()
+++ b/phantom
@@ -10 +10 @@
-deleted_statement()
+deleted_statement() # cosmetic
"""
    monkeypatch.setattr(trace_module, "read_git_diff", lambda *args: diff)
    origins = RefactorOrigins(".")
    assert origins.find("rev", "phantom", 10, "deleted_statement()") is None
    assert origins.find("rev", "code", 10, "deleted_statement()") == ("code", 10)


def test_scoring_repeated_candidates_with_a_missing_hunk_row(monkeypatch):
    # Both removals enter the text index. The second hunk declares three
    # removed rows but holds two, so its candidate has no trusted positional row.
    diff = """diff --git a/source.sql b/source.sql
--- a/source.sql
+++ b/source.sql
@@ -3 +2,0 @@
-SELECT guarded_value FROM t;
@@ -12,3 +10,0 @@
--- note about the query
-SELECT guarded_value FROM t;
diff --git a/dest.sql b/dest.sql
--- a/dest.sql
+++ b/dest.sql
@@ -20,0 +21 @@
+SELECT guarded_value FROM t;
"""
    monkeypatch.setattr(trace_module, "read_git_diff", lambda *args: diff)
    origins = RefactorOrigins(".")
    assert origins.find("rev", "dest.sql", 21, "SELECT guarded_value FROM t;") is None


# The refactor moves one copy of a repeated example (rows 20-28 of the new file). The old file has two
# copies: rows 1-6, removed in one hunk, and rows 18-26, whose blank rows the diff keeps as context, so
# that copy is removed in four hunks.
_SPLIT_COPY_DIFF = """--- a/guide
+++ b/guide
@@ -1,6 +0,0 @@
-{first_header}
-first_example_line()
-second_example_line()
-shared_target_line()
-fourth_example_line()
-fifth_example_line()
@@ -18 +0,0 @@
-{second_header}
@@ -20 +0,0 @@
-first_example_line()
@@ -22,2 +0,0 @@
-{before_target}
-shared_target_line()
@@ -25,2 +0,0 @@
-{after_target}
-fifth_example_line()
@@ -30,0 +20,9 @@
+inclusion_header_row()
+
+first_example_line()
+
+second_example_line()
+shared_target_line()
+
+fourth_example_line()
+fifth_example_line()
"""


@pytest.mark.parametrize("rows,expected", [
    # The moved block matches the split copy (rows 18-26), header included. Read hunk by hunk, the
    # split copy shows one neighbour and the other copy shows four, but once the kept rows are stepped
    # over the split copy matches as well or better. The diff cannot tell the copies apart: stop.
    ({"first_header": "simple_header_row()", "second_header": "inclusion_header_row()",
      "before_target": "second_example_line()", "after_target": "fourth_example_line()"}, None),
    # Identical copies: once the kept rows are stepped over, both match equally. Stop.
    ({"first_header": "inclusion_header_row()", "second_header": "inclusion_header_row()",
      "before_target": "second_example_line()", "after_target": "fourth_example_line()"}, None),
    # Control: the split copy's own neighbours differ, so the contiguous copy is followed.
    ({"first_header": "inclusion_header_row()", "second_header": "other_header_row()",
      "before_target": "unrelated_neighbour()", "after_target": "unrelated_follower()"}, ("guide", 4)),
])
def test_a_copy_split_by_kept_rows_still_competes(rows, expected, monkeypatch):
    diff = _SPLIT_COPY_DIFF.format(**rows)
    monkeypatch.setattr(trace_module, "read_git_diff", lambda *args: diff)
    assert RefactorOrigins(".").find("rev", "guide", 25, "shared_target_line()") == expected


def test_a_copy_with_no_neighbour_in_its_own_hunk_still_competes(monkeypatch):
    # The copy at rows 18-26 removes the target row alone, between two kept blank rows, so it has no
    # neighbour hunk by hunk. Read across the kept rows, it matches the other copy's whole block.
    diff = """--- a/guide
+++ b/guide
@@ -1,6 +0,0 @@
-inclusion_header_row()
-first_example_line()
-second_example_line()
-shared_target_line()
-fourth_example_line()
-fifth_example_line()
@@ -18 +0,0 @@
-inclusion_header_row()
@@ -20,2 +0,0 @@
-first_example_line()
-second_example_line()
@@ -23 +0,0 @@
-shared_target_line()
@@ -25,2 +0,0 @@
-fourth_example_line()
-fifth_example_line()
@@ -30,0 +20,9 @@
+inclusion_header_row()
+
+first_example_line()
+second_example_line()
+
+shared_target_line()
+
+fourth_example_line()
+fifth_example_line()
"""
    monkeypatch.setattr(trace_module, "read_git_diff", lambda *args: diff)
    assert RefactorOrigins(".").find("rev", "guide", 25, "shared_target_line()") is None


def test_a_hunk_by_hunk_tie_stops_even_when_kept_rows_favour_one_copy(monkeypatch):
    # Both copies show three neighbours hunk by hunk. Read across its kept rows, the copy at rows 1-8
    # matches more, but that reading only ever turns a selection into a stop: the tie still stops.
    diff = """--- a/guide
+++ b/guide
@@ -1 +0,0 @@
-inclusion_header_row()
@@ -3,4 +0,0 @@
-first_example_line()
-second_example_line()
-shared_target_line()
-fourth_example_line()
@@ -8 +0,0 @@
-fifth_example_line()
@@ -20,6 +0,0 @@
-other_header_row()
-first_example_line()
-second_example_line()
-shared_target_line()
-fourth_example_line()
-different_fifth_row()
@@ -30,0 +20,9 @@
+inclusion_header_row()
+
+first_example_line()
+
+second_example_line()
+shared_target_line()
+
+fourth_example_line()
+fifth_example_line()
"""
    monkeypatch.setattr(trace_module, "read_git_diff", lambda *args: diff)
    assert RefactorOrigins(".").find("rev", "guide", 25, "shared_target_line()") is None


def test_a_split_winner_is_compared_on_the_same_footing(monkeypatch):
    # The origin (rows 1-9) is split by kept blank rows and shows one neighbour hunk by hunk. The
    # duplicate at row 41 shows none and contradicts the block once kept rows are stepped over, so the
    # origin is still followed.
    diff = """--- a/guide
+++ b/guide
@@ -1 +0,0 @@
-inclusion_header_row()
@@ -3 +0,0 @@
-first_example_line()
@@ -5,2 +0,0 @@
-second_example_line()
-shared_target_line()
@@ -8,2 +0,0 @@
-fourth_example_line()
-fifth_example_line()
@@ -40,2 +30,0 @@
-unrelated_row_one()
-shared_target_line()
@@ -43,2 +30,0 @@
-fourth_example_line()
-different_fifth_row()
@@ -50,0 +40,9 @@
+inclusion_header_row()
+
+first_example_line()
+
+second_example_line()
+shared_target_line()
+
+fourth_example_line()
+fifth_example_line()
"""
    monkeypatch.setattr(trace_module, "read_git_diff", lambda *args: diff)
    assert RefactorOrigins(".").find("rev", "guide", 45, "shared_target_line()") == ("guide", 6)


def test_prefetch_reads_many_commits_as_if_one_at_a_time(make_repo):
    # a row that starts with a NUL must not be taken for the next commit's header
    texts = [f"value_{i} = compute({i})\n\0{'a' * 40}\n" for i in range(12)]
    repo = make_repo([(f"Rewrite {i}", {"app.py": text, ".gitattributes": "*.py diff\n"})
                      for i, text in enumerate(texts)])
    shas = [*run_git(str(repo), "rev-list", "HEAD").split(), "0" * 40]  # and one that doesn't exist
    batched, single = RefactorOrigins(str(repo)), RefactorOrigins(str(repo))
    batched.prefetch(shas)
    for sha in shas:
        single.prefetch([sha])
    assert batched.cache == single.cache
    assert batched.cache[shas[0]]["value_10 = compute(10)"] == [("app.py", 1)]
    assert batched.cache["0" * 40] == {}
