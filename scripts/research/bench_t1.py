"""T1 of the JEV routing study: does a cheap model judge rule conformance on our own code?

Each of the 28 ACTIVE-fixed audit findings in `audit/rulings.jsonl` names the commit that fixed
it. That gives a labelled pair with no model needed: the code the fix changed, as it was before
the fix (history says: violates the finding) and after it (conforms). Both sides are asked with
the same finding text, so a model can't pass by spotting the topic.

Called from route_bench.py (`build`, `run`, `report`). Results go to the same SQLite file;
a stored answer is never asked again (the table is the cache).
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import random
import re
import sqlite3
import statistics
import subprocess
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import route_bench as rb

T1_SCHEMA = """
CREATE TABLE IF NOT EXISTS t1_tasks (
    id TEXT PRIMARY KEY, finding_id TEXT, side TEXT, fix_sha TEXT, finding TEXT, code TEXT,
    label TEXT, chars INTEGER);
CREATE TABLE IF NOT EXISTS bench_rows (
    task_id TEXT, arm TEXT, wording TEXT, choice TEXT, confidence REAL, probs TEXT, cost REAL,
    latency_ms INTEGER, input_tokens INTEGER, output_tokens INTEGER, error TEXT, created TEXT,
    PRIMARY KEY (task_id, arm, wording));
"""


def ensure_schema(con: sqlite3.Connection) -> None:
    """T1's tables, plus the task_set column added for the pilot set (old rows are 't1')."""
    con.executescript(T1_SCHEMA)
    cols = {row[1] for row in con.execute("PRAGMA table_info(t1_tasks)")}
    if "task_set" not in cols:
        con.execute("ALTER TABLE t1_tasks ADD COLUMN task_set TEXT NOT NULL DEFAULT 't1'")
        con.commit()


JEV_MODEL = "jev-1.14.0"
ARM_MODELS = {
    "jev": JEV_MODEL,
    "haiku": "claude-haiku-5-5",
    "haiku_medium": "claude-haiku-5-5",
    "sonnet": "claude-sonnet-5-5",
    "opus": "claude-opus-5-5",
}
ARM_EFFORT = {"haiku": "low", "haiku_medium": "medium", "sonnet": "low", "opus": "high"}
WORDINGS = {
    "w1": "Does the code in `code` still have the problem described in `finding`?",
    "w2": "`finding` describes a defect an audit found. Is that defect present in `code`?",
    "w3": "A careful reviewer checks `code` against `finding`. Would the reviewer say the code "
    "violates it?",
    # the pilot set: an agreed rule in plain words, not an audit finding (J24 keeps w1's role)
    "r1": "Does the code in `code` go against the agreed rule in `finding`?",
}
CHOICES = {
    "violates": "the problem described is present in this code",
    "conforms": "the problem described is not present in this code",
    "unclear": "the code shown is not enough to tell",
}
RULE_CHOICES = {
    "violates": "the code goes against the rule",
    "conforms": "the code follows the rule",
    "unclear": "the code shown is not enough to tell",
}


def choices_for(wording: str) -> dict[str, str]:
    return RULE_CHOICES if wording.startswith("r") else CHOICES


MAX_CODE_CHARS = 12_000  # about 3k tokens a side
STOP_AFTER_ERRORS = 3
FIX_HINT = re.compile(
    r"fixed|fix in|PR #\d+|REVISED|AUD-R\d+|verdicts\.jsonl|superseded|retir", re.IGNORECASE
)


# ---- build ----------------------------------------------------------------------------------
def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], capture_output=True, text=True, encoding="utf-8", check=True
    ).stdout


def _jsonl(path: Path) -> list[dict[str, object]]:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    return [r for r in rows if isinstance(r, dict)]


def _strip_fix_hints(text: str) -> str:
    """Drop sentences that say how or when the finding was fixed: they would leak the label."""
    sentences = re.split(r"(?<=[.;])\s+", text)
    return " ".join(s for s in sentences if not FIX_HINT.search(s)).strip()


def finding_text(finding: dict[str, object], verdict: dict[str, object] | None) -> str:
    parts = [f"Audit finding {finding.get('id')} in {finding.get('file')}."]
    parts.append(_strip_fix_hints(str(finding.get("evidence", ""))))
    parts.append(_strip_fix_hints(str(finding.get("recommended_change", ""))))
    if verdict and verdict.get("proof_line"):
        parts.append("Proof: " + _strip_fix_hints(str(verdict["proof_line"])))
    return "\n".join(p for p in parts if p)


