# RetroStation architecture (one page)

**Status: 2026-10-18.** Checked against master 260a04e plus D111 (feat/silent-files); the
"Tune-in cues" section was added 2026-10-17 with feat/cue-edits-data and extended with
feat/cue-editor-api, the editor API; the "Station liners" section was added 2026-10-18 with
feat/station-liners, "Liners on air" with feat/liners-on-air, and liner cue editing with
feat/liner-cues (comment audit: `audit/comment-audit.md`). Rulings cited here are in
`audit/rulings.jsonl` (AUD-R015..R031 and R100..R104 ACTIVE). If the code and this
page disagree, fix one of them in the same PR.
Cite decisions by id and name, never by line number. Streaming decision ids (`D20`, `D109`,
...) come from `docs/superpowers/specs/2026-09-27-tune-in-streaming-design.md`, which is
gitignored, so the repo cannot resolve them; `D1`..`D8` in `audit/eda/` are the event-graph
spec's own, separate list.

## What it is

A single-user monolith. It imports radio station play logs (CSV), matches the plays to a local
music library enriched from MusicBrainz, and plays stations back as a radio stream through
Liquidsoap. Python 3.13 + FastAPI + PostgreSQL (pgvector), React + Vite frontend.

## Processes (`Procfile`)

| process | runs | job |
|---|---|---|
| `api` | `backend.run_server` | FastAPI with an async psycopg pool; `/ws` progress; launches Liquidsoap (`backend/playout`) |
| `worker` | Huey consumer `backend.tasks.huey_app.huey -w 1` | library scan, watcher, enrichment, ingest, matching |
| `cues` | Huey consumer `backend.tasks.cue_huey_app.cue_huey -w 1` | stream cue analysis, on its own queue so it never waits behind a scan |
| `web` | `npm run dev` in `frontend/` | UI |

All processes share one PostgreSQL database. The queues are SQLite files (`SqliteHuey`,
`results=False`). Tasks use sync psycopg; the API uses async psycopg.

## Layers (enforced by import-linter, `pyproject.toml [tool.importlinter]`)

```
main  ->  routers | tasks  ->  services  ->  db | playout  ->  repositories  ->  domain
```

- `domain/`: dataclasses split by subdomain (broadcast, catalog, library, matching, curation,
  system, streaming, tune_in, endings). Stdlib only. **Enforced.**
- `repositories/`: ABC ports. `db/repositories/`: their Pg adapters. Services never import
  `backend.db`, except `services/repository_factory.py`. **Enforced.**
- `playout/`: takes primitives and imports nothing else from backend. **Enforced.** One named
  exception: `playout/loudness.py` returns the domain's `LoudnessTail` (see Song endings).
- `domain.library` never references streaming (D20). **Enforced.**

**Known gaps** (true today, not rules to copy):
- Routers run SQL directly: 122 `.execute()` calls in 10 router files. `routers/matching.py` is
  1,081 lines and `routers/library/works.py` is 1,101.
- Wiring happens in three places (`main.py`, `dependencies.py`, `services/repository_factory.py`),
  not one.
- import-linter carries 7 baseline ignores.
- New code should not add to any of these.

## Derived counts kept by triggers

- `station_identity_plays` (migration 0040) is COUNT(*) of `play_events` per (playlist's
  station, identity). Triggers on `play_events` (insert / delete / update / truncate) and on
  `playlists` (delete, station change) keep it equal, so no service writes it and no task
  reconciles it. The station missing-matches report reads it instead of scanning every play.
- It is not a work list: no task reads it, so it is not in the status-column table below.
- The check is `tests/integration/test_station_identity_plays_pg.py`, which compares it with
  the count after every kind of write. This is the only trigger-maintained table; a second one
  copies this one's shape (statement-level triggers with transition tables).

## Tune-in cues: manual edits beat autocue

- `stream_cue_edits` (migration 0041) holds a song's manual cue markers, keyed by `audio_hash`
  like `stream_cues`. No task purges or prunes it: the analyser purge and the orphan prune
  delete only from `stream_cues`, so an edit is never lost to a re-analysis.
- Both radio cue reads prefer an edit over the autocue row: the day read and the per-song D85
  re-read in `db/repositories/playable_schedule.py`. The reader joins both rows by key and the
  domain's `edited_cues` decides.
