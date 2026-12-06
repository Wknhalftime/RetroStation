"""Route-bench: the measuring tool for the JEV model-routing study (docs/research/jev-routing).

Everything here is offline. It reads Claude Code session transcripts from this machine into one
SQLite file and reports from it; it never calls a model API and never sends a transcript anywhere.

Subcommands:
  harvest   read transcripts into SQLite: real user prompts, and per-message token usage by model.
  profile   API-list-price spend by model and effort, and cost per user prompt; stored as a run.
  estimate  dollar estimate for a benchmark of N sampled tasks per arm; stored as a run.

The database holds Lance's prompt text, so it lives outside git (see --db) and is never committed.
Prices are the Anthropic list prices read from platform.claude.com/docs/en/about-claude/pricing on
2026-12-01, and the TypeSafe price from docs.typesafe.ai/models.md the same day.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import statistics
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

PRICES_CHECKED = "2026-12-01"
DEFAULT_PROJECTS = Path.home() / ".claude" / "projects"
DEFAULT_DB = Path("docs/research/jev-routing/data/route_bench.sqlite")
MTOK = 1_000_000
HAIKU_LONG_PROMPT = 100_000  # Haiku 5.5 bills a higher tier above this many prompt tokens


@dataclass(frozen=True)
class Price:
    """USD per million tokens."""

    base_in: float
    write_5m: float
    write_1h: float
    cache_read: float
    out: float


PRICES: dict[str, Price] = {
    "claude-fable-5-2": Price(8, 10, 16, 0.20, 40),
    # Fable 5.1 / 5: base, read and output from the page; cache writes INFERRED (1.25x / 2x base)
    "claude-fable-5-1": Price(10, 12.5, 20, 0.25, 50),
    "claude-fable-5": Price(10, 12.5, 20, 0.25, 50),
    "claude-opus-5-5": Price(4, 5, 8, 0.20, 20),
    "claude-opus-5": Price(5, 6.25, 10, 0.50, 25),
    "claude-opus-4-8": Price(5, 6.25, 10, 0.50, 25),
    "claude-opus-4-7": Price(5, 6.25, 10, 0.50, 25),
    "claude-opus-4-6": Price(5, 6.25, 10, 0.50, 25),
    "claude-sonnet-5-5": Price(2, 2.5, 4, 0.10, 10),
    "claude-sonnet-5": Price(2, 2.5, 4, 0.20, 10),
    "claude-sonnet-4-6": Price(3, 3.75, 6, 0.30, 15),
    "claude-haiku-5-5": Price(0.10, 0.125, 0.20, 0.01, 0.50),
    "claude-haiku-4-5": Price(1, 1.25, 2, 0.10, 5),
}
HAIKU_5_5_LONG = Price(0.50, 0.625, 1, 0.05, 2.50)
# TypeSafe Jev: input only, output free, no caching (docs.typesafe.ai/models.md)
JEV_PER_MTOK_IN = 0.042

SCHEMA = """
CREATE TABLE IF NOT EXISTS prompts (
    id TEXT PRIMARY KEY, session TEXT, project TEXT, ts TEXT, chars INTEGER, text TEXT);
CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY, session TEXT, project TEXT, ts TEXT, model TEXT, effort TEXT,
    sidechain INTEGER, prompt_id TEXT, input INTEGER, write_5m INTEGER, write_1h INTEGER,
    cache_read INTEGER, output INTEGER);
CREATE TABLE IF NOT EXISTS asks (
    id TEXT PRIMARY KEY, session TEXT, project TEXT, ts TEXT, questions TEXT, answer TEXT);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY, kind TEXT, created TEXT, params TEXT, result TEXT);
