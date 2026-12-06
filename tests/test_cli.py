import json
import subprocess

from blot.checks import REGISTRY
from blot.cli import main
from blot.report import render
from blot.checks.base import Finding


def test_registry_has_three_checks():
    assert [c.id for c in REGISTRY] == ["removed-fix", "readded-bug", "forgot-related-file"]


def test_forgot_related_file_is_opt_in():
    from blot.checks import all_checks
    from blot.config import Config

    ids = lambda config: [c.id for c in all_checks(config)]  # noqa: E731
    assert ids(Config()) == ["removed-fix", "readded-bug"]
    assert ids(Config(enabled_checks=["forgot-related-file"])) == ["removed-fix", "readded-bug", "forgot-related-file"]
    assert ids(Config(enabled_checks=["forgot-related-file"], disabled_checks=["forgot-related-file", "readded-bug"])) == [
        "removed-fix"
    ]


def test_check_builds_the_index_on_first_run_then_refreshes_it(make_repo, capsys):
    import subprocess

    from test_checks import AFTER, BEFORE, GUARD

    repo = make_repo([("feat: init", {"a.py": "x = 1\n"})])
    assert main(["--repo", str(repo), "check"]) == 0
    assert "first run, indexing" in capsys.readouterr().err
    assert main(["--repo", str(repo), "check"]) == 0
    assert capsys.readouterr().err == ""  # already indexed: silent

    # a fix committed after the first check must be known to the next one (incremental refresh)
    for message, content in (("Add app", BEFORE), ("Break reference cycle in App (fixes #3761)", AFTER)):
        (repo / "app.py").write_text(content, encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", message], check=True)
    (repo / "app.py").write_text(AFTER.replace(GUARD, "self_ref = self"), encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    assert main(["--repo", str(repo), "check"]) == 0
    assert "removed-fix" in capsys.readouterr().out


def test_render_text():
    out = render([Finding("removed-fix", "app.py", 355, "You're changing a line added by a bug fix.", ['8efea0cc "Break reference cycle"'])])
    assert "1 warning" in out and "app.py:355" in out and "8efea0cc" in out


GUARD = "        self_ref = weakref.ref(self)\n"
APP = """\
import weakref


class App:
    def __init__(self, name):
        self.name = name
        self.config = {}
        self.view = lambda: self_ref().send()

    def send(self):
        return self.name
"""


def test_removed_fix_traces_past_refactor(make_repo, capsys):
    """The Flask case in miniature: fix commit -> file split commit -> edit removes the fix."""
    fixed = APP.replace("        self.view", GUARD + "        self.view")
    repo = make_repo([
        ("Add app", {"app.py": APP.replace("self_ref()", "self")}),
        ("Break reference cycle in App (fixes #3761)", {"app.py": fixed}),
        ("Split the App into sansio and IO parts", {
            "sansio/app.py": fixed.replace("class App:", "class BaseApp:"),
            "app.py": "from sansio.app import BaseApp\n\n\nclass App(BaseApp):\n    pass\n",
        }),
    ])
    sha = lambda rev: subprocess.run(["git", "-C", str(repo), "rev-parse", rev], capture_output=True, text=True).stdout.strip()  # noqa: E731
    split_file = repo / "sansio" / "app.py"
    split_file.write_text(fixed.replace("class App:", "class BaseApp:").replace(GUARD, ""), encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)

    assert main(["--repo", str(repo), "index", "--quiet"]) == 0
    capsys.readouterr()
    assert main(["--repo", str(repo), "check", "--format", "json"]) == 0
    (finding,) = [f for f in json.loads(capsys.readouterr().out) if f["check"] == "removed-fix"]
    assert (finding["path"], finding["line"]) == ("sansio/app.py", 8)
    # plain blame stops at the split; blot must cite the fix behind it
    assert finding["evidence"][0].startswith(sha("HEAD~1")[:7] + ' "Break reference cycle in App (fixes #3761)"')
    assert finding["evidence"][1].startswith("traced past refactor " + sha("HEAD")[:7])


def test_check_range_reads_removed_lines_at_the_base(make_repo, capsys):
    """In CI the PR's commits are already in the index and HEAD no longer has the removed line."""
    from test_checks import AFTER, BEFORE, GUARD

    repo = make_repo([("Add app", {"app.py": BEFORE}),
                      ("Break reference cycle in App (fixes #3761)", {"app.py": AFTER})])
    git = lambda *args: subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)  # noqa: E731
    git("switch", "-q", "-c", "pr")
    (repo / "app.py").write_text(AFTER.replace(GUARD, "self_ref = self"), encoding="utf-8")
    git("commit", "-q", "-am", "Simplify App")
    git("switch", "-q", "main")
    (repo / "README.md").write_text("app\n", encoding="utf-8")
    git("add", "README.md")
    git("commit", "-q", "-m", "docs: readme")  # main moves on, so A..B and A...B differ
    git("switch", "-q", "pr")

    for rev_range in ("HEAD~1..HEAD", "main...pr"):
        assert main(["--repo", str(repo), "check", "--range", rev_range, "--format", "json"]) == 0
        found = [(f["check"], f["path"], f["line"]) for f in json.loads(capsys.readouterr().out)]
        assert ("removed-fix", "app.py", 3) in found, rev_range


def test_check_range_ignores_docstrings_from_the_base_revision(make_repo, capsys):
    docstring = '''\
def render():
    """Render safely.
    helper(option=True)
    """
    return 1
'''
    repo = make_repo([
        ("Add render", {"app.py": "def render():\n    return 1\n"}),
        ("Fix crash in render (fixes #1)", {"app.py": docstring}),
    ])
    git = lambda *args: subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)  # noqa: E731
    git("switch", "-q", "-c", "pr")
    (repo / "app.py").write_text("def render():\n    value = 1\n    return value\n", encoding="utf-8")
    git("commit", "-q", "-am", "Simplify render")
    git("switch", "-q", "main")
    (repo / "README.md").write_text("render\n", encoding="utf-8")
    git("add", "README.md")
    git("commit", "-q", "-m", "docs: render")
    git("switch", "-q", "pr")

    for rev_range in ("HEAD~1..HEAD", "main...pr"):
        assert main(["--repo", str(repo), "check", "--range", rev_range, "--format", "json"]) == 0
        findings = json.loads(capsys.readouterr().out)
        assert all(f["check"] != "removed-fix" for f in findings), rev_range


