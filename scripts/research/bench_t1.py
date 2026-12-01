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
}
CHOICES = {
    "violates": "the problem described is present in this code",
    "conforms": "the problem described is not present in this code",
    "unclear": "the code shown is not enough to tell",
}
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
    con.executescript(T1_SCHEMA)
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
            con.execute(
                "INSERT OR REPLACE INTO t1_tasks VALUES (?,?,?,?,?,?,?,?)",
                (tid, fid, side, shas[0], text, code, label, len(text) + len(code)),
            )
            made += 1
    con.commit()
    return {"tasks": made, "findings_skipped": skipped, "skipped_ids": skipped_ids}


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
                    "criteria": CHOICES,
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
    "You check code against a defect an audit described. Answer only from the code shown. "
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
            + "; ".join(f"{k}: {v}" for k, v in CHOICES.items())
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


def tasks_for(con: sqlite3.Connection, arm: str, sample: float) -> list[Task]:
    rows = [
        Task(*r)
        for r in con.execute("SELECT id, finding, code, label, chars FROM t1_tasks ORDER BY id")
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
) -> dict[str, object]:
    con.executescript(T1_SCHEMA)
    tasks = tasks_for(con, arm, sample)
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


def report(con: sqlite3.Connection) -> dict[str, object]:
    con.executescript(T1_SCHEMA)
    labels = dict(con.execute("SELECT id, label FROM t1_tasks"))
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
            "unclear_rate": round(sum(r[0] == "unclear" for r in rows) / len(rows), 3),
            "cost_per_task": round(statistics.fmean(r[3] for r in rows), 6),
            "latency_ms_p50": lat[len(lat) // 2],
            "latency_ms_p95": lat[min(len(lat) - 1, int(len(lat) * 0.95))],
            "calibration": calibration([(r[2], r[0] == r[1]) for r in rows]),
        }
    return {"tasks": n_tasks, "majority_baseline_accuracy": 0.5, "arms": arms}