- The checks are `tests/integration/test_stream_cue_edits_pg.py::test_purge_and_prune_leave_edits`
  and the reader tests in `tests/integration/test_playable_schedule_edits.py`.
- The editor API (`routers/library/cues.py` -> `services/streaming/cue_editor.py`) is the only
  writer of `stream_cue_edits`. For a song, Save refuses what the radio would skip by asking
  the domain's own `PlayableFile.is_playable` (D9): there is no second copy of the song rule,
  so radio = preview. Change D9 or the reader and the editor follows. Liners are edited
  elsewhere (Station liners below).
- `/waveform` runs ffmpeg inside the API process, in a request thread, with no cache
  (`playout/peaks.py`, 200 peaks/s), for a library file and for a liner alike. `/audio` serves
  a library file by its id, and a liner's `/audio` serves the liner by its id; never by a path.
  The response models both editors share are in `routers/cue_schemas.py`.
- Its checks are `tests/services/streaming/test_cue_editor.py`,
  `tests/routers/test_cue_editor_routes.py` and `tests/playout/test_peaks.py`.

## Song endings: the fade after EOM, by the shape of the ending

- `stream_endings` (migration 0049) holds one measured ending per audio, keyed by `audio_hash`
  like `stream_cues`: `cold`, `long_tail`, `other` or `unmeasured`, the autocue Stop it was
  measured against (`measured_cue_out_ms`), and a long tail's measured EOM (recorded for stage 2,
  never played). Its own `ENDING_ANALYSER_VERSION`, so an ending change never re-runs autocue.
- The run is `services/streaming/ending_analysis.py`, a periodic task on the cue worker
  (`stream_ending_analysis_task`, every 5 minutes): purge other versions, prune endings whose
  audio lost its cues, then measure (`playout/loudness.py`, FFmpeg) and classify
  (`domain/endings.py`) batch by batch. An unreadable file is stored `unmeasured`; a missing
  FFmpeg, or a batch of 4+ files all unreadable, ends the run.
- Precedence, on both radio cue reads (`db/repositories/playable_schedule.py`) and in the cue
  editor's opening view: a manual edit, then the ending rule over autocue's row, then autocue's
  row. The rule applies only while autocue's row keeps the Stop it was measured against.
- The rule (Lance, 2026-11-07, "Fades only, EOM as-is"): EOM stays autocue's for every song. A
  cold ending plays to autocue's Stop with no fade; otherwise Stop = EOM + the fade after EOM
  (2 s after a long tail, 1 s after anything else), cut short only by autocue's Stop. When a
  liner is due right after a long tail, the stream service shortens its fade to 1 s
  (`StreamService._before_liner_if_due`); the day read carries the ending on
  `PlayableFile.ending` for this, and only when the rule was applied.
- Rollback: `DELETE FROM stream_endings` puts every song back on autocue's points.
- Its checks are the domain, loudness, run, liner-fade, cue-editor and Pg integration tests
  named `*ending*`, `*long_tail*` and `test_loudness.py`, and the acceptance test over Lance's 51
  labelled picks (`tests/fixtures/endings/lance_picks.json`).

## Station liners: a per-station clip library, analysed like songs

- `station_liners` (migration 0043) holds one row per liner: name, `file_name`, `format`,
  `audio_hash`, `duration_ms`. `stations.songs_between_liners` is the cadence (NULL = off, LR1).
  The same audio is one liner per station (unique `(station_id, audio_hash)`); deleting a
  station cascades its rows. Liners on air are the next section.
- Files live at `stream_work_dir/liners/<station_id>/<liner_id>.<format>`
  (`services/streaming/liners.py`); the service commits its own writes, then removes files.
  After each add and delete it sweeps the station's folder: orphans older than an hour (one
  stored-name read) and stale `.partial` files go; failures are logged, never raised.
  An upload holds one sync DB connection for its whole duration, as the sign-off upload does.
- A manual cue edit is three columns on the liner row (start, end of message, stop; the
  fade-out sits at the stop). It never goes to `stream_cue_edits`, which is per song hash
  (see Tune-in cues above), and an edit always beats autocue.
- Liner cue edits live on that liner row and are edited only through
  `/stations/{id}/liners/{id}/cues` (`routers/station_liners.py` ->
  `services/streaming/liner_cues.py`; GET, PUT, DELETE, plus `/waveform`), never in
  `stream_cue_edits`: `LinerCuePorts` has no port to it, and every route reaches the liner
  through its own station (`owned_liner`), so another station's liner is a 404. Save refuses
  what `liner_points` would not play (a silent liner) and a Stop past the end; the radio reads
  the same row through `liner_points`. Its checks are
  `tests/services/streaming/test_liner_cue_editor.py` and
  `tests/routers/test_liner_cue_routes.py`.
