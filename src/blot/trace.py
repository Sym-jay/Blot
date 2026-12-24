"""Find the commit that explains a line, seeing past commits that only moved code.

`git blame` answers "who last touched this line". When that is a refactor (a file split, a rename,
a mass reformat), the reason the line exists is older. For each such hop we look up where the
refactor took the line from and blame again at its parent, up to MAX_HOPS times. The exact
normalized match takes priority over a verified Python keyword-argument comma change.
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
import warnings
from bisect import bisect_right
from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from io import BytesIO
from tokenize import detect_encoding
from typing import TYPE_CHECKING

from blot.diff import is_trivial_line, normalize_line, parse_unified_diff
from blot.git import read_blob, read_git_diff, run_git

if TYPE_CHECKING:
    from blot.store import Store

MAX_HOPS = 3
MAX_BLAME_RANGES = 20  # more `-L` ranges than this are blamed as one span
_COMMA_FILES = 8
_COMMA_SOURCE_LIMIT = 512 * 1024  # characters per snapshot, to bound parsing time
_KEYWORD_LINE = re.compile(r"[^\W\d]\w*\s*=(?!=)")
_BLOCK_ROWS = 3  # substantive rows compared on each side of a moved line
_BLOCK_SCAN = 8  # diff rows read on each side to find them


def _ranges(numbers: list[int]) -> list[tuple[int, int]]:
    """Collapse sorted line numbers into inclusive (start, end) runs."""
    runs: list[tuple[int, int]] = []
    for n in sorted(set(numbers)):
        if runs and n == runs[-1][1] + 1:
            runs[-1] = (runs[-1][0], n)
        else:
            runs.append((n, n))
    return runs


def blame(repo: str, rev: str, path: str, lines: list[int], copies: bool = True,
          span: bool = False) -> dict[int, tuple[str, str, int]]:
    """{line: (sha, path in that commit, line in that commit)} via one porcelain blame call.

    `copies=False` drops `-C` (lines copied from other files): see trace_lines. With `span`, more
    than MAX_BLAME_RANGES runs of lines are blamed as one span (and more lines than asked for come
    back), which keeps the command line short when `blot map` asks about a whole file.
    """
    args = ["blame", "-w", "-M", *(["-C"] if copies else []), "--porcelain"]
    runs = _ranges(lines)
    if span and len(runs) > MAX_BLAME_RANGES:
        runs = [(runs[0][0], runs[-1][1])]
    for start, end in runs:
        args += ["-L", f"{start},{end}"]
    try:
        out = run_git(repo, *args, rev, "--", path)
    except subprocess.CalledProcessError:
        return {}
    result: dict[int, tuple[str, str, int]] = {}
    filenames: dict[str, str] = {}
    sha, orig, final = "", 0, 0
    for line in out.splitlines():
        if line.startswith("\t"):
            result[final] = (sha, filenames.get(sha, path), orig)
        elif line.startswith("filename "):
            filenames[sha] = line[9:]
        else:
            parts = line.split(" ")
            if len(parts) >= 3 and len(parts[0]) == 40 and parts[1].isdigit() and parts[2].isdigit():
                sha, orig, final = parts[0], int(parts[1]), int(parts[2])
    return result


class _HunkRows:
    """One side of a zero-context diff, indexed by path and hunk start line."""

    def __init__(self):
        self.starts: dict[str, list[int]] = {}
        self.hunks: dict[str, list[tuple[list[str], int]]] = {}

    def add(self, path: str, start: int, rows: list[str], hunk: int) -> None:
        self.starts.setdefault(path, []).append(start)
        self.hunks.setdefault(path, []).append((rows, hunk))

    def get(self, path: str, line: int) -> tuple[str, int] | None:
        starts = self.starts.get(path)
        if not starts:
            return None
        i = bisect_right(starts, line) - 1
        if i < 0:
            return None
        rows, hunk = self.hunks[path][i]
        offset = line - starts[i]
        return (rows[offset], hunk) if offset < len(rows) else None


class RefactorOrigins:
    """Where a refactor commit took each line from: normalized text -> [(old path, old line)]."""

    def __init__(self, repo: str):
        self.repo = repo
        self.cache: dict[str, dict[str, list[tuple[str, int]]]] = {}
        self.rows: dict[str, tuple[_HunkRows, _HunkRows, set[int]]] = {}
        self._comma_cache: OrderedDict[tuple[str, str], dict[int, tuple[int, str, str]]] = OrderedDict()

    def _diffs(self, shas: list[str]) -> list[str]:
        """Each commit's diff, from one `git show`."""
        header = "" if len(shas) == 1 else "%x00%H"
        try:
            out = read_git_diff(self.repo, "show", f"--format={header}", "-U0", "--no-color", "--no-ext-diff", "-M", *shas)
        except subprocess.CalledProcessError:
            return [""] if len(shas) == 1 else [diff for sha in shas for diff in self._diffs([sha])]
        if len(shas) == 1:
            return [out]
        # diff rows start with "+", "-" or a space, so a NUL at the start of a line is always a header
        found = {part[:40]: part[41:] for part in re.split(r"^\0", out, flags=re.MULTILINE)[1:]}
        return [found.get(sha, "") for sha in shas]

    def _load(self, sha: str, diff: str | None = None):
        origins: dict[str, list[tuple[str, int]]] = {}
        removed_rows, added_rows = _HunkRows(), _HunkRows()
        if diff is None:
            (diff,) = self._diffs([sha])
        hunk = 0
        inserts: set[int] = set()
        for change in parse_unified_diff(diff):
            old_path = change.old_path or change.path
            keys = []
            for number, text in change.removed:
                key = sys.intern(normalize_line(text))
                origins.setdefault(key, []).append((old_path, number))
                keys.append(key)

            for i, header in enumerate(change.hunks):
                hunk += 1
                following = change.hunks[i + 1] if i + 1 < len(change.hunks) else None
                old_end = following.old_offset if following else len(change.removed)
                new_end = following.new_offset if following else len(change.added)
                if (old_end - header.old_offset != header.old_count
                        or new_end - header.new_offset != header.new_count):
                    continue  # An incomplete hunk cannot corroborate either side.
                if header.old_count:
                    start = change.removed[header.old_offset][0]
                    removed_rows.add(old_path, start, keys[header.old_offset:old_end], hunk)
                else:
                    inserts.add(hunk)
                if header.new_count:
                    added = change.added[header.new_offset:new_end]
                    added_rows.add(change.path, added[0][0], [text for _, text in added], hunk)
        return origins, (removed_rows, added_rows, inserts)

    def prefetch(self, shas: list[str]) -> None:
        """Read several refactors' diffs at once, in at most 8 git calls (each costs ~40 ms on Windows)."""
        todo = [sha for sha in dict.fromkeys(shas) if sha not in self.cache]
        groups = [todo[i::8] for i in range(min(8, len(todo)))]
        loaded = parallel(lambda group: [self._load(*item) for item in zip(group, self._diffs(group))], groups)
        for group, results in zip(groups, loaded):
            for sha, (origins, rows) in zip(group, results):
                self.cache[sha], self.rows[sha] = origins, rows

    def find(self, sha: str, path: str, line: int, text: str) -> tuple[str, int] | None:
        """The row this refactor replaced with `text`, which it added at `path`:`line`.

        A unique match in another file is followed as before when the refactor inserted the line
        without replacing anything there (how a file split is traced back).
        Otherwise a removed row with the same normalized text counts only when the refactor's own diff
        shows the correspondence: it was removed in the hunk that added the line (an in-place rewrite), or
        the nearest substantive rows around it moved with it. The unique best candidate wins; a tie,
        or no corroborated candidate, stops the trail at the refactor. A moved-block winner must also
        stay ahead when every candidate's neighbours are read across the unchanged rows the diff leaves
        out, because a copy whose blank rows the diff kept is split into hunks that hide its neighbours."""
        if sha not in self.cache:
            self.cache[sha], self.rows[sha] = self._load(sha)
        candidates = self.cache[sha].get(normalize_line(text), [])
        if not candidates:
            return None
        removed, added, inserts = self.rows[sha]
        child = added.get(path, line)
        if child is None:
            return None
        if len(candidates) == 1 and candidates[0][0] != path and child[1] in inserts:
            return candidates[0] if removed.get(*candidates[0]) is not None else None
        above, below = _block(added, path, line, -1), _block(added, path, line, 1)
        scored = []
        for old in candidates:
            row = removed.get(*old)
            if row is None:
                return None
            in_place = row[1] == child[1]
            moved = _common(above, removed, old, -1) + _common(below, removed, old, 1)
            if in_place or moved:
                scored.append(((in_place, moved), old))
        if not scored:
            return None
        best = max(score for score, _ in scored)
        top = [old for score, old in scored if score == best]
        if len(top) != 1:
            return None
        if not best[0]:
            reach = {old: _common(above, removed, old, -1, True) + _common(below, removed, old, 1, True)
                     for old in candidates}
            if any(reach[old] >= reach[top[0]] for old in candidates if old != top[0]):
                return None
        return top[0]

    def find_comma(self, sha: str, path: str, line: int, text: str) -> tuple[int, str] | None:
        """After an exact miss, the row this refactor replaced with `text` by adding or dropping
        the final comma of a keyword argument: (old line, old text)."""
        text = text.strip()
        if not path.endswith(".py") or not _KEYWORD_LINE.match(text):
            return None
        alternate = text[:-1] if text.endswith(",") else text + ","
        key = normalize_line(alternate)
        if key == normalize_line(text):
            return None  # a comma in a trailing comment: the exact match already ignores it
        candidates = self.cache[sha].get(key, [])
        if len(candidates) != 1 or candidates[0][0] != path:
            return None
        file_key = sha, path
        if file_key not in self._comma_cache:
            self._comma_cache[file_key] = self._load_comma_pairs(sha, path)
            if len(self._comma_cache) > _COMMA_FILES:
                self._comma_cache.popitem(last=False)
        self._comma_cache.move_to_end(file_key)
        pair = self._comma_cache[file_key].get(line)
        if pair is None or pair[0] != candidates[0][1] or pair[2].strip() != text:
            return None
        return pair[0], pair[1]

    def _load_comma_pairs(self, sha: str, path: str) -> dict[int, tuple[int, str, str]]:
        """Match standalone final keywords in structurally equal, valid Python files."""
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", SyntaxWarning)
                warnings.simplefilter("ignore", DeprecationWarning)
                old_tree, old_lines = _comma_source(self.repo, sha + "^", path)
                new_tree, new_lines = _comma_source(self.repo, sha, path)
                if ast.dump(old_tree) != ast.dump(new_tree):
                    return {}
                compile(old_tree, path, "exec", dont_inherit=True)
        except (subprocess.CalledProcessError, SyntaxError, ValueError, RecursionError):
            return {}

        # An ordinal alone can cross between two identical calls that traded places.
        # Count all calls, including compact or multiline twins ineligible as target rows.
        # Deeply nested calls have overlapping dumps. Bound the total signature work per file.
        remaining = 4 * _COMMA_SOURCE_LIMIT
        occurrences = Counter()
        pairs = {}
        for before, after in zip(ast.walk(old_tree), ast.walk(new_tree)):
            # A type-ignore can keep its line and tag while the statement it suppresses moves.
            if new_tree.type_ignores and any(getattr(before, attr, None) != getattr(after, attr, None)
                                             for attr in ("lineno", "end_lineno")):
                return {}
            if not isinstance(after, ast.Call) or not after.keywords:
                continue
            old_kw, new_kw = before.keywords[-1], after.keywords[-1]
            signature = ast.dump(after)
            remaining -= len(signature)
            if remaining < 0:
                return {}
            occurrences[signature] += 1
            if new_kw.arg is None:
                continue
            old = _keyword_row(old_kw, old_lines)
            new = _keyword_row(new_kw, new_lines)
            if old is not None and new is not None and (old.strip() + "," == new.strip()
                                                        or new.strip() + "," == old.strip()):
                pairs[new_kw.lineno] = signature, (old_kw.lineno, old, new)
        return {n: pair for n, (signature, pair) in pairs.items() if occurrences[signature] == 1}


