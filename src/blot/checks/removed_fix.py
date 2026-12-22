"""Check 1: you're deleting or editing lines that a load-bearing bug fix added.

Algorithm:
    1. for each file, take the removed lines (old line numbers)
    2. `git blame -w -M -C --porcelain -L a,b HEAD -- <old_path>` for those ranges
    3. if the blamed commit is a refactor (classify.is_refactor), re-blame at its parent
       on the original path, up to 3 hops
    4. warn if the final commit's severity >= config.min_severity

"The original path" is found in the refactor's own diff: the line it deleted with the same
normalized text, preferring the same path. That is how a file split is followed back.
"""

from __future__ import annotations

import subprocess

from blot.checks.base import Check, Finding, describe_trail, is_skipped
from blot.diff import (
    FileChange,
    KeptLines,
    is_meaningful_line,
    normalize_line,
    python_docstring_lines,
    python_reformatted_lines,
)
from blot.git import run_git
from blot.trace import RefactorOrigins, blame, parallel, trace_lines


class RemovedFix(Check):
    id = "removed-fix"
    description = "Changing code that a bug fix added"

    def run(self, changes, store, config) -> list[Finding]:
        origins = RefactorOrigins(store.repo)
        ignored: dict[tuple[str, str], set[int]] = {}  # docstrings and statements only reformatted
        findings: list[Finding] = []
        todo: list[tuple[FileChange, dict[int, str]]] = []
        # a line that reappears anywhere in the change was moved, not removed
        moved = {normalize_line(text) for c in changes for _, text in c.added}
        for change in changes:
            # deleting a whole file is a decision nobody makes by accident
            if change.old_path is None or change.deleted or not change.removed or is_skipped(change.old_path, config):
                continue
            # reformatted or extended in place (quotes, wrapping, type hints): not removed either
            kept = KeptLines([text for _, text in change.added], numbers=[n for n, _ in change.added])
            # blank, generic (imports, `return`) and prose lines say nothing about the fix
            texts = {
                n: t for n, t in change.removed
                if is_meaningful_line(normalize_line(t)) and normalize_line(t) not in moved and not kept.keeps(t)
            }
            if texts:
                todo.append((change, texts))

        # each file's first blame is the slow part of a big commit: run them side by side
        firsts = parallel(lambda item: blame(store.repo, store.rev, item[0].old_path, list(item[1])), todo)
        for (change, texts), first in zip(todo, firsts):
            trail = trace_lines(store, store.rev, change.old_path, texts, origins, first=first)
            candidates = []
            for n in sorted(trail):
                row = store.get_commit(trail[n].sha)
                if row is not None and not row.is_refactor and row.severity >= config.min_severity:
                    candidates.append((n, trail[n], row))
            if not candidates:
                continue

            ignored_lines: set[int] = set()
            if change.old_path.endswith(".py"):
                key = (store.rev, change.old_path)
                if key not in ignored:
                    try:
                        source = run_git(store.repo, "show", f"{store.rev}:{change.old_path}")
                    except subprocess.CalledProcessError:
                        ignored[key] = set()
                    else:
                        ignored[key] = (python_docstring_lines(source) or set()) | python_reformatted_lines(source, change)
                ignored_lines = ignored[key]

            reported: set[str] = set()
            for n, traced, row in candidates:
                sha, via = traced.sha, traced.via
                if n in ignored_lines or sha in reported:
                    continue
                reported.add(sha)  # one finding per fix per file, at its first line
                evidence = describe_trail(row, via, store)
                findings.append(Finding(
                    self.id, change.old_path, n,
                    "You're removing or changing a line that a bug fix added.\n"
                    "Check that the bug it fixed can't come back.",
                    evidence, row.severity,
                ))
        return findings