- Autocue touches liners in three places:
  - the run's priority set starts with the liners needing analysis, then today's songs
    (`cue_precompute`, `LinerCueWork`);
  - `store_if_current` accepts a liner id carrying the hash read before analysing, as it does
    a library file id;
  - the orphan prune treats a hash held by any liner as in use, so it never drops a liner's
    `stream_cues` row.
- The cue meter's processed count includes liners while its total counts library files only,
  so it can pass the total within a run (capped; resets next run).
- The checks are the liner PG integration tests (`tests/integration/*liner*`).

## DJ voice tracks (EXPERIMENTAL, off by default)

- Off unless `DJ_VOICE_TRACKS=true`; then `StreamPorts.voice_tracks` reads
  `stream_work_dir/dj/<station_id>/<event_id>.wav` + `.json` (`services/streaming/voice_tracks.py`).
- A song with a voice track that ends before its vocals is sent with a `dj_voice` annotation,
  plus `dj_voice_after` when the `.json` says the voice waits that many seconds into the song.
  A liner due right before it does not play; the count runs on, so it plays at the next gap.
  Never on a landing.
- With `DJ_PREP=true` as well (it spends on outside keys), each newly assigned song hands the
  songs from the second one after it to `StreamPorts.show_prep`, off the loop and without
  waiting. `SubprocessShowPrep` (`services/streaming/dj_prep.py`) runs
  `experiments/dj/prep_now.py`, one at a time; it is not a Huey job and uses no status
  columns. Its saved prep is `experiments/dj/out/prep.db`; its log `stream_work_dir/dj/prep.log`.
- The prep program also reads the database itself, read-only, outside the repository ports
  (`experiments/dj/log_facts.py`): the station's own plays of a song, and its own programme
  entries, before the moment on air. A failed read means no log notes, never no break.
- `session.liq` resolves the voice in the fetch worker, pushes it on its own `voice` queue 1.5 s
  before the outgoing song hands over (or at the song's start), and ducks the music under it.
  A voice that waits is held past the song's start and pushed from the bell handler once a
  one-shot timer rings; the music ducks only when it is pushed.
- The DJ desk (the station dashboard's DJ tab) is file-backed: no table, no migration. A
  personality is `experiments/dj/personas/<slug>.json` plus an optional `<slug>_life.md`; who is
  on air is the `persona` field of `experiments/dj/station_*.json`; the per-station on/off is
  `stream_work_dir/dj/dj_state.json`. `services/streaming/dj_personalities.py` (store and
  profiles), `dj_switch.py`, `dj_life.py` (validates a life with `experiments/dj/life.py`) and
  `dj_desk.py` (the use-cases the routes call); the dataclasses and errors are `domain/dj.py`.
- Routes (`routers/dj.py`, `/api/v1`, token required): `GET /stations/{id}/dj`,
  `PUT /stations/{id}/dj/switch`, `PUT /stations/{id}/dj/on-air`, `POST /dj/personalities`,
  `GET|PUT|DELETE /dj/personalities/{slug}`, `PUT /dj/personalities/{slug}/life`; the list is part
  of the tab's read. A delete moves the files to `personas/_trash` and refuses the personality
  that is on air.
- Off means no new prep (`SwitchedShowPrep`) and no voice track played (`SwitchedVoiceTracks`),
  both wired in `main.py`; songs and liners go on. An edit reaches songs not yet prepared, because
  each prep run loads the files fresh; saved breaks stay as they were.
- The front end's API address is `VITE_API_BASE` when set (default `http://127.0.0.1:8010`), so a
  second copy of the app (CORS allows 5174) can talk to a second API, such as the one
  `experiments/dj/run_branch.ps1` starts on 8020.

## Liners on air: a third kind of stream item, timeless

- `StreamService.item` hands out three kinds of item: a song (`Assigned`), the sign-off
  (`FinalClip`) and a liner (`LinerSlot`, plan note 8). The walk to the next song runs first,
  so the end of the schedule signs off and no liner plays right before it; then, if the seq
  before was a song and the cadence is due, the station's playable liners are read in a worker
  thread, on the cue re-read's short-lived connections and under its bounds (`BoundedReads`
  in `cue_reread.py`: 0.5 s, at most 2 at once, D86(c)), so a slow database never holds the
  slot near the engine's 10 s fetch timeout. A busy, late or failed read (`StreamReadError`,
  or a row the domain rejects) is a warning and the song plays; an empty library plays the
  song quietly. A liner that fails to load is skipped
  and still resets the count.
