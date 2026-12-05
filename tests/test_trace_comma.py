"""Adversarial histories for the Python trailing-comma fallback."""
import subprocess

import pytest

from blot.checks.removed_fix import RemovedFix
from blot.git import run_git
from blot.trace import RefactorOrigins, Trail, trace_lines
from test_checks import run_check, stage
from test_trace import ARG, FIX, call, indexed


def two_calls(make_repo, first, second, indent=""):
    """A feature adds the first call's argument, a fix the second's; a refactor formats both."""
    guard = "if ready:\n" if indent else ""
    repo = make_repo([
        ("Add calls", {"ctx.py": "make()\n" + guard + indent + "make()\n"}),
        ("Fix crash when session is unset in second call (fixes #1)", {"ctx.py": "make()\n" + guard + indented_call(second[0], indent)}),
        ("Use current session in first call", {"ctx.py": call(first[0]) + guard + indented_call(second[0], indent)}),
        ("Reformat with black", {"ctx.py": call(first[1]) + guard + indented_call(second[1], indent.replace("  ", "    "))}),
    ])
    return repo


def indented_call(argument, indent):
    return f"{indent}make(\n{indent}    {argument}\n{indent})\n"


@pytest.mark.parametrize("first, second, indent", [
    pytest.param(("session=(current)", "session=current,"), ("session=current", "session = current"), "", id="below-move-threshold"),
    pytest.param(("session=(current_session)", "session=current_session,"), ("session=current_session", "session=current_session"), "  ", id="reindented-fix"),
])
def test_comma_fallback_never_takes_another_calls_row(make_repo, first, second, indent):
    repo = two_calls(make_repo, first, second, indent)
    store = indexed(repo)
    black = run_git(str(repo), "rev-parse", "HEAD").strip()
    assert trace_lines(store, "HEAD", "ctx.py", {2: "    " + first[1]}) == {2: Trail(black, "ctx.py", 2)}


@pytest.mark.parametrize("before, after", [
    pytest.param("handler = (lambda\n    session=current: session\n)\n",
                 "handler = (lambda\n    session=current: session,\n)\n", id="lambda-becomes-tuple"),
    pytest.param('QUERY = """\nsession=current_session\n)\n"""\n',
                 'QUERY = """\nsession=current_session,\n)\n"""\n', id="inside-string-literal"),
])
def test_semantic_commas_before_a_lone_parenthesis(make_repo, before, after):
    repo = make_repo([(FIX, {"ctx.py": before}), ("Reformat with black", {"ctx.py": after})])
    store = indexed(repo)
    black = run_git(str(repo), "rev-parse", "HEAD").strip()
    assert trace_lines(store, "HEAD", "ctx.py", {2: after.splitlines()[1]}) == {2: Trail(black, "ctx.py", 2)}


def test_statement_tuple_followed_by_code_is_not_a_formatting_comma(make_repo):
    # `scalar-tuple` in test_trace.py ends the file right after the row, which rejects it before
    # any check on the row that follows. Here code follows, so only a context check can refuse it.
    before, after = "result=value\nother = 1\n", "result=value,\nother = 1\n"
    repo = make_repo([(FIX, {"ctx.py": before}), ("Reformat with black", {"ctx.py": after})])
    store = indexed(repo)
    black = run_git(str(repo), "rev-parse", "HEAD").strip()
    assert trace_lines(store, "HEAD", "ctx.py", {1: "result=value,"}) == {1: Trail(black, "ctx.py", 1)}


def test_reindented_call_keeps_its_comma_origin(make_repo):
    # Characterization (not a safety property): the formatter re-indents the whole call, its
    # closing parenthesis included, and adds the comma.
    before = "if ready:\n  make(\n      " + ARG + "\n  )\n"
    after = "if ready:\n    make(\n        " + ARG + ",\n    )\n"
    repo = make_repo([(FIX, {"ctx.py": before}), ("Reformat with black", {"ctx.py": after})])
    store = indexed(repo)
    fix, black = [run_git(str(repo), "rev-parse", rev).strip() for rev in ("HEAD^", "HEAD")]
    assert trace_lines(store, "HEAD", "ctx.py", {3: "        " + ARG + ","}) == {3: Trail(fix, "ctx.py", 3, [black])}