"""


@dataclass(frozen=True)
class Usage:
    input: int
    write_5m: int
    write_1h: int
    cache_read: int
    output: int

    @property
    def prompt_tokens(self) -> int:
        return self.input + self.write_5m + self.write_1h + self.cache_read


def price_for(model: str, usage: Usage) -> Price | None:
    """The price row for a model, or None for a model with no list price here (e.g. synthetic)."""
    base = model.removesuffix("[1m]")
    if base.startswith("claude-haiku-4-5"):
        base = "claude-haiku-4-5"
    if base == "claude-haiku-5-5" and usage.prompt_tokens > HAIKU_LONG_PROMPT:
        return HAIKU_5_5_LONG
    return PRICES.get(base)


def dollars(price: Price, usage: Usage) -> float:
    return (
        usage.input * price.base_in
        + usage.write_5m * price.write_5m
        + usage.write_1h * price.write_1h
        + usage.cache_read * price.cache_read
        + usage.output * price.out
    ) / MTOK


def _count(value: object) -> int:
    """A token count from a usage field: an int, or zero for a missing or null field."""
    return value if isinstance(value, int) else 0


def parse_usage(raw: dict[str, object], outer_model: str) -> dict[str, Usage]:
    """Token counts from a transcript's usage block, per model that ran.

    Claude Code records the real counts under `iterations` and may leave the top-level counts at
    zero, so iterations win when present. An advisor iteration names its own model and is priced
    as that model. The cache-write split comes from `cache_creation`.
    """
    iterations = raw.get("iterations")
    rows = iterations if isinstance(iterations, list) and iterations else [raw]
    totals: dict[str, list[int]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        model = row.get("model")
        key = model if isinstance(model, str) and model else outer_model
        total = totals.setdefault(key, [0, 0, 0, 0, 0])
        creation = row.get("cache_creation")
        w5 = w1 = 0
        if isinstance(creation, dict):
            w5 = _count(creation.get("ephemeral_5m_input_tokens"))
            w1 = _count(creation.get("ephemeral_1h_input_tokens"))
        else:
            w5 = _count(row.get("cache_creation_input_tokens"))
        counts = (
            _count(row.get("input_tokens")),
            w5,
            w1,
            _count(row.get("cache_read_input_tokens")),
            _count(row.get("output_tokens")),
        )
        total[:] = [a + b for a, b in zip(total, counts, strict=True)]
    return {model: Usage(*t) for model, t in totals.items()}


def real_prompt_text(line: dict[str, object]) -> str | None:
    """The text a person typed, or None for tool results, summaries and harness-injected turns.

    `turnOrigin` marks turns the app or another session sent (task_notification, sdk,
    host_synthetic, auto_continuation); only "human", or no origin (older versions), counts.
    """
    if line.get("type") != "user" or line.get("isMeta") or line.get("isCompactSummary"):
        return None
    if line.get("turnOrigin") not in (None, "human"):
        return None
    if line.get("isVisibleInTranscriptOnly") or line.get("isSidechain"):
        return None
    message = line.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        texts = [
            b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"
        ]
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return None
        content = "\n".join(texts)
    if not isinstance(content, str) or not content.strip():
        return None
    if content.lstrip().startswith(
        (
            "<command-",
            "<local-command",
            "<system-reminder>",
            "<task-notification>",
            "<side-sessions-event>",
        )
    ):
        return None
    return content


def transcript_lines(path: Path) -> Iterator[dict[str, object]]:
    with path.open(encoding="utf-8", errors="replace") as handle:
        for raw in handle:
            try:
                line = json.loads(raw)
            except json.JSONDecodeError:
                continue  # a line cut short by a crash; the rest of the file is still good
            if isinstance(line, dict):
                yield line


def content_blocks(line: dict[str, object]) -> list[dict[str, object]]:
    message = line.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def record_asks(con: sqlite3.Connection, line: dict[str, object], project: str) -> None:
    """AskUserQuestion calls, and the answer Lance gave, which arrives as the call's tool result."""
    for block in content_blocks(line):
        if block.get("type") == "tool_use" and block.get("name") == "AskUserQuestion":
            tool_input = block.get("input")
            questions = tool_input.get("questions") if isinstance(tool_input, dict) else None
            con.execute(
                "INSERT OR IGNORE INTO asks VALUES (?,?,?,?,?,NULL)",
                (
                    block.get("id"),
                    line.get("sessionId"),
                    project,
                    line.get("timestamp"),
                    json.dumps(questions),
                ),
            )
        elif block.get("type") == "tool_result":
            result = block.get("content")
            if isinstance(result, list):
                result = "\n".join(str(r.get("text", "")) for r in result if isinstance(r, dict))
            con.execute(
                "UPDATE asks SET answer = ? WHERE id = ? AND answer IS NULL",
                (str(result), block.get("tool_use_id")),
            )