def _comma_source(repo: str, revision: str, path: str) -> tuple[ast.Module, list[bytes]]:
    source = read_blob(repo, revision, path)
    if len(source) > _COMMA_SOURCE_LIMIT or b"\r" in source.replace(b"\r\n", b""):
        raise ValueError("unsupported blob size or physical line endings")
    encoding, _ = detect_encoding(BytesIO(source).readline)
    if encoding not in ("utf-8", "utf-8-sig"):
        raise ValueError("source encoding differs from Blot's UTF-8 diff")
    text = source.decode(encoding)
    return ast.parse(text, type_comments=True), text.encode().split(b"\n")


def _keyword_row(keyword: ast.keyword, lines: list[bytes]) -> str | None:
    if keyword.lineno != keyword.end_lineno:
        return None
    row = lines[keyword.lineno - 1]
    if row[:keyword.col_offset].strip() or row[keyword.end_col_offset:].strip() not in (b"", b","):
        return None
    return row.decode().rstrip("\r")


def _block(rows: _HunkRows, path: str, line: int, step: int) -> list[str]:
    """Up to _BLOCK_ROWS normalized non-trivial rows next to `line`, walking in `step` direction
    through rows of the same diff side (stops at a row the diff does not contain)."""
    block: list[str] = []
    for i in range(1, _BLOCK_SCAN + 1):
        row = rows.get(path, line + step * i)
        if row is None:
            break
        text = normalize_line(row[0])
        if not is_trivial_line(text):
            block.append(text)
            if len(block) == _BLOCK_ROWS:
                break
    return block