@dataclass(frozen=True)
class Sides:
    before: str
    after: str


CODE_SUFFIXES = (".py", ".sql", ".toml", ".ts", ".tsx", ".liq", "Procfile")


def _is_code(path: str) -> bool:
    return (
        path.endswith(CODE_SUFFIXES)
        and not path.startswith(("tests/", "audit/"))
        and "/tests/" not in path
    )


def _hunks(diff: str) -> list[tuple[str, list[str], list[str]]]:
    """(file, before lines, after lines) per hunk of a unified diff."""
    out: list[tuple[str, list[str], list[str]]] = []
    path = ""
    for line in diff.splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else ""
        elif line.startswith(("diff --git", "index ", "--- ", "new file", "deleted file")):
            continue
        elif line.startswith("@@"):
            out.append((path, [], []))
        elif out:
            _, before, after = out[-1]
            if line.startswith("-"):
                before.append(line[1:])
            elif line.startswith("+"):
                after.append(line[1:])
            else:
                before.append(line[1:])
                after.append(line[1:])
    return out


def fix_sides(sha: str, prefer_file: str) -> Sides | None:
    """The code a fix commit changed, before and after, from its non-test code hunks.

    Hunks in the finding's own file come first. Whole hunks are added while both sides stay
    under the size cap, so the two sides always differ and nothing is cut mid-hunk.
    """
    names = [n for n in _git("show", "--format=", "--name-only", sha).splitlines() if n]
    files = [n for n in names if _is_code(n)]
    if not files:
        return None
    hunks = _hunks(_git("show", "--format=", "-U4", sha, "--", *files))
    hunks.sort(key=lambda h: (h[0] != prefer_file, len(h[1]) + len(h[2])))
    before: list[str] = []
    after: list[str] = []
    for path, b, a in hunks:
        if b == a:
            continue
        nb = len("\n".join(before + b)) + len(path) + 8
        na = len("\n".join(after + a)) + len(path) + 8
        if before and (nb > MAX_CODE_CHARS or na > MAX_CODE_CHARS):
            continue
        before += [f"# {path}", *b, "..."]
        after += [f"# {path}", *a, "..."]
    if not any(line.strip() for line in before if not line.startswith(("# ", "..."))):
        return None
    sides = Sides("\n".join(before)[:MAX_CODE_CHARS], "\n".join(after)[:MAX_CODE_CHARS])
    return sides if sides.before != sides.after else None


def build(con: sqlite3.Connection, audit_dir: Path) -> dict[str, object]:
    ensure_schema(con)
    findings = {
        str(f["id"]): f
        for name in ("triage", "eda")
        for f in _jsonl(audit_dir / name / "findings.jsonl")
    }
    verdicts = {str(v["id"]): v for v in _jsonl(audit_dir / "triage" / "verdicts.jsonl")}
    made = skipped = 0
    skipped_ids: list[str] = []
    for record in _jsonl(audit_dir / "rulings.jsonl"):
        if record.get("status") != "ACTIVE-fixed":
            continue
        fid = str(record["id"])
        shas = re.findall(r"\bas ([0-9a-f]{7,40})\b", str(record.get("ruling", "")))
        finding = findings.get(fid)
        sides = fix_sides(shas[0], str(finding.get("file", ""))) if shas and finding else None
        if finding is None or sides is None:
            skipped += 1
            skipped_ids.append(fid)
            continue
        text = finding_text(finding, verdicts.get(fid))
        for side, code, label in (
            ("before", sides.before, "violates"),
            ("after", sides.after, "conforms"),
        ):
            tid = hashlib.sha256(f"{fid}|{side}|{text}|{code}".encode()).hexdigest()[:16]
            _insert_task(con, (tid, fid, side, shas[0], text, code, label), "t1")
            made += 1
    con.commit()
    return {"tasks": made, "findings_skipped": skipped, "skipped_ids": skipped_ids}