def harvest_file(con: sqlite3.Connection, path: Path, project: str) -> tuple[int, int]:
    prompts = messages = 0
    current_prompt: str | None = None
    for line in transcript_lines(path):
        record_asks(con, line, project)
        text = real_prompt_text(line)
        if text is not None:
            current_prompt = str(line.get("uuid"))
            con.execute(
                "INSERT OR IGNORE INTO prompts VALUES (?,?,?,?,?,?)",
                (
                    current_prompt,
                    line.get("sessionId"),
                    project,
                    line.get("timestamp"),
                    len(text),
                    text,
                ),
            )
            prompts += 1
            continue
        message = line.get("message")
        if line.get("type") != "assistant" or not isinstance(message, dict):
            continue
        usage_raw = message.get("usage")
        if not isinstance(usage_raw, dict) or not message.get("id"):
            continue
        outer = str(message.get("model"))
        for model, u in parse_usage(usage_raw, outer).items():
            # one API message is split over several lines that repeat its usage: one row per id;
            # an advisor's share gets its own row so it is priced as its own model
            row_id = str(message["id"]) if model == outer else f"{message['id']}#{model}"
            con.execute(
                """INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET output = max(output, excluded.output)""",
                (
                    row_id,
                    line.get("sessionId"),
                    project,
                    line.get("timestamp"),
                    model,
                    line.get("effort"),
                    int(bool(line.get("isSidechain"))),
                    current_prompt,
                    u.input,
                    u.write_5m,
                    u.write_1h,
                    u.cache_read,
                    u.output,
                ),
            )
        messages += 1
    return prompts, messages


def harvest(con: sqlite3.Connection, projects: Path, prefix: str) -> dict[str, int]:
    files = sorted(
        p
        for d in projects.iterdir()
        if d.is_dir() and d.name.startswith(prefix)
        for p in d.rglob("*.jsonl")
    )
    totals = {"files": 0, "prompt_lines": 0, "message_lines": 0}
    for path in files:
        project = path.relative_to(projects).parts[0]
        p, m = harvest_file(con, path, project)
        con.commit()
        totals["files"] += 1
        totals["prompt_lines"] += p
        totals["message_lines"] += m
    return totals


def message_rows(con: sqlite3.Connection) -> Iterator[tuple[str, str, str | None, int, Usage]]:
    for mid, model, effort, sidechain, *counts in con.execute(
        "SELECT id, model, effort, sidechain, input, write_5m, write_1h, cache_read, output "
        "FROM messages"
    ):
        yield mid, str(model), effort, int(sidechain), Usage(*counts)


def by_category(price: Price, usage: Usage) -> dict[str, float]:
    return {
        "input": usage.input * price.base_in / MTOK,
        "cache_write_5m": usage.write_5m * price.write_5m / MTOK,
        "cache_write_1h": usage.write_1h * price.write_1h / MTOK,
        "cache_read": usage.cache_read * price.cache_read / MTOK,
        "output": usage.output * price.out / MTOK,
    }


def switch_cost(con: sqlite3.Connection) -> dict[str, object]:
    """What moving one main-session Opus 5.5 turn to Sonnet 5.5 would cost in cache alone.

    Caches are per model, so a turn on another model re-writes the whole conversation prefix
    instead of reading it. Compares that write with the read the turn pays on Opus today.
    """
    contexts = sorted(
        float(u.prompt_tokens)
        for _, model, _, sidechain, u in message_rows(con)
        if model == "claude-opus-5-5" and not sidechain and u.prompt_tokens
    )
    q = _quantiles(contexts)
    if "p50" not in q:
        return {"context_tokens": q}
    p50 = q["p50"]
    opus, sonnet = PRICES["claude-opus-5-5"], PRICES["claude-sonnet-5-5"]
    return {
        "context_tokens": q,
        "p50_opus_cache_read_dollars": round(p50 * opus.cache_read / MTOK, 4),
        "p50_sonnet_rewrite_1h_dollars": round(p50 * sonnet.write_1h / MTOK, 4),
        "p50_sonnet_rewrite_5m_dollars": round(p50 * sonnet.write_5m / MTOK, 4),
    }


def duplicate_prompts(con: sqlite3.Connection, min_chars: int = 40) -> dict[str, object]:
    """How often a prompt's text, case and spacing ignored, was typed before: the ceiling on an
    exact-match prompt cache's hit rate."""
    seen: dict[str, int] = {}
    for (text,) in con.execute("SELECT text FROM prompts WHERE chars >= ?", (min_chars,)):
        key = " ".join(str(text).lower().split())
        seen[key] = seen.get(key, 0) + 1
    total = sum(seen.values())
    repeats = sum(n - 1 for n in seen.values())
    return {
        "min_chars": min_chars,
        "prompts": total,
        "repeat_rate": round(repeats / total, 4) if total else 0.0,
    }


def asks_summary(con: sqlite3.Connection) -> dict[str, object]:
    asked, answered = con.execute(
        "SELECT count(*), count(answer) FROM asks WHERE questions != 'null'"
    ).fetchone()
    questions = 0
    headers: dict[str, int] = {}
    for (raw,) in con.execute("SELECT questions FROM asks WHERE questions != 'null'"):
        items = json.loads(raw)
        for q in items if isinstance(items, list) else []:
            questions += 1
            header = str(q.get("header", "")) if isinstance(q, dict) else ""
            headers[header] = headers.get(header, 0) + 1
    top = sorted(headers.items(), key=lambda kv: -kv[1])[:15]
    return {"calls": asked, "answered": answered, "questions": questions, "top_headers": top}