def _common(block: list[str], rows: _HunkRows, old: tuple[str, int], step: int, gaps: bool = False) -> int:
    """How many of `block`, in order, match the substantive rows next to `old` in `step` direction.
    With `gaps`, rows the diff does not contain are stepped over instead of ending the walk."""
    if not block:
        return 0
    found = 0
    for i in range(1, _BLOCK_SCAN + 1):
        row = rows.get(old[0], old[1] + step * i)
        if row is None:
            if gaps:
                continue
            break
        text = row[0]
        if is_trivial_line(text):
            continue
        if text != block[found]:
            break
        found += 1
        if found == len(block):
            break
    return found


@dataclass
class Trail:
    sha: str  # the commit that explains the line
    path: str  # the line's path in that commit
    line: int  # the line's number in that commit
    via: list[str] = field(default_factory=list)  # refactor commits traced past, newest first


def parallel(fn, items: list) -> list:
    """[fn(item) for item in items], on up to 8 threads. `fn` must not touch the Store (sqlite)."""
    if len(items) < 2:
        return [fn(item) for item in items]
    with ThreadPoolExecutor(max_workers=min(8, len(items))) as pool:
        return list(pool.map(fn, items))


def trace_lines(store: Store, rev: str, path: str, texts: dict[int, str],
                origins: RefactorOrigins | None = None, whole_file: bool = False,
                first: dict[int, tuple[str, str, int]] | None = None) -> dict[int, Trail]:
    """{line number at `rev`: Trail} for the given lines of `path` (text keyed by line number).

    `whole_file` is for `blot map`, which asks about every line: blames cover spans rather than
    hundreds of `-L` ranges, and the first blame leaves out `-C`. Blaming a whole file with `-C`, git
    credits a line moved by a file split straight to its older commit, while blaming that one line
    (as `blot why` does) stops at the split. Without `-C` both stop at the split, which the refactor
    hop below then traces past, so `map` and `why` tell the same story. On Flask's 24 source files
    the lines marked are the same either way.

    `first` is `blame(repo, rev, path, list(texts))` when the caller already ran it, e.g. for
    several files at once.
    """
    repo = store.repo
    origins = origins or RefactorOrigins(repo)
    if first is None:
        first = blame(repo, rev, path, list(texts), copies=not whole_file, span=whole_file)
    trail = {n: Trail(sha, p, o) for n, (sha, p, o) in first.items() if n in texts}
    historical_text: dict[int, str] = {}
    for _ in range(MAX_HOPS):
        refactors = {sha for sha in {t.sha for t in trail.values()}
                     if (row := store.get_commit(sha)) is not None and row.is_refactor}
        refactored = [n for n, t in trail.items() if t.sha in refactors]
        origins.prefetch([trail[n].sha for n in refactored])
        pending: dict[tuple[str, str], list[tuple[int, int, str | None]]] = {}
        for n in refactored:
            t = trail[n]
            text = historical_text.get(n, texts[n])
            origin = origins.find(t.sha, t.path, t.line, text)
            old_text = None
            if origin is None:
                comma = origins.find_comma(t.sha, t.path, t.line, text)
                if comma is None:
                    continue
                old_line, old_text = comma
                origin = t.path, old_line
            pending.setdefault((f"{t.sha}^", origin[0]), []).append((n, origin[1], old_text))
        if not pending:
            break
        keys = list(pending)
        blamed = parallel(lambda key: blame(repo, key[0], key[1], [o for _, o, _ in pending[key]], span=whole_file), keys)
        for key, earlier in zip(keys, blamed):
            for n, o, old_text in pending[key]:
                if o in earlier:
                    sha, p, line = earlier[o]
                    trail[n] = Trail(sha, p, line, [*trail[n].via, trail[n].sha])
                    if old_text is not None:
                        historical_text[n] = old_text
    return trail
