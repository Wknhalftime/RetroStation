"""The Link check sample and Claude's labels (artist model phase 4.2 PR 2, SPEC S7; D3, D6, D8;
design C12, C23, M17; reading R-c; AUD-R095).

``scripts/link_check_sample.py`` has two commands, each on a copy only (S10's guards: a DSN
without "bench" is refused before anything runs):

- ``draw --dsn <copy> --dry-run <file> [--seed N]`` reads a linker dry run of the artist stage
  (``dry_run_matching.py --stage artist --linker``, R-c) and writes the sample into
  ``link_check_sample``. ``draw`` itself is pure: names are drawn at random, by a seeded order,
  until the drawn names hold at least 200 automatic links (D8: AUD-R043's own unit); every
  automatic link of a drawn name joins, and a drawn name that links nothing adds none. Then
  every automatic link to an artist 2a's sweep made joins too, beside the 200 (D3): a name not
  drawn that links one joins with all its automatic links, as ``sweep_made``; a drawn name's
  links stay ``random``. Only automatic links are sampled. A copy that already holds a sample
  is refused: a sample is drawn once.
- ``labels --dsn <copy> --labels <file>`` writes Claude's labels into ``link_check_labels``
  (labelled by ``claude``): right or wrong, sure or unsure, and what each rests on (D6). Each
  rests on a source the linker doesn't read: the target's recordings, its artist entry, or a
  local file's tags (``recordings``, ``artist_entry``, ``file_tags``). A label with none, or
  resting only on the linker's own name + title hits, is refused, and the import writes
  nothing. A link whose target is a sweep-made artist (by D3's recompute, whatever the row's
  source) is stored unsure, whatever the file says (S7). Once every row is labelled, Link
  check's first round opens. Until then a second import replaces Claude's labels; after it, an
  import is refused, so no re-import can take a row off the page it should be on.

D3's recompute (``sweep_made``): an artist is sweep-made when the only present files carrying
its MBID each hold several real MBIDs. A file holding it alone, a missing file, or a
placeholder MBID doesn't make one.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb

from backend.db.repositories.link_check import PgLinkCheckRepository
from backend.domain.enums import LinkCheckSource
from backend.services.link_check_service import page
from tests.scripts.gate_world import decoy_dsn, load_tool

type Conn = psycopg.Connection[DictRow]

VARIOUS_ARTISTS = "89ad4ac3-39f7-470e-963a-56509c546377"


@pytest.fixture(scope="module")
def tool() -> Any:
    return load_tool("link_check_sample")


def _entry(name: str, *links: str, kinds: tuple[str, ...] = ()) -> dict[str, Any]:
    """A linker dry run's entry: an automatic link per key in *links*, then one decision of
    each kind in *kinds* (a suggestion, a review) for keys no link holds."""
    decisions = [
        {"kind": "link", "key": key, "name": key.upper(), "evidence": {"version": 1, "of": key}}
        for key in links
    ] + [
        {"kind": kind, "key": f"mbid:{kind}-{n}", "name": "X", "evidence": {"version": 1}}
        for n, kind in enumerate(kinds)
    ]
    return {
        "name": name,
        "status": "auto_matched" if links else "needs_review",
        "reason": None,
        "tier": "evidence",
        "target": None,
        "score": None,
        "decisions": decisions,
    }


def _entries(n: int, links_each: int = 1) -> dict[str, dict[str, Any]]:
    return {
        str(uuid4()): _entry(f"NAME {i}", *(f"mbid:{i}-{k}" for k in range(links_each)))
        for i in range(n)
    }


def _sources(links: list[Any]) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for link in links:
        found.setdefault(link.source.value, set()).add(link.target_key)
    return found


# --- draw: the pure part --------------------------------------------------------------------------


def test_names_are_drawn_until_their_links_reach_200(tool: Any) -> None:
    """D8: 150 names of two links each; the draw stops at the 100th name, at 200 links."""
    entries = _entries(150, links_each=2)

    links = tool.draw(entries, frozenset(), size=200, seed=7)

    assert len(links) == 200
    assert {link.source for link in links} == {LinkCheckSource.RANDOM}
    drawn = {link.broadcast_artist_id for link in links}
    assert len(drawn) == 100
    for name_id in drawn:  # every link of a drawn name joins
        assert {k.target_key for k in links if k.broadcast_artist_id == name_id} == {
            d["key"] for d in entries[str(name_id)]["decisions"]
        }


def test_the_last_name_drawn_may_take_the_sample_past_200(tool: Any) -> None:
    entries = _entries(100, links_each=3)

    links = tool.draw(entries, frozenset(), size=200, seed=7)

    assert len(links) == 201  # 67 names: a whole name's links join


def test_a_name_that_links_nothing_adds_nothing(tool: Any) -> None:
    """Only automatic links are sampled: a suggestion or a review is no link."""
    entries = _entries(250)
    for n in range(50):
        entries[str(uuid4())] = _entry(f"OTHER {n}", kinds=("suggest", "review"))

    links = tool.draw(entries, frozenset(), size=200, seed=3)

    assert len(links) == 200
    assert not {k.target_key for k in links} & {"mbid:suggest-0", "mbid:review-1"}


@pytest.mark.parametrize("seed", [1, 2, 3, 4])
def test_links_to_sweep_made_artists_join_beside_the_sample(tool: Any, seed: int) -> None:
    """D3: every automatic link to a sweep-made artist is in the sample. With a sample of one
    link, the first name drawn is the only random one, whichever it is; each other name linking
    a sweep-made artist joins with all its automatic links, as sweep_made."""
    swept = "mbid:swept"
    plain = str(uuid4())
    entries = {plain: _entry("PLAIN", "mbid:plain")}
    swept_names = {}
    for n in range(3):
        name_id = str(uuid4())
        entries[name_id] = _entry(f"SWEPT {n}", swept, f"mbid:also-{n}")
        swept_names[name_id] = {swept, f"mbid:also-{n}"}

    links = tool.draw(entries, frozenset({swept}), size=1, seed=seed)

    by_name: dict[str, set[tuple[str, LinkCheckSource]]] = {}
    for link in links:
        by_name.setdefault(str(link.broadcast_artist_id), set()).add((link.target_key, link.source))
    [drawn] = [n for n, held in by_name.items() if {s for _, s in held} == {LinkCheckSource.RANDOM}]
    assert set(by_name) == {drawn} | set(swept_names)
    for name_id, keys in swept_names.items():
        expected = LinkCheckSource.RANDOM if name_id == drawn else LinkCheckSource.SWEEP_MADE
        assert by_name[name_id] == {(key, expected) for key in keys}


def test_a_sample_link_carries_its_name_target_and_evidence(tool: Any) -> None:
    name_id = str(uuid4())
    entries = {name_id: _entry("PRINCE", "mbid:0a000000-0000-4000-8000-0000000000b1")}

    [link] = tool.draw(entries, frozenset(), size=200, seed=1)

    assert (link.broadcast_artist_id, link.log_name) == (UUID(name_id), "PRINCE")
    assert (link.target_key, link.target_mbid, link.target_name) == (
        "mbid:0a000000-0000-4000-8000-0000000000b1",
        "0a000000-0000-4000-8000-0000000000b1",
        "MBID:0A000000-0000-4000-8000-0000000000B1",
    )
    assert link.evidence == {"version": 1, "of": "mbid:0a000000-0000-4000-8000-0000000000b1"}


def test_an_artist_key_has_no_mbid(tool: Any) -> None:
    [link] = tool.draw({str(uuid4()): _entry("LOCAL", "artist:artist-1")}, frozenset(), 200, 1)

    assert (link.target_key, link.target_mbid) == ("artist:artist-1", None)


def test_the_draw_is_seeded(tool: Any) -> None:
    entries = _entries(500)

    first = tool.draw(entries, frozenset(), size=200, seed=5)
    again = tool.draw(entries, frozenset(), size=200, seed=5)
    other = tool.draw(entries, frozenset(), size=200, seed=6)

    assert [k.target_key for k in first] == [k.target_key for k in again]
    assert {k.target_key for k in first} != {k.target_key for k in other}


# --- the copy: draw, labels, D3 -------------------------------------------------------------------


def _name(conn: Conn, spelling: str = "NAME") -> UUID:
    row = conn.execute(
        """INSERT INTO broadcast_artists (original_name, normalized_name, match_status)
           VALUES (%s, %s, 'needs_review') RETURNING id""",
        (spelling, f"{spelling.lower()} {uuid4().hex}"),
    ).fetchone()
    assert row is not None
    return UUID(str(row["id"]))


def _dry_run(path: Path, entries: dict[str, Any]) -> Path:
    doc = {"header": {"tool": "dry_run_matching"}, "sections": {"artist-stage": entries}}
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def _sample_rows(conn: Conn) -> list[dict[str, Any]]:
    return list(
        conn.execute(
            """SELECT id, broadcast_artist_id, log_name, target_key, source, shown_round
               FROM link_check_sample ORDER BY target_key"""
        ).fetchall()
    )


@pytest.mark.integration
def test_draw_writes_the_sample_on_the_copy(
    tool: Any, bench: str, conn: Conn, tmp_path: Path, tool_env: None
) -> None:
    names = [_name(conn, f"NAME {i}") for i in range(3)]
    conn.commit()
    entries = {str(n): _entry(f"NAME {i}", f"mbid:{i}") for i, n in enumerate(names)}
    doc = _dry_run(tmp_path / "a.json", entries)

    assert tool.main(["draw", "--dsn", bench, "--dry-run", str(doc)]) == 0

    rows = _sample_rows(conn)
    assert [(r["broadcast_artist_id"], r["target_key"], r["source"]) for r in rows] == [
        (n, f"mbid:{i}", "random") for i, n in enumerate(names)
    ]
    assert {r["shown_round"] for r in rows} == {None}


@pytest.mark.integration
def test_a_sample_is_drawn_once(
    tool: Any, bench: str, conn: Conn, tmp_path: Path, tool_env: None
) -> None:
    name_id = _name(conn)
    conn.commit()
    doc = _dry_run(tmp_path / "a.json", {str(name_id): _entry("NAME", "mbid:x")})
    tool.main(["draw", "--dsn", bench, "--dry-run", str(doc)])

    with pytest.raises(SystemExit, match="sample"):
        tool.main(["draw", "--dsn", bench, "--dry-run", str(doc)])

    assert len(_sample_rows(conn)) == 1


@pytest.mark.integration
def test_the_commands_refuse_a_database_that_isn_t_a_copy(
    tool: Any, bench: str, tmp_path: Path, tool_env: None
) -> None:
    decoy = decoy_dsn(bench)
    doc = _dry_run(tmp_path / "a.json", {})
    labels = tmp_path / "labels.json"
    labels.write_text("[]", encoding="utf-8")

    for argv in (
        ["draw", "--dsn", decoy, "--dry-run", str(doc)],
        ["labels", "--dsn", decoy, "--labels", str(labels)],
    ):
        with pytest.raises(SystemExit, match="bench"):
            tool.main(argv)


def _seed_row(conn: Conn, source: str, target_key: str) -> UUID:
    row = conn.execute(
        """INSERT INTO link_check_sample
               (broadcast_artist_id, log_name, decision, target_key, target_mbid,
                target_name, evidence, source)
           VALUES (%s, 'NAME', 'link', %s, NULL, 'T', %s, %s) RETURNING id""",
        (_name(conn), target_key, Jsonb({"version": 1}), source),
    ).fetchone()
    assert row is not None
    return UUID(str(row["id"]))


def _seed_sample(conn: Conn, *sources: str) -> list[UUID]:
    ids = [_seed_row(conn, source, f"mbid:{n}") for n, source in enumerate(sources)]
    conn.commit()
    return ids


def _labels_file(path: Path, labels: list[dict[str, Any]]) -> Path:
    path.write_text(json.dumps(labels), encoding="utf-8")
    return path


def _label(sample_id: UUID, **fields: Any) -> dict[str, Any]:
    label = {"sample": str(sample_id), "label": "right", "sure": True, "basis": ["artist_entry"]}
    return label | fields


def _claude(conn: Conn) -> dict[UUID, tuple[str, bool, list[str]]]:
    rows = conn.execute(
        "SELECT sample_id, label, sure, basis FROM link_check_labels WHERE labelled_by = 'claude'"
    ).fetchall()
    return {UUID(str(r["sample_id"])): (r["label"], r["sure"], list(r["basis"])) for r in rows}


@pytest.mark.integration
def test_labels_are_written_as_claude_s(
    tool: Any, bench: str, conn: Conn, tmp_path: Path, tool_env: None
) -> None:
    right, wrong = _seed_sample(conn, "random", "random")
    labels = _labels_file(
        tmp_path / "labels.json",
        [
            _label(right, basis=["recordings", "file_tags"]),
            _label(wrong, label="wrong", sure=False),
        ],
    )

    assert tool.main(["labels", "--dsn", bench, "--labels", str(labels)]) == 0

    assert _claude(conn) == {
        right: ("right", True, ["recordings", "file_tags"]),
        wrong: ("wrong", False, ["artist_entry"]),
    }


@pytest.mark.integration
def test_a_link_to_a_sweep_made_artist_is_stored_unsure(
    tool: Any, bench: str, conn: Conn, tmp_path: Path, tool_env: None
) -> None:
    """S7, D3: Link check always shows it, so its label is unsure whatever the file says."""
    [swept] = _seed_sample(conn, "sweep_made")
    labels = _labels_file(tmp_path / "labels.json", [_label(swept, sure=True)])

    tool.main(["labels", "--dsn", bench, "--labels", str(labels)])

    assert _claude(conn)[swept][1] is False


@pytest.mark.integration
def test_a_drawn_link_to_a_sweep_made_artist_is_stored_unsure_and_stays_random(
    tool: Any, bench: str, conn: Conn, tmp_path: Path, tool_env: None
) -> None:
    """S7, D3: what makes a label unsure is the target, by D3's recompute (``sweep_made``),
    not the row's source. A drawn name's link to a sweep-made artist is stored unsure, so Link
    check always shows it, and it stays random: it still counts toward the 200 (D8)."""
    swept, partner = str(uuid4()), str(uuid4())
    for mbid in (swept, partner):
        _artist(conn, mbid)
    _file(conn, [swept, partner])
    drawn = _seed_row(conn, "random", f"mbid:{swept}")
    conn.commit()
    labels = _labels_file(tmp_path / "labels.json", [_label(drawn, sure=True)])

    tool.main(["labels", "--dsn", bench, "--labels", str(labels)])

    assert _claude(conn)[drawn][1] is False
    assert [r["source"] for r in _sample_rows(conn)] == ["random"]


@pytest.mark.parametrize(
    "basis",
    [[], ["name_title_hits"], ["hunch"], ["name_title_hits", "musicbrainz_search"]],
)
@pytest.mark.integration
def test_a_label_resting_on_nothing_the_linker_doesn_t_read_is_refused(
    tool: Any, bench: str, conn: Conn, tmp_path: Path, tool_env: None, basis: list[str]
) -> None:
    """D6: the name + title hits never settle a label alone; the import writes nothing and
    names the row."""
    good, bad = _seed_sample(conn, "random", "random")
    labels = _labels_file(tmp_path / "labels.json", [_label(good), _label(bad, basis=basis)])

    with pytest.raises(SystemExit, match=str(bad)):
        tool.main(["labels", "--dsn", bench, "--labels", str(labels)])

    assert _claude(conn) == {}


@pytest.mark.integration
def test_a_second_import_replaces_claude_s_labels_while_labelling(
    tool: Any, bench: str, conn: Conn, tmp_path: Path, tool_env: None
) -> None:
    """While a row is still unlabelled, round 1 isn't open, so a label can be redone."""
    sample_id, _unlabelled = _seed_sample(conn, "random", "random")
    first = _labels_file(tmp_path / "1.json", [_label(sample_id)])
    second = _labels_file(tmp_path / "2.json", [_label(sample_id, label="wrong", sure=False)])

    tool.main(["labels", "--dsn", bench, "--labels", str(first)])
    tool.main(["labels", "--dsn", bench, "--labels", str(second)])

    assert _claude(conn) == {sample_id: ("wrong", False, ["artist_entry"])}