def profile(con: sqlite3.Connection) -> dict[str, object]:
    by_model: dict[str, dict[str, float]] = {}
    by_effort: dict[str, float] = {}
    categories: dict[str, float] = {}
    per_prompt: dict[str, float] = {}
    unpriced = 0
    prompt_of = dict(con.execute("SELECT id, prompt_id FROM messages"))
    for mid, model, effort, sidechain, usage in message_rows(con):
        price = price_for(model, usage)
        if price is None:
            unpriced += 1
            continue
        cost = dollars(price, usage)
        for k, v in by_category(price, usage).items():
            categories[k] = categories.get(k, 0.0) + v
        row = by_model.setdefault(
            model,
            {
                "messages": 0,
                "dollars": 0.0,
                "output_tokens": 0,
                "cache_read_tokens": 0,
                "sidechain_dollars": 0.0,
            },
        )
        row["messages"] += 1
        row["dollars"] += cost
        row["output_tokens"] += usage.output
        row["cache_read_tokens"] += usage.cache_read
        row["sidechain_dollars"] += cost if sidechain else 0.0
        by_effort[effort or "unrecorded"] = by_effort.get(effort or "unrecorded", 0.0) + cost
        pid = prompt_of.get(mid)
        if pid:
            per_prompt[pid] = per_prompt.get(pid, 0.0) + cost
    costs = sorted(per_prompt.values())
    total = sum(r["dollars"] for r in by_model.values())
    return {
        "prices_checked": PRICES_CHECKED,
        "total_dollars_api_list_price": round(total, 2),
        "unpriced_messages": unpriced,
        "by_model": {
            k: {kk: round(vv, 4) for kk, vv in v.items()}
            for k, v in sorted(by_model.items(), key=lambda kv: -kv[1]["dollars"])
        },
        "by_effort": {k: round(v, 2) for k, v in sorted(by_effort.items(), key=lambda kv: -kv[1])},
        "by_category": {k: round(v, 2) for k, v in categories.items()},
        "prompts_with_cost": len(costs),
        "main_session_dollars_attributed_to_prompts": round(sum(costs), 2),
        "cost_per_prompt": _quantiles(costs),
        "top_decile_share_of_attributed": (
            round(sum(costs[int(len(costs) * 0.9) :]) / sum(costs), 3) if costs else 0.0
        ),
        "prompt_chars": _quantiles([float(c) for (c,) in con.execute("SELECT chars FROM prompts")]),
        "switch_cost": switch_cost(con),
        "duplicate_prompts": duplicate_prompts(con),
        "asks": asks_summary(con),
    }


def _quantiles(values: list[float]) -> dict[str, float]:
    if len(values) < 2:
        return {"n": len(values)}
    qs = statistics.quantiles(values, n=20)
    return {
        "n": len(values),
        "p50": round(qs[9], 4),
        "p90": round(qs[17], 4),
        "p95": round(qs[18], 4),
        "mean": round(statistics.fmean(values), 4),
    }


@dataclass(frozen=True)
class Arm:
    """One model setting in the benchmark, with the token shape of one task on it."""

    name: str
    model: str
    cached_prefix: int  # tokens of stable context (spec, rulings) served from cache
    fresh_input: int  # tokens of per-task input
    output: int  # tokens out, thinking included


def arm_dollars(arm: Arm, tasks: int) -> float:
    if arm.model == "jev-1.14.0":  # no cache: the whole state is paid every call
        return tasks * (arm.cached_prefix + arm.fresh_input) * JEV_PER_MTOK_IN / MTOK
    usage = Usage(arm.fresh_input, arm.cached_prefix, 0, 0, arm.output)  # first call writes
    warm = Usage(arm.fresh_input, 0, 0, arm.cached_prefix, arm.output)
    price = price_for(arm.model, warm)
    if price is None:
        raise SystemExit(f"no price for {arm.model}")
    return dollars(price, usage) + (tasks - 1) * dollars(price, warm)


def default_arms(prefix: int, fresh: int) -> list[Arm]:
    return [
        Arm("jev", "jev-1.14.0", prefix, fresh, 0),
        Arm("haiku", "claude-haiku-5-5", prefix, fresh, 300),
        Arm("sonnet", "claude-sonnet-5-5", prefix, fresh, 800),
        Arm("opus-low-effort", "claude-opus-5-5", prefix, fresh, 400),
        Arm("opus-reference", "claude-opus-5-5", prefix, fresh, 1500),
    ]