def _insert_task(con: sqlite3.Connection, row: tuple[str, ...], task_set: str) -> None:
    tid, fid, side, sha, text, code, label = row
    con.execute(
        "INSERT OR REPLACE INTO t1_tasks "
        "(id, finding_id, side, fix_sha, finding, code, label, chars, task_set) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (tid, fid, side, sha, text, code, label, len(text) + len(code), task_set),
    )


# ---- the pilot set: plain-language rules on the artist-model branch ---------------------------
# The audit's "violates" notes describe the drift, which would give the answer away, so each one
# gets the agreed text the audit quoted instead, plus the code windows that show both sides.
# Ledger and ARCHITECTURE rows whose other side is a fact outside the code are left out.
PILOT_VIOLATIONS: dict[str, tuple[str, str, list[tuple[str, int]]]] = {
    "backend/services/performance_service.py:224": (
        "3a SPEC D5 and E3; 3a PR 2 question B (accepted 2026-11-11)",
        "When the copy behind a line's stored performance moves away and no other copy takes "
        'it over, "the line is released to the default (logged) and goes back on Credit picks '
        'as a proposal." Accepted answer: "It keeps its match and goes back on your Credit '
        'picks list later."',
        [
            ("backend/services/performance_service.py", 224),
            ("backend/services/credit_pick_service.py", 126),
        ],
    ),
    "backend/domain/credit_picks.py:132": (
        "3a SPEC S8; 2b D4; #248 question C",
        "A version line is one recognised by `read_log_version` under the Unmapped page's "
        'predicate. "Album Version", "LP Version" and "Original Mix" read as the original, and '
        'originals are "never on the Unmapped page."',
        [("backend/domain/credit_picks.py", 132), ("backend/domain/version_pages.py", 22)],
    ),
    "backend/services/link_evidence.py:208": (
        "AUD-R036; design C24",
        '"MusicBrainz only for names still undecided, stopping once every word of the name is '
        'explained or the sources run out."',
        [("backend/services/link_evidence.py", 208)],
    ),
    "ARCHITECTURE.md:870": (
        "AUD-R083",
        "matches.work_id is retired (migration 0055) together with its index: a match no "
        "longer points at a work, and nothing may describe or rely on a match's work.",
        [("ARCHITECTURE.md", 870)],
    ),
    "frontend/src/pages/library/MergeList.tsx:201": (
        "AUD-R088; 3b D50",
        "A work with no credited artist reads 'No credited artist' wherever such a work is named.",
        [("frontend/src/pages/library/MergeList.tsx", 201)],
    ),
}
PILOT_WINDOW = 20  # lines each side of the cited line


def _window(commit: str, path: str, line: int) -> str:
    lines = _git("show", f"{commit}:{path}").splitlines()
    lo, hi = max(1, line - PILOT_WINDOW), min(len(lines), line + PILOT_WINDOW)
    body = "\n".join(f"{n:>5} {lines[n - 1]}" for n in range(lo, hi + 1))
    return f"# {path} (lines {lo}-{hi} at {commit})\n{body}"


def _pilot_labels(report: Path) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    in_block = False
    for line in report.read_text(encoding="utf-8").splitlines():
        if line.startswith("```jsonl"):
            in_block = True
        elif line.startswith("```"):
            in_block = False
        elif in_block and line.strip():
            row = json.loads(line)
            if isinstance(row, dict):
                rows.append(row)
    return rows


def build_pilot(con: sqlite3.Connection, report: Path) -> dict[str, object]:
    """The pilot set from the artist-model drift audit's labels (README §5.7)."""
    ensure_schema(con)
    made: dict[str, int] = {"violates": 0, "conforms": 0}
    skipped = 0
    for row in _pilot_labels(report):
        ref, commit = str(row.get("path")), str(row.get("commit"))
        note, verdict = str(row.get("note", "")), str(row.get("verdict"))
        if verdict == "violates" and ref in PILOT_VIOLATIONS:
            source, rule, spots = PILOT_VIOLATIONS[ref]
        elif verdict == "conforms" and note.startswith("Agreed: "):
            path, _, num = ref.rpartition(":")
            source, rule = str(row.get("ruling_or_spec_ref")), note.removeprefix("Agreed: ")
            spots = [(path, int(num))]
        else:
            skipped += 1  # unclear, commentary-only, or a side outside the code
            continue
        text = f"Agreed rule ({source}):\n{rule}"
        code = "\n...\n".join(_window(commit, p, n) for p, n in spots)[:MAX_CODE_CHARS]
        tid = hashlib.sha256(f"pilot|{ref}|{text}".encode()).hexdigest()[:16]
        _insert_task(con, (tid, ref, verdict, commit, text, code, verdict), "pilot")
        made[verdict] += 1
    con.commit()
    return {"tasks": sum(made.values()), "by_label": made, "skipped": skipped}