@pytest.mark.parametrize("layout", [
    pytest.param("# {label}\nmake(\n    {arg}\n)  # {label}\n", id="comment-on-closing-parenthesis"),
    # The closing parentheses stay unchanged, so a diff aligns the preview row with the billing row.
    pytest.param("# {label}\nmake(\n    {arg}\n)\n", id="comment-above-call"),
    pytest.param("make(  # {label}\n    {arg}\n)\n", id="comment-on-opening-line"),
])
def test_documented_identical_calls_can_exchange_positions(make_repo, layout):
    def handler(label, arg):
        return layout.format(label=label, arg=arg)

    billing = handler("billing", "session=current")
    before = billing + handler("preview", "session=(current)")
    after = handler("preview", "session=current,") + handler("billing", "session = current")
    repo = make_repo([
        ("Fix crash in the billing handler (fixes #1)", {"ctx.py": billing}),
        ("Add preview handler", {"ctx.py": before}),
        ("Reformat and reorder documented handlers", {"ctx.py": after}),
    ])
    store = indexed(repo)
    black = run_git(str(repo), "rev-parse", "HEAD").strip()
    row = after.splitlines().index("    session=current,") + 1
    origins = RefactorOrigins(str(repo))
    # The exact lookup misses, and the only deleted comma-free row is the billing call's, at the
    # same row number and in the same structural position as the edited preview row.
    assert origins.find(black, "ctx.py", row, "session=current,") is None
    assert origins.cache[black]["session=current"] == [("ctx.py", row)]
    assert trace_lines(store, "HEAD", "ctx.py", {row: "session=current,"})[row] == Trail(black, "ctx.py", row, [])
    stage(repo, {"ctx.py": after.replace("session=current,", "session=other,")})
    assert run_check(RemovedFix(), repo) == []


@pytest.mark.parametrize(("old", "new"), [
    ("x = []  # type: list[int]", "x = []  # type: list[str]"),
    ("x = missing  # type: ignore[name-defined]", "x = missing"),
    ("# coding: utf-8\ns = 'é'", "# coding: latin-1\ns = 'é'"),
    ("# coding: utf-8", "# coding: unknown-encoding"),
])
def test_requires_equivalent_valid_source(make_repo, old, new):
    after = new + "\n" + call(ARG + ",")
    repo = make_repo([(FIX, {"ctx.py": old + "\n" + call()}), ("Reformat with black", {"ctx.py": after})])
    store = indexed(repo)
    row = len(after.splitlines()) - 1
    black = run_git(str(repo), "rev-parse", "HEAD").strip()
    assert trace_lines(store, "HEAD", "ctx.py", {row: ARG + ","})[row] == Trail(black, "ctx.py", row)


@pytest.mark.parametrize(("prefix", "newline", "allow"), [
    (b"\xef\xbb\xbf", b"\r\n", True),
    (b"# invalid byte: \xff\n", b"\n", False),
    (b"", b"\r", False),
    (b"#" + b"x" * (512 * 1024) + b"\n", b"\n", False),
], ids=["utf8-bom-crlf", "lossy-decode", "bare-cr", "oversized"])
def test_snapshot_representation(make_repo, prefix, newline, allow):
    repo = make_repo([("Add file", {"ctx.py": ""})])
    for subject, arg in [(FIX, "clé=current"), ("Reformat with black", "clé=current,")]:
        (repo / "ctx.py").write_bytes(prefix + call(arg).encode().replace(b"\n", newline))
        subprocess.run(["git", "-C", repo, "add", "ctx.py"], check=True)
        subprocess.run(["git", "-C", repo, "commit", "-qm", subject], check=True)
    sha = run_git(str(repo), "rev-parse", "HEAD").strip()
    row = prefix.count(b"\n") + 2
    origins = RefactorOrigins(str(repo))
    assert origins.find(sha, "ctx.py", row, "clé=current,") is None
    assert origins.find_comma(sha, "ctx.py", row, "clé=current,") == (
        (row, "    clé=current") if allow else None
    )