def estimate(tasks: int, prefix: int, fresh: int) -> dict[str, object]:
    arms = default_arms(prefix, fresh)
    per_arm = {a.name: round(arm_dollars(a, tasks), 4) for a in arms}
    return {
        "prices_checked": PRICES_CHECKED,
        "tasks_per_arm": tasks,
        "cached_prefix": prefix,
        "fresh_input": fresh,
        "dollars_by_arm": per_arm,
        "dollars_total": round(sum(per_arm.values()), 4),
        "note": "JEV state may be billed once per request or once per question; this "
        "assumes once per request (unverified). JEV needs prefix + fresh <= 32k per question. "
        "The cascade arm is simulated from the stored per-arm rows and costs nothing extra.",
        "jev_fits_32k": prefix + fresh <= 32_000,
    }


def record(
    con: sqlite3.Connection, kind: str, params: dict[str, object], result: dict[str, object]
) -> None:
    con.execute(
        "INSERT INTO runs (kind, created, params, result) VALUES (?,?,?,?)",
        (
            kind,
            datetime.now(UTC).isoformat(timespec="seconds"),
            json.dumps(params),
            json.dumps(result),
        ),
    )
    con.commit()


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--db", type=Path, default=DEFAULT_DB)
    sub = ap.add_subparsers(dest="cmd", required=True)
    h = sub.add_parser("harvest")
    h.add_argument("--projects", type=Path, default=DEFAULT_PROJECTS)
    h.add_argument(
        "--prefix",
        default="D--PythonStuff-RetroStation",
        help="only project folders whose name starts with this",
    )
    sub.add_parser("profile")
    e = sub.add_parser("estimate")
    e.add_argument("--tasks", type=int, default=200)
    e.add_argument("--prefix-tokens", type=int, default=25_000)
    e.add_argument("--fresh-tokens", type=int, default=3_000)
    b = sub.add_parser("build", help="T1 tasks from the fix commits of ACTIVE-fixed findings")
    b.add_argument("--audit-dir", type=Path, default=Path("audit"))
    b.add_argument("--pilot", type=Path, help="build the pilot set from this drift-audit report")
    r = sub.add_parser("run", help="ask one arm the T1 tasks; stored answers are not re-asked")
    r.add_argument(
        "--arm", choices=["jev", "haiku", "haiku_medium", "sonnet", "opus"], required=True
    )
    r.add_argument("--wordings", default="w1,w2,w3")
    r.add_argument("--max-dollars", type=float, required=True)
    r.add_argument("--dry-run", action="store_true", help="count calls and cost, call nothing")
    r.add_argument("--sample", type=float, default=0.1, help="opus: share of agreed tasks too")
    r.add_argument("--set", dest="task_set", default="t1", choices=["t1", "pilot"])
    rp = sub.add_parser("report", help="T1 accuracy, kappa, recall CI, calibration per arm")
    rp.add_argument("--set", dest="task_set", default="t1", choices=["t1", "pilot"])
    a = ap.parse_args(argv)
    a.db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(a.db, check_same_thread=False)  # run's workers write under a lock
    con.executescript(SCHEMA)
    result: dict[str, object]
    params: dict[str, object]
    if a.cmd in ("build", "run", "report"):
        import bench_t1

        if a.cmd == "build" and a.pilot:
            result, params = bench_t1.build_pilot(con, a.pilot), {"pilot": str(a.pilot)}
        elif a.cmd == "build":
            result, params = bench_t1.build(con, a.audit_dir), {}
        elif a.cmd == "run":
            wordings = [w for w in a.wordings.split(",") if w]
            if a.arm == "opus":
                wordings = wordings[:1]  # the reference answers once per task
            result = bench_t1.run(
                con, a.arm, wordings, a.max_dollars, a.dry_run, a.sample, task_set=a.task_set
            )
            params = {
                "arm": a.arm,
                "wordings": wordings,
                "max_dollars": a.max_dollars,
                "dry_run": a.dry_run,
                "task_set": a.task_set,
            }
        else:
            result, params = bench_t1.report(con, a.task_set), {"task_set": a.task_set}
    elif a.cmd == "harvest":
        result = dict(harvest(con, a.projects, a.prefix))
        params = {"projects": str(a.projects), "prefix": a.prefix}
    elif a.cmd == "profile":
        result, params = profile(con), {}
    else:
        result = estimate(a.tasks, a.prefix_tokens, a.fresh_tokens)
        params = {"tasks": a.tasks}
    record(con, a.cmd, params, result)
    json.dump(result, sys.stdout, indent=2)
    print()


if __name__ == "__main__":
    main()
