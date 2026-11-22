"""After a verified fix: propose the change that deletes the bad variant's code, the way Uber's Piranha deletes
stale-flag code, for the flag's owner to review. Nothing is committed or merged: it's a proposal with a diff.

The incident proved the variant broken and the fix turned it off, so the code behind it is dead weight that someone
will turn back on by mistake. For Python files under FLAGSMITH_CODE_DIR that mention the flag, it removes:
  - dict entries keyed by the variant      CLIENTS = {"v1": Old(), "v2": New()}  ->  {"v1": Old()}
  - `if <x> == "<variant>":` branches       the else branch stays (or nothing, without one)
  - then any module-level class or function only those removals used.
It also says what to do in Flagsmith: remove the variant from the flag, or archive the flag once nothing reads it.
A file it can't parse is listed, not touched.
"""
from __future__ import annotations

import ast
import difflib
import os
import re
import time
import uuid
from pathlib import Path

from .db import Graph

MAX_FILES, MAX_BYTES = 400, 1_000_000


def code_dir() -> Path | None:
    d = os.environ.get("FLAGSMITH_CODE_DIR", "").strip()
    return Path(d) if d and Path(d).is_dir() else None


def _offsets(src: str) -> list[int]:
    out, n = [0], 0
    for line in src.splitlines(keepends=True):
        n += len(line)
        out.append(n)
    return out


def _span(node, off) -> tuple[int, int]:
    return off[node.lineno - 1] + node.col_offset, off[node.end_lineno - 1] + node.end_col_offset


def _is_variant(node, variant: str) -> bool:
    return isinstance(node, ast.Constant) and node.value == variant