def test_deleting_sql_comment_with_fix_added_query_warns(make_repo, capsys):
    comment = "-- note about the query\n"
    tail = "SELECT b FROM beta_table_two;\n"
    repo = make_repo([
        ("Add queries", {"q.sql": comment + "SELECT a FROM alpha_table_one;\n" + tail}),
        ("Fix crash when x is null (fixes #7)",
         {"q.sql": comment + "SELECT guarded_value FROM t WHERE x IS NOT NULL;\n" + tail}),
    ])
    (repo / "q.sql").write_text(tail)
    subprocess.run(["git", "-C", repo, "add", "q.sql"], check=True)
    assert main(["--repo", str(repo), "check", "--format", "json"]) == 0
    finding, = json.loads(capsys.readouterr().out)
    assert (finding["check"], finding["path"], finding["line"], finding["severity"]) == ("removed-fix", "q.sql", 2, 2)
    assert "Fix crash when x is null" in finding["evidence"][0]


def test_removed_fix_after_embedded_cr(make_repo, capsys):
    before = b"SELECT 1;\r SELECT 2;\nSELECT value FROM t;\nSELECT last FROM t;\n"
    fixed = before.replace(b"value FROM t;", b"value FROM t WHERE value IS NOT NULL;")
    repo = make_repo([
        ("Add queries", {"query.sql": before}),
        ("Fix crash on null values (fixes #7)", {"query.sql": fixed}),
    ])
    fix = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"], text=True).strip()
    (repo / "query.sql").write_bytes(b"SELECT 3;\nSELECT last FROM t;\n")
    subprocess.run(["git", "-C", repo, "add", "query.sql"], check=True)
    assert main(["--repo", str(repo), "check", "--format", "json"]) == 0
    finding, = json.loads(capsys.readouterr().out)
    assert (finding["check"], finding["severity"], finding["path"], finding["line"]) == ("removed-fix", 2, "query.sql", 2)
    assert finding["evidence"][0].startswith(fix[:7] + ' "Fix crash on null values')


def test_exact_hop_does_not_borrow_the_second_calls_fix(make_repo, capsys):
    second = 'if ready:\n  make(\n      session="current",\n  )\n'
    feature = "make(\n    session='current',\n)\n" + second
    formatted = 'make(\n    session="current",\n)\nif ready:\n    make(\n        session="current",\n    )\n'
    repo = make_repo([
        ("Add calls", {"ctx.py": "make()\nif ready:\n  make()\n"}),
        ("Fix crash when session is unset in second call (fixes #1)", {"ctx.py": "make()\n" + second}),
        ("Use current session in first call", {"ctx.py": feature}),
        ("Reformat with black", {"ctx.py": formatted}),
    ])
    (repo / "ctx.py").write_text(formatted.replace('"current"', '"other"', 1))
    subprocess.run(["git", "-C", repo, "add", "ctx.py"], check=True)
    args = ["--repo", str(repo)]
    assert main([*args, "why", "ctx.py:2"]) == 0
    why = capsys.readouterr().out
    assert "Reformat with black  [refactor]" in why
    assert "second call" not in why and "traced past" not in why
    assert main([*args, "check", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out) == []


def test_sql_comment_in_earlier_hunk_preserves_later_fix(make_repo, capsys):
    before = ("-- comment one\nSELECT a FROM alpha_table_one;\nSELECT b FROM beta_table_two;\n"
              + "x\n" * 6 + "SELECT dup_value FROM tbl_old;\nSELECT other_value FROM tbl;\nSELECT third_value FROM tbl;\n")
    fixed = before.replace("tbl_old", "tbl")
    formatted = (fixed.replace("comment one", "Comment one").replace("SELECT a FROM", "SELECT  a  FROM")
                 .replace("FROM tbl;\n", "FROM tbl;  // reviewed\n", 2))
    repo = make_repo([
        ("Add queries", {"schema.sql": before}),
        ("Fix crash when dup_value is null (fixes #1)", {"schema.sql": fixed}),
        ("Reformat SQL", {"schema.sql": formatted}),
    ])
    args = ["--repo", str(repo)]
    assert main([*args, "why", "schema.sql:10"]) == 0
    why = capsys.readouterr().out
    assert "Fix crash when dup_value is null" in why and "traced past" in why
    (repo / "schema.sql").write_text(formatted.replace("dup_value", "changed_value"))
    subprocess.run(["git", "-C", repo, "add", "schema.sql"], check=True)
    assert main([*args, "check", "--format", "json"]) == 0
    output = capsys.readouterr()
    assert not output.err
    finding, = json.loads(output.out)
    assert (finding["check"], finding["line"], finding["severity"]) == ("removed-fix", 10, 2)
    assert "Fix crash when dup_value is null" in finding["evidence"][0]