# ---- run ------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Task:
    id: str
    finding: str
    code: str
    label: str
    chars: int


@dataclass(frozen=True)
class Reply:
    choice: str
    confidence: float
    probs: dict[str, float]
    input_tokens: int
    output_tokens: int
    cost: float


def load_key(name: str) -> str | None:
    """A key from the environment, or from the user's stored environment on Windows (a `setx`
    does not reach a process that is already running). Never printed or logged."""
    value = os.environ.get(name)
    if value:
        return value
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            stored = winreg.QueryValueEx(k, name)[0]
            return stored if isinstance(stored, str) and stored else None
    except (ImportError, OSError):
        return None


def _num(value: object) -> float:
    return float(value) if isinstance(value, int | float) else 0.0


def jev_caller(key: str) -> Callable[[Task, str], Reply]:
    from typesafe_sdk import TypeSafeClient

    client = TypeSafeClient(api_key=key, timeout=120.0)

    def ask(task: Task, wording: str) -> Reply:
        res = client.system_one(
            state={"finding": task.finding, "code": task.code},
            questions={
                "verdict": {
                    "type": "choice",
                    "instructions": WORDINGS[wording],
                    "criteria": choices_for(wording),
                }
            },
            model=JEV_MODEL,
        )
        answer = res.answers["verdict"]
        raw_probs = getattr(answer, "probabilities", None)
        probs = (
            {str(k): _num(v) for k, v in raw_probs.items()} if isinstance(raw_probs, dict) else {}
        )
        tokens = int(_num(getattr(res.usage, "input_tokens", 0)))
        return Reply(
            str(answer.choice),
            _num(answer.confidence),
            probs,
            tokens,
            0,
            tokens * rb.JEV_PER_MTOK_IN / rb.MTOK,
        )

    return ask


SYSTEM = (
    "You check code against a defect an audit described, or against an agreed rule. "
    "Answer only from the code shown. "
    "`confidence` is your probability, from 0 to 1, that your verdict is right."
)
SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": list(CHOICES)},
        "confidence": {"type": "number"},
    },
    "required": ["verdict", "confidence"],
    "additionalProperties": False,
}


def claude_caller(key: str, model: str, effort: str) -> Callable[[Task, str], Reply]:
    import anthropic

    client = anthropic.Anthropic(api_key=key)

    def ask(task: Task, wording: str) -> Reply:
        prompt = (
            f"{WORDINGS[wording]}\n\nOptions: "
            + "; ".join(f"{k}: {v}" for k, v in choices_for(wording).items())
            + f"\n\n<finding>\n{task.finding}\n</finding>\n\n<code>\n{task.code}\n</code>"
        )
        msg = client.messages.create(
            model=model,
            max_tokens=4096,
            system=SYSTEM,
            messages=[{"role": "user", "content": prompt}],
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": SCHEMA}},
        )
        if msg.stop_reason == "refusal":
            raise RuntimeError("refusal")
        text = next(b.text for b in msg.content if b.type == "text")
        data = json.loads(text)
        u = msg.usage
        usage = rb.Usage(
            u.input_tokens,
            u.cache_creation_input_tokens or 0,
            0,
            u.cache_read_input_tokens or 0,
            u.output_tokens,
        )
        price = rb.price_for(model, usage)
        cost = rb.dollars(price, usage) if price else 0.0
        return Reply(
            str(data["verdict"]),
            _num(data["confidence"]),
            {},
            usage.prompt_tokens,
            usage.output,
            cost,
        )

    return ask


def estimate_task_cost(arm: str, task: Task) -> float:
    tokens = task.chars // 4 + 400
    if arm == "jev":
        return tokens * rb.JEV_PER_MTOK_IN / rb.MTOK
    out = {"haiku": 400, "haiku_medium": 800, "sonnet": 600, "opus": 1500}[arm]
    usage = rb.Usage(tokens, 0, 0, 0, out)
    price = rb.price_for(ARM_MODELS[arm], usage)
    return rb.dollars(price, usage) if price else 0.0