- The count and the rotation belong to the listener session, from tune-in: the cadence is read
  with the station at tune-in, the landing is song 1, and the shuffle (`LinerRotation`,
  `next_liner` in `domain/liners.py`) moves on only on the event loop, once the slot is stored.
  A reconnect starts both over.
- Liners are timeless to placement (`sessions.song_heard`): during a liner, the reconnect live
  position (D109) and the bookmark (`_left_at`) both land at the top of the song the stream
  walked to after the song before it (`LinerSlot.next_song`), so neither a D80 landing nor a
  D85 re-read can move that point. Only the freeze watchdog follows the liner's own
  span. A liner shows no title.
- The checks are `tests/services/streaming/test_liner_playout.py` (rig `liner_rig.py`),
  `test_liner_read_bounds.py` and `test_liner_walked_position.py` (rig `liner_reads_rig.py`).

## One file, one airing: the radio never repeats a file back to back

- A track that holds two songs (Boston's "Foreplay/Long Time") can be matched to two
  consecutive plays. The radio airs the file once and skips the second play; the log, the
  matches and the reports are untouched.
- A play that does not air (no file, silent, too short) does not separate the two; a different
  song does. A liner never separates them either: the walk picks the next song before the
  liner cadence is checked.
- The rule lives in `domain/tune_in.py` (`_same_file`) and nowhere else. `next_item`, the
  resume walk and the clock tune-in all go through it, so a reconnect lands where an unbroken
  listener would be. A clock inside a skipped play lands inside the file's first play, counted
  from when that play was logged. The M3U exports do not apply the rule.
- The check is `tests/domain/test_tune_in_repeat_file.py`.

## Background work: an orchestrated command pipeline (not pub/sub)

- **Messages are commands.** Each Huey message names one consumer and carries only a scope (an id,
  a scope word, or nothing). Event graph 2026-10-09: 17 commands, 0 events, 0 queries, no cycles.
  One exception (AUD-R030): a matching stage of a re-check's run also carries the run's id
  (`artist_matching_task(playlist_id, run_id)` → `identity_matching_task(playlist_id, run_id)`),
  so it can report to the run's progress row. The id is optional: an upload's matching has none.
- **The work list lives in status columns**, not in the message. These columns are the contract
  between tasks (AUD-R015):

| column / predicate | written by | read by |
|---|---|---|
| `broadcast_artists` / `track_identities.match_status` (+ `reason_code` DEFERRED_RETRY, MB_UNAVAILABLE) | ingest, matchers, review UI, re-check rewind, migration 0036 (once, AUD-R025) | artist / identity matching; the re-check rewinds every MB_UNAVAILABLE song (AUD-R028) |
| `track_identities.rejected_file_ids` | Reject / Unmatch (API), library_files.merge_into | song matching skips those files and their current works |
| `library_files.indexed_at` / `missing_since` after the newest COMPLETED `matching_recheck` run's `started_at` (`progress_tracking`) | scan / watcher upsert and relocate (`indexed_at` moves only for a new, back-from-missing or size/mtime-changed file, AUD-R023 D11), `mark_missing` | targeted re-check (`rematch_undecided_task`) |
| `library_files.audio_hash IS NULL` | scan / watcher upsert | hash backfill, cue analysis |
| `library_files.enrichment_status` | scan / watcher, enrichment, retry button | library enrichment (pass 4 takes the `pending` files with no MBID tags whose work's artist has one, `list_untagged_with_linked_artist`; a file it cannot decide stays `pending`) |
| `artists` / `works` / `recordings.needs_enhancement` | MusicBrainz upsert; for `works`, also enrichment's MBID claim on a local work (AUD-R103) | MB enrichment |
| `artists` with `origin = 'local'`, no `mbid`, and `mb_lookup_at` NULL or older than a present file's `indexed_at` | grouping (`upsert_local_artist`), the linker's stamp (`mb_lookup_at` / `mb_lookup_outcome`, migration 0037, AUD-R026) | local-artist linking (`link_local_artists_task`) |
| `artists.mb_lookup_outcome = 'linked'` with `mb_lookup_at` after the newest COMPLETED `matching_recheck` run's `started_at` | the linker | targeted re-check: the second source of its wave's names (AUD-R026) |
| no `stream_cues` row for the file's hash (`stream_cue_work.NEEDS_ANALYSIS`), or for a station liner's hash (LR4) | cue upserts | cue analysis (liners first) |
| `stream_cues.audio_silent` (D111) | cue analysis (a silent verdict); migration `0039_stream_cues_audio_silent` deleted the failed rows and the floor rows once | schedule resolution (the song gets no file, so tune-in and the walk skip it); both M3U exports; the Library Silent Files report |
| `library_folder_staged_hashes` | watcher poll | watcher scan |
| the matching run's `progress_tracking` row (`matching`, `stages_left` / `stages_failed`, AUD-R030) | the re-check opens it; each matching stage refreshes it and finishes its stage; the last stage closes it | the matching stages, `/ws` |
| `progress_tracking` | every task envelope | `/ws` poll (one shared `ProgressFeed`, 0.5 s, only while a client listens), hash-backfill liveness; the daily prune drops finished rows after 14 days, except each type's newest completed row (the re-check watermark) |

- **Flows:**
  - upload → `ingestion_task` → `artist_matching_task` → `identity_matching_task`, with
    `ingestion_task` → `embedding_task` as a side branch that hands off to nothing (AUD-R020)
  - `scan_library` → `library_scan_task` → hash backfill + `library_enrichment_task` →
    `mb_enrichment_task` → `link_local_artists_task` (AUD-R026), then
    `rematch_undecided_task("changed")` → `artist_matching_task` per playlist with pending
    work → `identity_matching_task` (AUD-R022 D1). The MB pass queues both; on `-w 1` the
    re-check runs after the linking, and its wave also holds the names just linked.
  - watcher poll (every 4 min) → `library_scan_files_task` → `library_enrichment_task` →
    `mb_enrichment_task` → `link_local_artists_task`, then `rematch_undecided_task("changed")`
    → (as above)
  - Re-run Matching (`POST /matching/run`, 202 `{"queued": true}`) →
    `rematch_undecided_task("all")` → `artist_matching_task` per playlist with pending work →
    `identity_matching_task`. Every re-check with playlists to queue is one matching run: its
    stages carry the run id and report to one `matching` progress row (AUD-R030)
  - streaming no-cue report → `stream_cue_request_task`
- **Hand-offs:** every task-to-task hand-off goes through `tasks/_enqueue_chain.enqueue_or_log`
  (AUD-R012 (1), AUD-R014). The watcher poll also passes `on_failure` to release its staged
  folders, so a failed hand-off is retried on the next poll.
- **Periodic tasks reconcile** what a lost command leaves behind: hash-backfill resume and
  cue-analysis resume (every 5 min each), cue prune, progress prune (daily). Matching has no periodic reconcile: work a
  lost fan-out leaves pending waits for the next re-check (an MB pass or the Re-run Matching
  button), and so does a song a MusicBrainz outage deferred (MB_UNAVAILABLE), which every
  re-check rewinds (AUD-R028).
- **Every re-check's rewind** takes undecided artists (`needs_review`, `auto_rejected`) and
  undecided songs (those two plus `manual_rejected`): a song the curator rejected waits for
  the next run, then is re-scored without its rejected files. A manually rejected artist is
  never rewound (AUD-R029).
- **One worker per queue is a constraint, not a setting** (AUD-R017). Duplicate
  delivery is harmless only because jobs run one at a time and re-check their status column;
  a duplicated re-check repeats its rewind and fan-out, and matches and rejected artists are
  never touched.
  The matching workers' status writes are guarded on the `pending` status they read
  (`update_match_status_if_pending`, AUD-R018/R021), so a decision the user makes in the API
  while a run is in progress wins.
  A song's write also requires the rejected files the run read to be unchanged, as a set:
  a song the curator rejected and then sent back to pending (an artist link) while the run
  held its old read stays pending for the matching job that sent it back, so a file
  rejected mid-run is never suggested from the old read
  (`tests/services/test_stale_rejection_read.py`; TLA+ model `docs/tla/MatchingStatus.tla`).
  It also requires the song's artist to still have the status the run read at stage start:
  a song whose artist the curator linked or rejected before the run wrote it stays pending
  for the job the link enqueued (`tests/integration/test_stale_artist_link_pg.py`). A relink
  to another target keeps the status and is not caught.
- **MusicBrainz is paced per machine, not per process** (AUD-R102). Every live call goes through
  `MusicBrainzApiClient._fetch`, which waits its turn on `services/mb_clock.py`'s file lock (1.1 s
  cadence, `%TEMP%/retrostation-musicbrainz.clock`). The clock spaces the stamps, not the
  arrivals: a request leaves after the lock is released, so two can reach MusicBrainz under 1 s
  apart; any 3 s holds (AUD-R104, `docs/tla/MBPacing.tla`). Artist lookups and library
  enrichment's recording search are batched 100 per request; the recordings phase's
  `lookup_recording` stays one call per recording because only it carries work relations.
- **Enrichment keeps a song's copies on one work** (AUD-R103). Every path that learns a
  recording's MusicBrainz work goes through one step in `library_enrichment_service`
  (`_performed_work`): the per-release and per-recording passes, the untagged pass and the
  recordings phase's lookup apply. When no work holds the MBID yet, the local work of the first
  linked file (by id) that is the same song (same artist, title equal by grouping's exact path,
  `grouping_service.exact_title_key`) takes it (`WorkRepository.claim_mbid`), so the copies
  enrichment cannot link stay with it. Where a work already holds the MBID, the file moves alone
  and the pair is left for review: works are never merged automatically. The recording is put
  on its work through the guarded `link_work`, so a held version slot leaves it off the work
  instead of raising. Grouping prefers the MusicBrainz work on an equal score.
- **A local work a move empties is deleted** (AUD-R103). `work_move_service._settle_work`
  first drops grouping's file-less recordings of it, then `delete_if_empty` decides as before:
  a match, a format override or another recording still keeps the work. MusicBrainz works keep
  their recordings.
- **Lifecycle reporting** stays in per-task envelopes (AUD-R011, AUD-R012): `task_run` for the
  enrichment pair, the local-artist linking and the matching re-check, `task_failure_telemetry`,
  the tasks' own try/except, and `reported_failures`. No Huey signals (AUD-R016). A matching
  run's row spans many tasks (AUD-R030): `tasks/_matching_run` opens it from the re-check
  (`run_fan_out`) and reports each stage to it (`matching_stage`); the matching services only
  tick a `MatchingProgress` observer. Its writes are telemetry and never stop matching.

## What is enforced in CI (`.github/workflows/ci.yml`)

- ruff check
- ruff format
- import-linter
- `mypy backend --strict`
- pytest with branch coverage ≥ 80%
- frontend typecheck, tests and build

Frozen acceptance tests are guarded by a local hook. The event graph (AUD-R019) is checked in
CI and in pre-commit: `uv run poe events-check` fails on any task hand-off hit or unresolved
dispatch that is not in `audit/event-graph.baseline.json`. A PR that adds one refreshes the
baseline with `uv run poe events-baseline` and says why.

## Rules for changing the system (agreed 2026-10-05)

1. **One way to do each thing.** Copy the existing pattern (envelope, hand-off helper,
   repository port). If you need a second pattern, change this page first.
2. **A rule exists only if a check enforces it.** An unenforced rule gets deleted, not kept as
   aspiration.
3. **Decisions live in `audit/rulings.jsonl`.** A ruling left PROPOSED for more than a week is
   treated as rejected. AUD-R032 to AUD-R099 are reserved for the artist model, which reaches
   master in one merge and adds rulings in each phase. AUD-R105 to AUD-R108 are the artist
   model's too (the MusicBrainz client obeying Retry-After, the cache fill's adaptive waits,
   lookups that read the local MusicBrainz copy first, and the cache fill's name searches that
   read the local search service first). AUD-R109 to AUD-R120 are the artist model's too (phase
   4.3's retirements of the old artist stage and the mapping-rule table, and the always-on
   linker). AUD-R121 and AUD-R122 are the artist model's too (phase 4.3's song matching
   through links, and the performance a match stores). AUD-R123 to AUD-R126 are the artist
   model's too (phase 4.4's re-checks and additions, and the main copy a song merge keeps).
   AUD-R127 to AUD-R138 are the artist model's too (phase 5's Resolution Center and shared artist
   names), so the next ruling on master is AUD-R139.