@pytest.mark.integration
def test_an_import_after_round_1_opened_is_refused(
    tool: Any, bench: str, conn: Conn, tmp_path: Path, tool_env: None
) -> None:
    """Once round 1 is on the page, a re-import could change which rows it should show (an
    unsure label made sure would be off Lance's page), so it's refused and writes nothing."""
    [sample_id] = _seed_sample(conn, "random")
    first = _labels_file(tmp_path / "1.json", [_label(sample_id, sure=False)])
    second = _labels_file(tmp_path / "2.json", [_label(sample_id, sure=True)])
    tool.main(["labels", "--dsn", bench, "--labels", str(first)])

    with pytest.raises(SystemExit, match="open"):
        tool.main(["labels", "--dsn", bench, "--labels", str(second)])

    assert _claude(conn) == {sample_id: ("right", False, ["artist_entry"])}


@pytest.mark.integration
def test_the_first_round_opens_once_every_row_is_labelled(
    tool: Any, bench: str, conn: Conn, tmp_path: Path, tool_env: None
) -> None:
    """S7: half the labels leave Link check labelling; the rest open its first round: every
    unsure label and 10 random sure ones."""
    rows = _seed_sample(conn, *["random"] * 14)
    unsure = rows[:2]
    half = _labels_file(tmp_path / "1.json", [_label(r, sure=False) for r in unsure])
    rest = _labels_file(tmp_path / "2.json", [_label(r) for r in rows[2:]])

    tool.main(["labels", "--dsn", bench, "--labels", str(half)])
    conn.rollback()
    assert page(PgLinkCheckRepository(conn)).state.value == "labelling"

    tool.main(["labels", "--dsn", bench, "--labels", str(rest)])
    conn.rollback()
    opened = page(PgLinkCheckRepository(conn))

    assert (opened.state.value, opened.round) == ("open", 1)
    assert {row.id for row in opened.rows} >= set(unsure)
    assert len(opened.rows) == 12