def tasks_for(con: sqlite3.Connection, arm: str, sample: float, task_set: str) -> list[Task]:
    rows = [
        Task(*r)
        for r in con.execute(
            "SELECT id, finding, code, label, chars FROM t1_tasks WHERE task_set = ? ORDER BY id",
            (task_set,),
        )
    ]
    if arm != "opus":
        return rows
    # the reference runs where a cheap arm disagreed with history, plus a random sample
    disagree = {
        tid
        for (tid,) in con.execute(
            "SELECT DISTINCT b.task_id FROM bench_rows b JOIN t1_tasks t ON t.id = b.task_id "
            "WHERE b.arm IN ('jev','haiku') AND b.error IS NULL AND b.choice != t.label"
        )
    }
    rng = random.Random(20261201)
    return [t for t in rows if t.id in disagree or rng.random() < sample]


@dataclass
class RunState:
    spent: float = 0.0
    calls: int = 0
    errors: int = 0
    stop: str = ""


def run(
    con: sqlite3.Connection,
    arm: str,
    wordings: list[str],
    max_dollars: float,
    dry_run: bool,
    sample: float = 0.1,
    workers: int = 4,
    task_set: str = "t1",
) -> dict[str, object]:
    ensure_schema(con)
    tasks = tasks_for(con, arm, sample, task_set)
    done = {
        (t, w)
        for t, w in con.execute(
            "SELECT task_id, wording FROM bench_rows WHERE arm = ? AND error IS NULL", (arm,)
        )
    }
    todo = [(t, w) for t in tasks for w in wordings if (t.id, w) not in done]
    estimate = sum(estimate_task_cost(arm, t) for t, _ in todo)
    plan = {
        "arm": arm,
        "wordings": wordings,
        "calls_todo": len(todo),
        "already_stored": len(done),
        "estimate_dollars": round(estimate, 4),
        "max_dollars": max_dollars,
    }
    if dry_run:
        return plan
    # its own variable name: a user-wide ANTHROPIC_API_KEY would also change Claude Code's billing
    key = load_key("TYPESAFE_API_KEY" if arm == "jev" else "ROUTE_BENCH_ANTHROPIC_API_KEY")
    if not key:
        return {**plan, "stopped": "no API key in the environment"}
    ask = jev_caller(key) if arm == "jev" else claude_caller(key, ARM_MODELS[arm], ARM_EFFORT[arm])
    state, lock = RunState(), threading.Lock()

    def one(item: tuple[Task, str]) -> None:
        task, wording = item
        with lock:
            if state.stop or state.spent + estimate_task_cost(arm, task) > max_dollars:
                state.stop = state.stop or "budget"
                return
        started = time.perf_counter()
        try:
            reply = ask(task, wording)
            error = None
        except Exception as exc:  # noqa: BLE001 -- the run's error boundary: record and count
            reply, error = None, f"{type(exc).__name__}: {str(exc)[:200]}"
        ms = int((time.perf_counter() - started) * 1000)
        with lock:
            state.calls += 1
            if reply is None:
                state.errors += 1
                if state.errors >= STOP_AFTER_ERRORS:
                    state.stop = f"{STOP_AFTER_ERRORS} errors in a row: {error}"
            else:
                state.errors = 0
                state.spent += reply.cost
            con.execute(
                "INSERT OR REPLACE INTO bench_rows VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    task.id,
                    arm,
                    wording,
                    reply.choice if reply else None,
                    reply.confidence if reply else None,
                    json.dumps(reply.probs) if reply else None,
                    reply.cost if reply else 0.0,
                    ms,
                    reply.input_tokens if reply else 0,
                    reply.output_tokens if reply else 0,
                    error,
                    datetime.now(UTC).isoformat(timespec="seconds"),
                ),
            )
            con.commit()

    con_lock_safe = workers if arm != "opus" else 2
    with ThreadPoolExecutor(con_lock_safe) as pool:
        list(pool.map(one, todo))
    return {
        **plan,
        "calls": state.calls,
        "spent_dollars": round(state.spent, 4),
        "stopped": state.stop or "finished",
    }


# ---- report ---------------------------------------------------------------------------------
def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return (round(centre - half, 3), round(centre + half, 3))