def remove_variant(src: str, variant: str) -> tuple[str, list[str]]:
    """The source without the variant's code, and what was removed (one line each)."""
    tree = ast.parse(src)
    off = _offsets(src)
    edits: list[tuple[int, int, str]] = []          # (start, end, replacement)
    notes: list[str] = []
    lines = src.splitlines(keepends=True)
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for i, k in enumerate(node.keys):
                if k is not None and _is_variant(k, variant):
                    a, _ = _span(k, off)
                    _, b = _span(node.values[i], off)
                    tail = re.match(r"\s*,\s*", src[b:])
                    if tail:                          # "v2": X, ...  -> drop the comma after it
                        b += tail.end()
                    else:                             # ..., "v2": X  -> drop the comma before it
                        head = re.search(r",\s*$", src[:a])
                        a = head.start() if head else a
                    edits.append((a, b, ""))
                    notes.append(f"line {k.lineno}: the {variant!r} entry")
        elif isinstance(node, ast.If) and isinstance(node.test, ast.Compare) and len(node.test.ops) == 1 \
                and isinstance(node.test.ops[0], ast.Eq) and (_is_variant(node.test.left, variant)
                                                              or _is_variant(node.test.comparators[0], variant)):
            a, b = off[node.lineno - 1], off[node.end_lineno]
            keep = ""
            if node.orelse:
                body = "".join(lines[node.orelse[0].lineno - 1:node.orelse[-1].end_lineno])
                indent = len(lines[node.lineno - 1]) - len(lines[node.lineno - 1].lstrip())
                inner = len(lines[node.orelse[0].lineno - 1]) - len(lines[node.orelse[0].lineno - 1].lstrip())
                keep = "".join(" " * indent + ln[inner:] if ln.strip() else ln for ln in body.splitlines(keepends=True))
            edits.append((a, b, keep))
            notes.append(f"line {node.lineno}: the `== {variant!r}` branch")
    if not edits:
        return src, []
    removed = " ".join(src[a:b] for a, b, _ in edits)
    new = _apply(src, edits)
    # module-level classes and functions only the removed code used
    for _ in range(3):
        t = ast.parse(new)
        used = {n.id for n in ast.walk(t) if isinstance(n, ast.Name)} | {n.attr for n in ast.walk(t) if isinstance(n, ast.Attribute)}
        o = _offsets(new)
        dead = [d for d in t.body if isinstance(d, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                and re.search(rf"\b{re.escape(d.name)}\b", removed) and d.name not in used]
        if not dead:
            break
        cut = []
        for d in dead:
            start = min([d.lineno] + [x.lineno for x in d.decorator_list])
            end = d.end_lineno
            nl = new.splitlines(keepends=True)
            while end < len(nl) and not nl[end].strip():   # and the blank lines after it
                end += 1
            cut.append((o[start - 1], o[min(end, len(nl))], ""))
            notes.append(f"line {start}: {type(d).__name__.replace('Def', '').lower()} {d.name}, now unused")
        new = _apply(new, cut)
    return new, notes


def _apply(src: str, edits: list[tuple[int, int, str]]) -> str:
    for a, b, rep in sorted(edits, reverse=True):
        src = src[:a] + rep + src[b:]
    return src


def plan(key: str, variant: str | None, root: Path | None = None) -> dict:
    """Every file under root that mentions the flag, and the diff that removes the variant's code."""
    root = root or code_dir()
    out = {"flag": key, "variant": variant, "files": [], "diff": "", "skipped": []}
    if root is None:
        return out
    pat = re.compile(rf"""["']{re.escape(key)}["']""")
    n = 0
    for p in sorted(root.rglob("*.py")):
        if n >= MAX_FILES or any(part.startswith(".") or part in ("node_modules", "__pycache__", "venv", ".venv") for part in p.parts):
            continue
        n += 1
        try:
            if p.stat().st_size > MAX_BYTES:
                continue
            src = p.read_text()
        except (OSError, UnicodeDecodeError):
            continue
        if not pat.search(src):
            continue
        rel = str(p.relative_to(root))
        refs = [i + 1 for i, ln in enumerate(src.splitlines()) if pat.search(ln)]
        if not variant:
            out["files"].append({"path": rel, "reads_flag_at": refs, "removed": []})
            continue
        try:
            new, notes = remove_variant(src, variant)
        except SyntaxError as e:
            out["skipped"].append(f"{rel}: can't parse ({e.msg})")
            continue
        out["files"].append({"path": rel, "reads_flag_at": refs, "removed": notes})
        if new != src:
            out["diff"] += "".join(difflib.unified_diff(src.splitlines(keepends=True), new.splitlines(keepends=True),
                                                        f"a/{rel}", f"b/{rel}"))
    return out


def propose(g: Graph, incident_id: str, service: str, key: str, variant: str | None, owner: str | None = None) -> dict:
    """Keep the cleanup with the incident: (:Cleanup)-[:FOR]->(:Incident). Once per incident and flag."""
    have = g.read("MATCH (c:Cleanup {incident: $i, flag: $k}) RETURN c.id AS id", {"i": incident_id, "k": key})
    if have:
        return {"id": have[0]["id"], "created": False}
    p = plan(key, variant)
    step = (f"in Flagsmith, remove the variant {variant!r} from {key} (and archive {key} once nothing reads it)"
            if variant else f"in Flagsmith, archive {key} once the code no longer reads it")
    cid = "CL-" + uuid.uuid4().hex[:6].upper()
    g.write("""MATCH (i:Incident {id: $i})
               CREATE (c:Cleanup {id: $id, incident: $i, flag: $k, variant: $v, service: $svc, diff: $diff,
                                  files: $files, skipped: $skipped, flagsmith_step: $step, owner: $owner,
                                  status: 'proposed', at: $t})-[:FOR]->(i)""",
            {"i": incident_id, "id": cid, "k": key, "v": variant, "svc": service, "diff": p["diff"],
             "files": [f"{f['path']}: " + ("; ".join(f["removed"]) or f"reads the flag at line {', '.join(map(str, f['reads_flag_at']))}")
                       for f in p["files"]], "skipped": p["skipped"], "step": step, "owner": owner, "t": int(time.time())})
    return {"id": cid, "created": True, **p, "flagsmith_step": step}


def for_incident(g: Graph, incident_id: str) -> list[dict]:
    return g.read("""MATCH (c:Cleanup {incident: $i}) RETURN c.id AS id, c.flag AS flag, c.variant AS variant,
                     c.service AS service, c.diff AS diff, c.files AS files, c.skipped AS skipped,
                     c.flagsmith_step AS flagsmith_step, c.owner AS owner, c.status AS status ORDER BY c.at""",
                  {"i": incident_id})