def _file(conn: Conn, mbids: list[str], *, present: bool = True) -> None:
    conn.execute(
        """INSERT INTO library_files (file_path, file_status, missing_since, artist_mbids, format)
           VALUES (%s, %s, %s, %s, 'flac')""",
        (
            f"D:/music/{uuid4()}.flac",
            "present" if present else "missing",
            None if present else "2026-11-01T00:00:00Z",
            mbids,
        ),
    )


def _artist(conn: Conn, mbid: str) -> None:
    conn.execute(
        "INSERT INTO artists (id, name, sort_name, mbid) VALUES (%s, %s, %s, %s)",
        (f"artist-{uuid4()}", mbid[:8], mbid[:8], mbid),
    )


@pytest.mark.integration
def test_sweep_made_is_d3_s_recompute(bench: str, conn: Conn) -> None:
    """D3: only present files holding several real MBIDs carry the artist's MBID."""
    swept, shared, solo, gone, partner = (str(uuid4()) for _ in range(5))
    for mbid in (swept, shared, solo, gone, partner):
        _artist(conn, mbid)
    _file(conn, [swept, partner])
    _file(conn, [shared, partner])
    _file(conn, [shared])  # a file holding it alone: not the sweep's
    _file(conn, [solo])
    _file(conn, [gone, partner], present=False)  # a missing file carries nothing
    _file(conn, [VARIOUS_ARTISTS, partner])
    _artist(conn, VARIOUS_ARTISTS)
    conn.commit()

    made = PgLinkCheckRepository(conn).sweep_made()

    assert f"mbid:{swept}" in made
    # The partner's file beside Various Artists holds one real MBID, so it isn't the sweep's.
    assert not {f"mbid:{m}" for m in (shared, solo, gone, partner, VARIOUS_ARTISTS)} & made