def kappa(pairs: list[tuple[str, str]]) -> float:
    if not pairs:
        return 0.0
    cats = sorted({c for p in pairs for c in p})
    n = len(pairs)
    observed = sum(a == b for a, b in pairs) / n
    expected = sum(
        (sum(a == c for a, _ in pairs) / n) * (sum(b == c for _, b in pairs) / n) for c in cats
    )
    return round((observed - expected) / (1 - expected), 3) if expected < 1 else 1.0


def calibration(rows: list[tuple[float, bool]]) -> dict[str, object]:
    buckets = [(0.0, 0.5), (0.5, 0.7), (0.7, 0.9), (0.9, 1.01)]
    out: dict[str, object] = {}
    ece = 0.0
    for lo, hi in buckets:
        sel = [(c, ok) for c, ok in rows if lo <= c < hi]
        if sel:
            acc = sum(ok for _, ok in sel) / len(sel)
            conf = statistics.fmean(c for c, _ in sel)
            ece += len(sel) / len(rows) * abs(acc - conf)
            out[f"{lo:.1f}-{min(hi, 1.0):.1f}"] = {
                "n": len(sel),
                "accuracy": round(acc, 3),
                "mean_conf": round(conf, 3),
            }
    out["ece"] = round(ece, 3) if rows else None
    firm = [ok for c, ok in rows if c >= 0.9]
    out["accuracy_at_conf_0.9"] = round(sum(firm) / len(firm), 3) if firm else None
    out["coverage_at_conf_0.9"] = round(len(firm) / len(rows), 3) if rows else None
    return out


def report(con: sqlite3.Connection, task_set: str = "t1") -> dict[str, object]:
    ensure_schema(con)
    labels = dict(con.execute("SELECT id, label FROM t1_tasks WHERE task_set = ?", (task_set,)))
    positives = sum(1 for v in labels.values() if v == "violates")
    n_tasks = len(labels)
    groups: dict[tuple[str, str], list[tuple[str, str, float, float, int]]] = {}
    for tid, arm, wording, choice, conf, cost, ms in con.execute(
        "SELECT task_id, arm, wording, choice, confidence, cost, latency_ms FROM bench_rows "
        "WHERE error IS NULL"
    ):
        if tid in labels:
            groups.setdefault((arm, wording), []).append(
                (str(choice), labels[tid], float(conf or 0), float(cost or 0), int(ms or 0))
            )
    arms: dict[str, object] = {}
    for (arm, wording), rows in sorted(groups.items()):
        pos = [r for r in rows if r[1] == "violates"]
        flagged = [r for r in rows if r[0] == "violates"]
        tp = sum(r[0] == "violates" for r in pos)
        lat = sorted(r[4] for r in rows)
        arms[f"{arm}/{wording}"] = {
            "n": len(rows),
            "accuracy": round(sum(r[0] == r[1] for r in rows) / len(rows), 3),
            "kappa": kappa([(r[0], r[1]) for r in rows]),
            "recall": round(tp / len(pos), 3) if pos else None,
            "recall_95ci": wilson(tp, len(pos)),
            "precision": round(tp / len(flagged), 3) if flagged else None,
            # on conforming code: how often it raises a false flag, and how often it clears it
            "false_flag_rate": _share([r for r in rows if r[1] == "conforms"], "violates"),
            "cleared_rate": _share([r for r in rows if r[1] == "conforms"], "conforms"),
            "unclear_rate": round(sum(r[0] == "unclear" for r in rows) / len(rows), 3),
            "cost_per_task": round(statistics.fmean(r[3] for r in rows), 6),
            "latency_ms_p50": lat[len(lat) // 2],
            "latency_ms_p95": lat[min(len(lat) - 1, int(len(lat) * 0.95))],
            "calibration": calibration([(r[2], r[0] == r[1]) for r in rows]),
        }
    majority = max(positives, n_tasks - positives) / n_tasks if n_tasks else 0.0
    return {
        "task_set": task_set,
        "tasks": n_tasks,
        "positives": positives,
        "majority_baseline_accuracy": round(majority, 3),
        "arms": arms,
    }


def _share(rows: list[tuple[str, str, float, float, int]], choice: str) -> float | None:
    return round(sum(r[0] == choice for r in rows) / len(rows), 3) if rows else None