@pytest.mark.parametrize(("before", "after", "row", "allow"), [
    (call("session=inner(mode=x)"), call("session=inner(mode=x),"), 2, True),
    (call("session=inner(mode=x), other=y"), call("session=inner(mode=x), other=y,"), 2, False),
    (call("session=(current)"), call("session=(current),"), 2, True),
    (call("session=read(\n        current\n    )"), call("session=read(\n        current\n    ),"), 4, False),
])
def test_keyword_owns_the_whole_physical_row(make_repo, before, after, row, allow):
    repo = make_repo([(FIX, {"ctx.py": before}), ("Reformat with black", {"ctx.py": after})])
    store = indexed(repo)
    fix, black = [run_git(str(repo), "rev-parse", rev).strip() for rev in ("HEAD^", "HEAD")]
    text = after.splitlines()[row - 1]
    assert trace_lines(store, "HEAD", "ctx.py", {row: text})[row] == (
        Trail(fix, "ctx.py", row, [black]) if allow else Trail(black, "ctx.py", row)
    )


def test_unchanged_type_ignore_can_move_to_a_different_call(make_repo):
    tag = "  # type: ignore[no-untyped-call]"
    old = "untyped_a()\nuntyped_b()" + tag + "\n" + call()
    new = "\nuntyped_a()" + tag + "\nuntyped_b()\n" + call(ARG + ",")
    repo = make_repo([(FIX, {"ctx.py": old}), ("Reformat with black", {"ctx.py": new})])
    black = run_git(str(repo), "rev-parse", "HEAD").strip()
    assert trace_lines(indexed(repo), "HEAD", "ctx.py", {5: ARG + ","})[5] == Trail(black, "ctx.py", 5)


def test_signature_budget_declines_heavily_nested_calls(make_repo):
    # Each enclosing call contains the inner literal. Re-dumping every call without a
    # budget would do work proportional to nesting depth times the size of the literal.
    value = "inner(k=" * 40 + repr("x" * 70000) + ")" * 40
    before = "v = " + value + "\n" + call()
    after = "v = " + value + "\n" + call(ARG + ",")
    repo = make_repo([(FIX, {"ctx.py": before}), ("Reformat with black", {"ctx.py": after})])
    black = run_git(str(repo), "rev-parse", "HEAD").strip()
    assert trace_lines(indexed(repo), "HEAD", "ctx.py", {3: ARG + ","})[3] == Trail(black, "ctx.py", 3)


def test_source_row_and_removed_index_must_agree(make_repo):
    # The historical index collapses runs of spaces, including inside a source row.
    arg = "session=choose(one,  two)"
    repo = make_repo([(FIX, {"ctx.py": call(arg)}), ("Reformat with black", {"ctx.py": call(arg + ",")})])
    sha = run_git(str(repo), "rev-parse", "HEAD").strip()
    origins = RefactorOrigins(str(repo))
    text = arg + ","
    assert origins.find(sha, "ctx.py", 2, text) is None
    assert origins.find_comma(sha, "ctx.py", 2, text) == (2, "    " + arg)
    assert origins.find_comma(sha, "ctx.py", 2, text.replace("  ", " ")) is None
    # Model a disagreement about the parent row after the real snapshots have been verified.
    origins.cache[sha][arg.replace("  ", " ")] = [("ctx.py", 1)]
    assert origins.find_comma(sha, "ctx.py", 2, text) is None


def test_non_utf8_cookie_declines_even_for_an_ascii_keyword(make_repo):
    prefix = "# coding: latin-1\n"
    repo = make_repo([(FIX, {"ctx.py": prefix + call()}),
                      ("Reformat with black", {"ctx.py": prefix + call(ARG + ",")})])
    sha = run_git(str(repo), "rev-parse", "HEAD").strip()
    assert trace_lines(indexed(repo), "HEAD", "ctx.py", {3: ARG + ","})[3] == Trail(sha, "ctx.py", 3)
