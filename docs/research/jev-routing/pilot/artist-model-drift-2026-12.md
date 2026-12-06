# Artist model: drift audit, 2026-12-01

[← JEV routing study](../README.md)

A read-only check of the artist merge/split work ("the artist model") against what Lance agreed.
It is the drift checker's first real use, done by hand, for the JEV routing study (J22, T1).

- **Built:** `origin/feat/artist-model` at `cb5d022c` (4.2 PR 1, #275), compared with
  `origin/master` at `213b35b3`, which the branch fully contains. The 4.2 PR 2 branch was read
  for file names only.
- **Agreed:** design v3.1 and the phase SPECs (git-ignored, main checkout, read on 2026-12-01),
  the ledger `audit/rulings.jsonl` at `cb5d022c` (AUD-R032 to AUD-R095), and `ARCHITECTURE.md`.
- **Method:** six reviewers each took a slice of the phases. Every candidate finding then went to
  independent verifiers who tried to refute it: three for each flag, one for each info item, and
  three more to re-check all 70 "conforms" citations. A row stays below only if both sides were
  shown at `cb5d022c`.
- **Nothing was changed:** no code, tests, database, branch or other session.
- **Frozen tests:** reviewers were told not to read them, but one verifier quoted a locked frontend
  test (`ProgressBar.cacheFill.test.tsx`) while clearing the "green Done" item. That clearance
  below rests on the SPEC's D8 text, not on the test.

---

## 1. What it does today

**Where it lives.** About 40 PRs have merged into the long-lived branch `feat/artist-model`
since 2026-10-29: 213 commits not on `origin/master`, 284 changed non-test files and migrations 0044 to 0058. **None of
it is on master, and none of it runs on the dev stack.** The dev stack runs from the main
checkout, which is on master at `f244316e` (#258). When checked on 2026-12-01, nothing was
listening on the API port (8010). Every number the work reports, such as gate results, sweep counts
and fill runs, came from throwaway copies of the dev database. The design lands everything at once
in phase 7: one merge, a rehearsal, then the cutover.

**What is merged on the branch, phase by phase:**

| Phase | What it does, in plain words | What you would see after cutover |
|---|---|---|
| 0a–0c | The rulings ledger, tests that pin today's behaviour, and "the gate", which copies the dev DB and compares air play before and after a change. Also a staging stack on port 8020 and some clean-up. | Nothing; these are tools. |
| 1a–1c | A log name's artist links live in their own table, and one name may link to several artists. Reject and Unmatch never take hand-matched or same-name songs off air, and ask first. The 1,042 fuzzy auto-links were demoted to suggestions. | Up to 3 suggested artists per name; a "N songs go off air" confirmation; "Not an artist" with a 5-second Undo. |
| 2a | One library artist per MusicBrainz ID, so the two Alice Coopers stay two. After each scan, a sweep makes an artist for every MBID of a name that has several. | Merge / Unmerge on the artist page. |
| 2b | Version text in the logs, such as "(Live)", can be mapped to a file. | The Unmapped versions page, and "N new versions" on artists and works. |
| 3a | Performances inside a song: who performs which copy. A line can store a performance, and that plays first. | The Credit picks page. You tick, then Apply. |
| 3b | A merge list of songs filed twice. **Nothing merges until you press Apply** (or "Confirm merge" on an artist page). Pins hold air play steady, and "Keep apart" stops a pair from merging. | The Merge list page and a rebuilt work page (performances, copies, pins). |
| 4.1 | A background job fills the local MusicBrainz cache in 7 tiers. Each tier is capped per run, each call is one request, a refusal is followed by a 10 s pause, and a run lasts at most 2 hours. **It runs only when queued by name, and you OK each live run.** | "Filling the MusicBrainz cache: payoff, 37 of 100 (cap 2,600)" in the progress bar. |
| 4.2 PR 1 | The new artist linker's decision rules and a scoring harness. **It is connected to nothing and writes nothing.** The old artist stage still does all artist linking. | Nothing yet. |

**In progress.** 4.2 PR 2 wires the linker into the artist stage in dry run only (the default
stays `dry_run`). It also adds the Link check page, migration 0059 and the staging port. Its
tests are written and the lock request is with you; nothing is built yet.

**Next, in order:**
1. 4.2 PR 2's build.
2. The staging copy and its MusicBrainz fill runs: about 7,900 requests over 4 runs, each needing
   your OK, plus up to 265 lookups for labelling.
3. 4.3: song matching through links. This is the fix for ARCHITECTS UK's rejected songs.
4. 4.4: the re-check wave and the add-only pass.
5. 5: the Resolution Center.
6. 6: the library long tail, built only if the harness shows it pays.
7. 7: the merge and cutover.

**Your two original asks (2026-10-27).** Neither is something you can see yet.
- **"Auto-merge names sharing an MBID"** (ARCHITECTS + ARCHITECTS UK) became design M8: log names
  whose links share an artist are grouped. That is phase 5 S1, not built. The library half,
  manual Merge / Unmerge of artists, exists (2a).
- **The Split button** was replaced in the design itself: M12 says "no Split button". In its place,
  one name can link to several artists (built in 1a, in the data and the API), and phase 5 adds
  the "+ Add another artist…" control. Until then, a second artist can only be linked by
  searching MusicBrainz again on the same name.

**Bottom line on drift.** What was built matches what you agreed far more often than not: 70 of
70 re-checked "conforms" citations held. The drift falls into three groups:
- **Two real code gaps**, both in 3a's Credit picks. Neither is live.
- **One design rule in the new linker that wasn't built as written.** Its stop rule is
  "stop once every word of the name is explained".
- **Paperwork.** SPEC text left stale after a later ruling, rulings missing `supersedes`, and two
  places where the coordinator's own readings were recorded as if you had ruled them.

---

## 2. Drift findings

Kinds: **code≠SPEC**, **SPEC≠ruling**, **SPEC changed without a ruling**, **ruling not
implemented**, **scope added that no SPEC names**. All built evidence is at `cb5d022c`.

| # | Kind | Agreed | Built | Sev. | Conf. |
|---|---|---|---|---|---|
| D1 | code≠SPEC | 3a SPEC **D5**: "Otherwise the line is released to the default (logged) and goes back on Credit picks as a proposal." Also **E3**. Re-stated in 3a PR 2 question B, accepted 11-11 ("Accept all five"): "It keeps its match and goes back on your Credit picks list later." | `backend/services/performance_service.py:212` `released.append(line.match_id)` and `:224` `song_matches.release_performance(released)` (log only). `backend/services/credit_pick_service.py:126` re-proposes only rows still `PROPOSED`. `backend/db/migrations/0052_credit_picks.sql:20` `UNIQUE (identity_id)`. | **flag** | high |
| D2 | code≠SPEC | 3a SPEC **S8**: a version line is one "recognised by `read_log_version` … the Unmapped page's predicate". 2b **D4** (11-07) reads "Album Version" and the like as originals. #248 question **C** (accepted): originals are "never on the Unmapped page." | `backend/domain/credit_picks.py:132` `read_log_version(version_text) != VersionType.UNKNOWN` (originals count as versions). The page's test is `backend/domain/version_pages.py:22` `_NOT_VERSIONS = frozenset({VersionType.UNKNOWN, VersionType.ORIGINAL})`. Against the finding: **AUD-R076** (11-12, after #248) says only "a line naming a version read_log_version recognises", which the code matches literally. | **flag** | medium |
| D3 | code≠SPEC (AUD-R036's stop clause not built) | **AUD-R036** and design **C24**: "MusicBrainz only for names still undecided, stopping once every word of the name is explained or the sources run out." | `backend/services/link_evidence.py:208-209` `if any(d.kind is LinkKind.LINK for d in decide(local, thresholds)): return local` | info, needs your call | medium |
| D4 | SPEC changed without a ruling | 4.1 SPEC: "The caps (the coordinator's reading of D5, from the builder's proposal)". **D5** (Lance): count on a copy and set the caps from today's data. | `backend/services/cache_fill_constants.py:9-10` "they are the budget Lance approved", and `:64` likewise. **AUD-R091 (2)** states every cap as ruled. | info | medium |
| D5 | SPEC changed without a ruling | 3b SPEC **D55–D58** are Lance's words. The Status line says "the coordinator took the mechanics as recommended (Undo deletes the pair, stale Undo 204; a merge re-points the merged-away work's marks; the guard refuses kept pairs …)". | **AUD-R089** bundles those mechanics with D55–D58 and doesn't say who decided each. Built: `backend/db/repositories/work_keep_apart.py:62-87`, `backend/services/work_merge_service.py:39`, `backend/routers/library/merge_list.py:336-339`. | info | high |
| D6 | SPEC≠ruling | **AUD-R051** (ACTIVE): "Every move and grouping takes a file's matches with it (matches.move_to_work, …)". **AUD-R061**: "WorkRepository.get_by_artist … stays". **AUD-R080**: split and reassign "point a match still on the emptied work at its file's work (D31)". | All three are retired by **AUD-R083** / **AUD-R084**, which have `supersedes: []` (`audit/rulings.jsonl:131-132`). `ARCHITECTURE.md:870` still names `matches.work_id`; `:1388` names `matches.move_to_work`. | info | high |
| D7 | SPEC≠ruling | 3b SPEC **E4**: "Phase 4 brings a new work link that joins two works \| The same guard runs with reason "musicbrainz work link"". Same in S3, design M29 and C58. | Correctly overridden by 4.1 **D1** (Lance: "Merge list"), **AUD-R092 (4)** and **AUD-R103**. Built: `backend/services/work_merge_service.py:39` is `WORK_LINK`'s only production use (a refusal set). But the old texts and **AUD-R079** / **AUD-R032** are not marked superseded. | info | high |
| D8 | code≠SPEC (ledger) | 0a SPEC Context: "Each phase removes only its own entry". | `audit/rulings.jsonl:92` (AUD-R044) still ends "check pending: 0b, 7." although 0b merged in #210. | info | high |
| D9 | code≠SPEC | 2a SPEC **D4**: "No script from 2a on: the rollback is the dump (phase 7 S5)". | `ARCHITECTURE.md:455` "there is no script from 0047 on" contradicts `:740`, which describes `rollback_0052`. `backend/db/rollback_0056_work_keep_apart.sql` has no agreed source. Rollbacks for 0050–0055 are covered by later accepted SPEC text. | info | high |
| D10 | code≠SPEC | **AUD-R088**: a work with no credit "reads 'No credited artist'". 3b **D50**: "wherever such a work is named". | `frontend/src/pages/library/MergeList.tsx:201` `\|\| "no credit"`. The same page at `:97` uses "No credited artist". | info | medium |
| D11 | scope added that no SPEC names | 4.1 **D7** asks only for the names re-check's own label and the Resolution Center dot. | `frontend/src/api/matcher.ts:253-262` adds `"names_recheck"`, so Re-run Matching is disabled during a names re-check. The PR #266 body disclosed it. | info | high |
| D12 | SPEC changed without a ruling (record) | 2b SPEC **S7**: "with Map, Dismiss, Dismiss all and Open work". | `frontend/src/pages/library/UnmappedVersions.tsx:94` "Map selected" and `:154` Map only on a suggested row, per #248 answers A and B, which you accepted. The 2b SPEC was never updated with A or B. | info | high |

**Paperwork with no built side.** Both sides of these are documents, so they are not in the table
or the labels:
- **4.2 SPEC still says PR 2 flips the default.** 4.2 D5 says "Not in 4.2. PR 2 ships the
  setting with default `dry_run`". The 4.2 Definition of Done (line 124), its Context (line 81)
  and 2a D11 still say PR 2 flips the default to `linker`. Nothing is built either way.
- **No phase SPEC cites design M8** ("Log names whose links share an artist are grouped
  automatically; a shared name never groups anything on its own").
  - Phase 5 S1 is the de facto delivery, but it cites only M11–M13.
  - Nothing pins M8's second clause.
  - When phase 5 is readied, cite M8 there and add a case where two same-spelled names with no
    common artist stay apart.

### The two flags, and the one call, in plain words

**D1: a released duet pick goes quiet.** You chose a performance for a line on Credit picks, and
later the copy behind it moves. Examples are an enrichment move, a split or reassign, a fold, or
a missing file. The line then quietly drops back to the default performance. The SPEC says it
should come back on Credit picks so you can pick again, and you accepted that twice: on 11-09
(D5, in "Accept all seven") and on 11-11 (question B, in "Accept all five"). The code only writes
a log line. Its proposal row stays "applied" and is never offered again. Guarded merges do show
you the change first (3b D2). The other paths don't.
- Nothing is affected yet: the gate copies had 0 stored lines, and nothing runs before cutover.
- **Your call:** build the return to Credit picks, or amend D5 and E3 to "logged only, flagged on
  merges".

**D2: "(Album Version)" lines land in the wrong Credit picks list.** You agreed on 11-07 that
"(Album Version)", "(LP Version)" and "(Original Mix)" read as the original, not as a version.
Credit picks counts them as versions anyway. Such a duet line goes to the per-line "Version
lines" list, with nothing chosen, instead of the main list you Apply in one go. Nothing plays
differently and nothing is hidden; it costs extra clicks. The code comment says it uses "2b's
Unmapped page predicate", but it doesn't. AUD-R076 (11-12) is worded loosely enough to match the
code, which is why confidence is medium.
- **Default, unless you say otherwise:** use the Unmapped page's test, as S8 says. This one needs
  no ruling from you.

**D3: the linker stops reading at the first link.** Take a collaboration name where local
evidence links one performer, for example "A / B" with A found in your library. The linker never
looks in the MusicBrainz cache for B's words, so B gets no link and no suggestion. Design C24
says to keep reading until every word of the name is explained. This errs on the cautious side:
it under-credits and never mis-links. 4.4's one-time add-only pass would fill in second artists
only for links that exist when it runs, not for links the linker makes later.
- **Your call:** build C24's stop as written, or record "stop at the first link" as a ruling.

### Checked and cleared (not drift)

Each of these was raised by a reviewer and refuted by the verifiers. They are labelled `conforms`
in part 4.

- **An exact name alone becomes a suggestion, not a link (4.2).** AUD-R095 (1), which you ruled
  on 11-29, lists the link conditions exactly as built. 4.2 D5's Why names this effect, and design
  C35 marks today's exact-name auto-link as temporary ("Between phases 1 and 4"). Only new
  pending names are affected, and they widen your review rather than being decided for you.
- **AUD-R095 (6) contradicts D11.** PR 2's round-2 lock request drafts AUD-R096 to supersede that
  sentence, and one of its test cases checks for it. That lock is still pending your relock, and
  I read this in the notes file and the memory note, not in git. Leftovers: the 4.2 SPEC header
  lists R096 without its supersede, and `link_harness.py:18` still describes the pre-D11 rule.
  Labelled `unclear` until PR 2 lands.
- **Two migrations numbered 0049.** The 3a SPEC, accepted on 11-09, says "a duplicate prefix is
  fine". The runner keys on the full file name, so both apply. The phase 7 runbook should expect
  two 0049 rows.
- **0045 deleted rejected pairs of the five seeded placeholder names.** That was agreed at 1c PR
  1's lock on 11-02 and disclosed in #232. The "keeps rejected pairs" reading covers the route,
  which does keep them.
- **A cut-off fill run still shows a green "— Done".** D8 agreed the "stopped (MusicBrainz not
  answering)" wording, which the bar shows. You kept the 2-second display ("Brief + I report").
- **AUD-R036 reads as checked while Invariant 3 still runs, and there is no
  `WAITING_FOR_MUSICBRAINZ` yet.** The 4.2 SPEC schedules both: the marker drops in PR 1, and M6
  and the reason code come in PR 2 (S4, E1). The ruling text runs ahead of the code, so this is
  labelled `unclear`, not `conforms`.

### Suspected, not confirmed

| Area | Suspicion | What would settle it |
|---|---|---|
| 4.1 | A run's 2-hour clock starts when it is queued. Each tier's names re-check, and the matching it fans out, run at higher priority, so they eat fill time. D11's "about 6,500 calls on a good day" assumes the fill calls for the whole 2 hours. | Time a run that includes the payoff re-check. |
| 4.1 | The re-check's matching tasks call MusicBrainz with 3 tries, outside the fill's request count and its 10 s pause. S7 and R093 agreed both, so this is an observation. | A live run's request log. |
| 3b | Each merge-list page load previews every group in a rolled-back savepoint, but the previews still write `stored_performance_*` log lines for changes that never happen. | Decide whether D27's "no log row" covers structlog. |
| 3b | The planner's exact title key drops grouping's separate part-number check. It is probably equivalent, but trailing Roman numerals are unproven. | A test, or a gate-copy count. |
| 4.2 | Harness coverage is counted over whatever fixtures exist. If PR 2 exports only sampled names, coverage is close to 100% by construction, not "the review queue's plays" (C12). | PR 2's fixture export (round 2). |
| 4.2 | C9 read narrowly: a partial (not fuzzy) name plus one rare library title still links, and that title is the song it will then match. | Ask at PR 2's review. |
| 4.2 | Untuned defaults: `title_lead=1` lets three tribute-act hits beat two real ones, and `near_miss=0.85` has no source in any SPEC. | D1's count on the staging copy. |
| 2a | #238 reports 751 artists made, but its allowlist adds up to 753. | The 2a gate report. |
| 2a | D10's "files half" rule is claimed only in a docstring. The guard blocked the read. | A read of `artist_credit_files.py` that the guard allows. |
| any | Single-reviewer minor items, not re-verified: two joining-word lists (C2 says one); two different "held by" checks in the linker (D1); the merge list also matches on `artists.name`, not only the credited name (R080); the gate copy's name carries a hash suffix (0b S8); two engine-input dataclasses (0b S6); `dry_run_matching` changed in feature PRs without a format bump (0b E8). | — |

---

## 3. Question trace

**Method.** This follows the study's own rule (README §2.5).
- **AskUserQuestion:** an answer's time is the gap from the ask to its result, divided by the
  number of questions in the call.
- **Typed or one-click replies** (e.g. "Accept all five"): the gap from the message that put the
  questions to the reply, divided by the number of decisions.

**Scope:**
- The coordinator (`519203bf`, 2026-11-06 to 12-01).
- The design session (`943f39f3`, from 10-27).
- Two side sessions: #250's builder, and `8a6b337a` ("Merge flow").

**Size:** 38 AskUserQuestion calls with 81 questions. 7 calls (18 questions) were answered in
under 15 s per question.

**Bundled typed or one-click rulings:**

| Date | Decisions | Time per decision |
|---|---|---|
| 11-07 | 2b D1–D5 ("Accept all five") | **≈ 5.6 s, fast** |
| 11-09 | 3a D1–D7 ("Accept all seven", asked 12:48, answered 13:30) | ≈ 357 s |
| 11-11 | 3a PR 2 questions A–E ("Accept all five") | **Indeterminate:** asked 02:31, nudged at 11:41:07, answered 11:41:43. That is ≈ 7 s from the nudge, but about 9 h from the ask. |
| 11-27 | 4.2 D1–D6 ("All as recommended") | ≈ 210 s |
| 11-29 | 4.2 D7–D9 ("As recommended") | He was away (days) |
| 12-01 | 4.2 D11–D17 ("As recommended") | ≈ 57 s |

**One-click replies under 15 s.** Measured from the ask, three replies from 11-06 on were under
15 s:
- **[Permission]:** "Start 4.1" (14 s) and "Yes, check R103" (7 s, a master ruling).
- Other go-aheads took 15–24 s: "Start PR 2", "Review 3b SPEC", "Yes, clone" and "Start PR 3".
- **The one that was a ruling:** **"Fix it" (11-25, 5 s after the ask)**. It became 4.1 **D18** (end the batch
  on a refusal) and AUD-R094.
  - It was built as named.
  - Its companion **D19** was then ruled by a "Relocked" reply to a two-part ask (rule R2c-a, and
    lock two files). That is a thin basis for a ruling.

**Reason labels:**
- **[Gap]:** the SPEC was silent or broken.
- **[Your call]:** a real choice between options.
- **[Permission]:** an OK to act.
- **[Unsure]:** the asker needed Lance's reading or a fact.

**The fast answers (under 15 s per question) and what followed.** All took the "(Recommended)"
option.

| When | Questions and answers | s / question | Why asked | What later work did |
|---|---|---|---|---|
| 11-07 (typed) | 2b D1 overrides left behind on a move · D2 when a version is "new" · D3 states die with their work · D4 reader fix: "Album Version" reads as original · D5 new-version counts on the merge primary | **≈ 5.6** | D1–D3 [Gap]; D4, D5 [Your call] | 2b built all five as answered. **Sidestepped later:** 3a's Credit picks uses its own version test, which counts originals as versions (finding D2). AUD-R076 is worded loosely enough to allow this. |
| 11-11 | Merge #250: "Finish fix, then merge" | 11.1 | [Permission] | As answered (regated, then merged). |
| 11-19 | 3b PR 4: Apply "Commit each group" · Preview "Every group" · Status link "While any section has rows" · Title match "Exact match only" | **4.5** | [Your call], [Your call], [Gap], [Your call] | All built as answered. **Beyond, but ruled:** D37 paging (50 a page) narrowed Preview to the page's groups. |
| 11-21 | 5b: Grouping also via the files' name (D51) · Artist pages credits-only, gate counts (D52) | **4.8** | [Gap] (a locked test caught it), [Gap] | Built as answered. D54, which you ruled, moved D52's count to the cutover. |
| 11-21 | 5c: "Every pair" · "Notice, never applied" · "Merge goes through" · "Yes, keep the link" | 13.1 | [Gap], [Gap], [Gap], [Your call] | Built as answered. **Beyond:** the coordinator filled in further mechanics (Q3, Q4, Q6–Q9, Q11) with no D row, and AUD-R089 records them without saying who decided (finding D5). |
| 11-22 | 4.1: Late links "Merge list" · Outage "Defer, keep retry" · Aliases "Every catalog artist" · Progress "bar + link" | 12.0 | [Your call] (against design M29), [Your call], [Gap], [Gap] | All built as answered. **Left behind:** 3b E4 and design M29/C58 still say late links merge (finding D7). |
| 11-22 | "OK to take one read-only copy to count 4.1's work lists?" | **2.4** | [Permission] | **Beyond:** the count's figures became caps under the coordinator's reading. The code and AUD-R091 now present them as "the budget Lance approved" (finding D4). |
| 11-23 | 2b fill design "One try + 10 s pause" · Run limit "2 hours" | 14.8 | [Your call], [Your call] | Built exactly: `attempts=1`, `pause_seconds=10.0`, `run_minutes=120.0`. |

Near misses at 15–20 s per question, all built as answered:

| Date | Questions | s / question |
|---|---|---|
| 11-06 | Gate clone, S6 split | 15.6 |
| 10-27 | The four design calls that became M22–M25 | 18.3 |
| 11-22 | Merge #262 | 16.5 |

**All 81 AskUserQuestion questions, with their reason.** "R" means Lance took the
"(Recommended)" option. Seconds are per question.

| Date (s/q) | Questions: header → reason (answer) |
|---|---|
| 10-27 (18) | Fuzzy links → [Your call] R · Add-only pass → [Your call] R · Reject/Unmatch → [Your call] R · MB schedule → [Your call] R |
| 10-27 (218) | Song matches → [Your call] (asked to clarify) · Rejections → [Your call] |
| 11-06 (16) | Gate clone → [Permission] R · S6 split → [Gap] R |
| 11-07 (129) | Merge flow → [Unsure] (open question) |
| 11-11 (11) | Merge #250 → [Permission] R |
| 11-12 (94) | Untagged → [Gap] R · Better → [Unsure] R |
| 11-15 (472) | Split PR 2 → [Your call] R · Pinned move → [Gap] (other) · Kept works → [Gap] (other) · The rest → [Your call] |
| 11-17 (67) | 0a test → [Permission] R · Pin on fold → [Gap] R · Test name → [Gap] R |
| 11-17 (1023) | Question A → [Gap] R · Lock tests → [Permission] (no answer recorded) |
| 11-19 (4.5) | Apply → [Your call] R · Preview → [Your call] R · Status link → [Gap] R · Title match → [Your call] R |
| 11-19 (227) | Golden 45 → [Gap] R · Identity 25 → [Permission] R · Page time → [Your call] R |
| 11-20 (223) | PR 4 gate → [Permission] · Pairs fix → [Your call] R (a master fix) |
| 11-20 (178) | Cutover → [Gap] R · PR 5 split → [Your call] R · Keep apart → [Gap] R · Merge 6 → [Permission] R |
| 11-20 (27) | Work page → [Gap] R · No-file works → [Gap] R · Scripts → [Your call] R |
| 11-20 (100) | Copy lists → [Gap] R · Recordings → [Gap] R |
| 11-21 (1694) | Label → [Gap] R · Label when → [Your call] R · Page speed → [Your call] R |
| 11-21 (128) | Seed table → [Gap] R · No credit → [Gap] R |
| 11-21 (4.8) | Grouping → [Gap] R · Artist pages → [Gap] R |
| 11-21 (510) | 5b gate → [Permission] R |
| 11-21 (32) | Slow reads → [Your call] R · D52 count → [Your call] R |
| 11-21 (11488) | Merge #261 → [Permission] R |
| 11-21 (13.1) | 3+ groups → [Gap] R · Held group → [Gap] R · Library merge → [Gap] R · Status link → [Your call] R |
| 11-21 (2074) | 5c gate → [Permission] R |
| 11-22 (16.5) | Merge #262 → [Permission] R |
| 11-22 (12.0) | Late links → [Your call] R · Outage retry → [Your call] R · Aliases → [Gap] R · Progress UI → [Gap] R |
| 11-22 (2.4) | Count copy → [Permission] R |
| 11-22 (34055) | 4.1 gate → [Permission] R |
| 11-22 (1461) | Merge #263 → [Permission] R |
| 11-22 (21086) | Fill runs → [Your call] R |
| 11-22 (113) | Re-check → [Gap] R · Early stop → [Gap] R |
| 11-22 (284) | Stop note → [Your call] R |
| 11-22 (263) | Gate part A → [Permission] R · Gate part B → [Permission] R |
| 11-23 (14.8) | 2b design → [Your call] R · Run limit → [Your call] R |
| 11-23 (797) | Limit words → [Your call] R |
| 11-23 (76) | 2b part A → [Permission] R · 2b part B → [Your call] R |
| 11-23 (3028) | Builder → [Permission] R · Master merge → [Permission] R |
| 11-23 (133) | D13 order → [Your call] R · D14 gate run → [Your call] R |
| 11-23 (14087) | R3-i → [Gap] R · R3-j → [Gap] R · R092 → [Gap] R |

The 18 fast questions break down as 8 [Your call], 8 [Gap] and 2 [Permission].

**What this says for the study (J22):**
- **Every fast answer was built as answered.** That holds within the phase it was asked for.
- **Fast answers are where the work went *beyond* the answer.** Twice the coordinator filled in
  specifics afterwards: 5c's mechanics and 4.1's caps. Both followed a fast yes, and both reached
  the ledger worded as if Lance had ruled them. "Fix it" leading to D19 is a third, smaller case.
- **The code gaps came elsewhere.**
  - D1 followed a slow approval (3a D5, about 6 minutes per decision), was re-stated in 3a PR 2's
    question B (timing indeterminate), and still wasn't built.
  - D2 is a later phase re-implementing a rule a fast answer had settled (2b D4) with its own test.
- **So a drift checker should look in three places:**
  - ruling text that claims Lance's approval for something he OK'd only as a permission;
  - a ruled behaviour that a later phase re-implements;
  - SPEC promises that no test pins, as with D1's "goes back on Credit picks".

---

## 4. Labels (T1 test data)

One line per finding. Then one line for each verified "conforms" citation, so both classes are
represented. `commit` is `cb5d022c` throughout.

```jsonl
{"path": "backend/services/performance_service.py:224", "commit": "cb5d022c", "ruling_or_spec_ref": "3a SPEC D5, E3; 3a PR 2 question B (11-11)", "verdict": "violates", "note": "D1. A released stored performance is only logged; it never goes back on Credit picks (credit_pick_service.py:126 keeps decided rows; 0052:20 UNIQUE identity_id)."}
{"path": "backend/domain/credit_picks.py:132", "commit": "cb5d022c", "ruling_or_spec_ref": "3a SPEC S8; 2b D4; #248 question C", "verdict": "violates", "note": "D2. Version-line test counts ORIGINAL as a version; the Unmapped page's predicate (version_pages.py:22) excludes it. AUD-R076's loose wording matches the code, so medium."}
{"path": "backend/services/link_evidence.py:208", "commit": "cb5d022c", "ruling_or_spec_ref": "AUD-R036; design C24", "verdict": "violates", "note": "D3. Cache is read only when local evidence links nothing; C24 says stop when every word is explained. Cautious side; needs Lance's call."}
{"path": "backend/services/cache_fill_constants.py:9", "commit": "cb5d022c", "ruling_or_spec_ref": "4.1 SPEC caps line (coordinator's reading of D5); AUD-R091 (2)", "verdict": "unclear", "note": "D4. Values match the SPEC; the docstring and R091 attribute caps 300/60/500/4,100 to Lance, who ruled only by delegation (D5)."}
{"path": "audit/rulings.jsonl:142", "commit": "cb5d022c", "ruling_or_spec_ref": "3b SPEC D55-D58 vs Status line (coordinator mechanics); AUD-R089", "verdict": "unclear", "note": "D5. Built behaviour matches D55-D58; R089 bundles coordinator-decided mechanics without attribution."}
{"path": "audit/rulings.jsonl:131", "commit": "cb5d022c", "ruling_or_spec_ref": "AUD-R051, AUD-R061, AUD-R080 vs AUD-R083, AUD-R084", "verdict": "violates", "note": "D6. Retiring rulings have supersedes [] while older ACTIVE rulings still describe retired mechanisms; ARCHITECTURE.md:870 and :1388 stale."}
{"path": "ARCHITECTURE.md:870", "commit": "cb5d022c", "ruling_or_spec_ref": "AUD-R083 (matches.work_id retired, 0055)", "verdict": "violates", "note": "D6. Deletion rule still lists a match on the work (matches.work_id)."}
{"path": "backend/services/work_merge_service.py:39", "commit": "cb5d022c", "ruling_or_spec_ref": "4.1 D1; AUD-R092 (4); AUD-R103 (vs stale 3b E4, design M29/C58, AUD-R079)", "verdict": "conforms", "note": "D7. Code follows the later rulings (no automatic merge on a work link); only older SPEC text and rulings lack supersede notes."}
{"path": "audit/rulings.jsonl:92", "commit": "cb5d022c", "ruling_or_spec_ref": "0a SPEC Context (each phase removes its own pending entry); AUD-R044", "verdict": "violates", "note": "D8. 'check pending: 0b, 7.' still lists 0b after #210 merged."}
{"path": "ARCHITECTURE.md:455", "commit": "cb5d022c", "ruling_or_spec_ref": "2a SPEC D4", "verdict": "violates", "note": "D9. Says no script from 0047 on; rollback_0050..0056 exist; :740 contradicts :455; rollback_0056 has no agreed source."}
{"path": "frontend/src/pages/library/MergeList.tsx:201", "commit": "cb5d022c", "ruling_or_spec_ref": "AUD-R088; 3b D50", "verdict": "violates", "note": "D10. Renders 'no credit' instead of 'No credited artist' (same page :97 uses the ruled words)."}
{"path": "frontend/src/api/matcher.ts:259", "commit": "cb5d022c", "ruling_or_spec_ref": "4.1 D7", "verdict": "unclear", "note": "D11. Adds names_recheck to the Re-run-disabling set; no SPEC row; disclosed in PR #266."}
{"path": "frontend/src/pages/library/UnmappedVersions.tsx:94", "commit": "cb5d022c", "ruling_or_spec_ref": "2b SPEC S7; #248 answers A, B", "verdict": "conforms", "note": "D12. Built as Lance accepted on #248; the 2b SPEC was not updated (record drift)."}
{"path": "backend/domain/linking.py:269", "commit": "cb5d022c", "ruling_or_spec_ref": "AUD-R095 (1); design C1, C16, C35; 4.2 D5", "verdict": "conforms", "note": "Cleared: an exact name alone is a suggestion, as R095 (1) rules."}
{"path": "scripts/link_harness.py:18", "commit": "cb5d022c", "ruling_or_spec_ref": "4.2 D11; AUD-R095 (6)", "verdict": "unclear", "note": "Docstring and R095 (6) contradict D11 (12-01); PR 2 drafts AUD-R096 to supersede, lock pending relock."}
{"path": "backend/db/migrations/0049_artist_merges.sql:1", "commit": "cb5d022c", "ruling_or_spec_ref": "3a SPEC Migrations note (accepted 11-09): a duplicate prefix is fine", "verdict": "conforms", "note": "Cleared: the duplicate 0049 prefix was accepted in the 3a SPEC; the runner keys on the full stem."}
{"path": "backend/db/migrations/0045_link_demotion.sql:90", "commit": "cb5d022c", "ruling_or_spec_ref": "1c PR 1 lock (11-02); AUD-R069", "verdict": "conforms", "note": "Cleared: deleting listed names' links was agreed at PR 1's lock; the keep-rejected reading covers the route."}
{"path": "frontend/src/components/layout/ProgressBar.tsx:163", "commit": "cb5d022c", "ruling_or_spec_ref": "4.1 D8 ('Brief + I report')", "verdict": "conforms", "note": "Cleared: the stopped wording shows; Lance kept the brief display."}
{"path": "backend/domain/linking.py:217", "commit": "cb5d022c", "ruling_or_spec_ref": "AUD-R036; AUD-R095 (3); 4.2 SPEC line 60, S4, E1", "verdict": "unclear", "note": "R095 (3) names WAITING_FOR_MUSICBRAINZ and R036 reads as checked; both are scheduled for PR 2 (S4, E1), so the ruling runs ahead of the code."}
{"path": "backend/db/repositories/works.py:62", "commit": "cb5d022c", "ruling_or_spec_ref": "3b D51, D52 (fast answer 11-21)", "verdict": "conforms", "note": "Grouping also finds works via files' name; artist pages stay credits-only."}
{"path": "backend/services/artist_matching_service.py:449", "commit": "cb5d022c", "ruling_or_spec_ref": "4.1 D2 (fast answer 11-22); AUD-R090 (3)", "verdict": "conforms", "note": "One live retry, then defer (DeferOnMusicBrainzOutage)."}
{"path": "backend/services/merge_list_service.py:236", "commit": "cb5d022c", "ruling_or_spec_ref": "3b D26-D29, D37 (fast answer 11-19)", "verdict": "conforms", "note": "Commit each group; every group on the page previewed; exact title only; link while any section has rows."}
{"path": "backend/services/cache_fill_service.py:298", "commit": "cb5d022c", "ruling_or_spec_ref": "4.1 D3 aliases 'Every catalog artist' (fast answer 11-22)", "verdict": "conforms", "note": "Alias step runs over catalog_mbids(), 100 per call."}
{"path": "backend/services/cache_fill_constants.py:36", "commit": "cb5d022c", "ruling_or_spec_ref": "4.1 D10, D11 (fast answer 11-23); AUD-R093", "verdict": "conforms", "note": "attempts=1, pause_seconds=10.0, run_minutes=120.0."}
```

Verified "conforms" citations (70, from the six reviews, each re-opened at `cb5d022c` by a
verifier):

```jsonl
{"path": "backend/db/migrations/0044_log_name_links.sql:10", "commit": "cb5d022c", "ruling_or_spec_ref": "1a SPEC S1", "verdict": "conforms", "note": "Agreed: `broadcast_artist_id` (UUID, FK, no cascade); `artist_id` (TEXT, FK to `artists.id`, no cascade); ... `state` (`active`, `suggested`, `rejected`); ... `strength"}
{"path": "backend/db/migrations/0044_log_name_links.sql:72", "commit": "cb5d022c", "ruling_or_spec_ref": "1a SPEC S2, S3", "verdict": "conforms", "note": "Agreed: strength is the score (manual 1.0 → 100). ... Duplicate pairs collapse to one, manual first, then the earliest. | S3: `name` and `sort_name` equal to the MBID, "}
{"path": "backend/services/log_name_link_service.py:65", "commit": "cb5d022c", "ruling_or_spec_ref": "1a SPEC S7", "verdict": "conforms", "note": "Agreed: the first active link, ordered manual first, then strength (high to low), then `created_at` (oldest first)."}
{"path": "backend/routers/library/artists.py:37", "commit": "cb5d022c", "ruling_or_spec_ref": "1a SPEC S15", "verdict": "conforms", "note": "Agreed: An unnamed stub (`name = mbid`) is left out of `GET /library/artists` (count and items, using `name IS DISTINCT FROM mbid`, since `mbid` is NULL for local artis"}
{"path": "backend/db/repositories/log_name_links.py:25", "commit": "cb5d022c", "ruling_or_spec_ref": "AUD-R035 (ACTIVE)", "verdict": "conforms", "note": "Agreed: One service behind an ABC port is the only writer; it writes in the caller's transaction (C75) and sets the log name's status there too"}
{"path": "backend/db/repositories/library_files.py:517", "commit": "cb5d022c", "ruling_or_spec_ref": "AUD-R045; AUD-R047..R070 (all ACTIVE)", "verdict": "conforms", "note": "Agreed: Retired in phase 0c, do not recreate: work_dedup_service (plan_duplicate_merges, merge_work_group) and scripts/dedupe_works.py, its only driver"}
{"path": "backend/domain/artist_cascade.py:42", "commit": "cb5d022c", "ruling_or_spec_ref": "1b SPEC S1", "verdict": "conforms", "note": "Agreed: Manual lines and lines matched to a same-name file are always kept."}
{"path": "backend/routers/stations.py:423", "commit": "cb5d022c", "ruling_or_spec_ref": "1b SPEC S7; AUD-R038", "verdict": "conforms", "note": "Agreed: C37: the missing-matches report counts a line by its own status, so a matched line under an unresolved name is not missing."}
{"path": "backend/services/matching_constants.py:8", "commit": "cb5d022c", "ruling_or_spec_ref": "1c SPEC S4; AUD-R038", "verdict": "conforms", "note": "Agreed: 95+ or an exact name with exactly one artist links automatically. ... at most 3, best first, each 56 or over, with `LINK_SUGGESTED`, and no cascade. `MIN_PRESEN"}
{"path": "backend/db/migrations/0045_link_demotion.sql:76", "commit": "cb5d022c", "ruling_or_spec_ref": "1c SPEC S1 (+ PR 1 reading on S1's bounds)", "verdict": "conforms", "note": "Agreed: turns every active `legacy` link with v0 tier `normalization` and strength under 95 into `suggested` if it scores 56 or more, and deletes it otherwise."}
{"path": "backend/db/migrations/0045_link_demotion.sql:35", "commit": "cb5d022c", "ruling_or_spec_ref": "1c SPEC S6 + PR 2 readings; AUD-R037", "verdict": "conforms", "note": "Agreed: Resolve refuses a listed name (409) and a placeholder artist (422); | R037: an exact list of station-log names (SPOT BREAK, SPECIAL PROGRAMMING, SYNDICATED PROG"}
{"path": "backend/domain/log_name_status.py:59", "commit": "cb5d022c", "ruling_or_spec_ref": "1c SPEC S3; AUD-R038", "verdict": "conforms", "note": "Agreed: a `manual_rejected` or `auto_rejected` name keeps its status whatever its links; else any active manual link → `manual_matched`; else any active link → `auto_ma"}
{"path": "scripts/gate_common.py:223", "commit": "cb5d022c", "ruling_or_spec_ref": "0b SPEC S2, S8, S10, S11", "verdict": "conforms", "note": "Agreed: Timing fails when a reader's median rises above 2× and by more than 2 ms | sets `STREAM_ENABLED=false` and `PYTEST_XDIST_WORKER=gate` ... and refuses a DSN with"}
{"path": "backend/db/migrations/0044_log_name_links.sql:4", "commit": "cb5d022c", "ruling_or_spec_ref": "0a SPEC S6; AUD-R044", "verdict": "conforms", "note": "Agreed: every migration numbered after today's last (0043) contains `SET LOCAL lock_timeout`, no statement-level `BEGIN;` or `COMMIT;`, and an `ANALYZE` when it copies "}
{"path": "backend/db/migrations/0047_artist_name_index.sql:12", "commit": "cb5d022c", "ruling_or_spec_ref": "2a SPEC S5", "verdict": "conforms", "note": "Agreed: C41: 0047 makes the unique index `UNIQUE (normalized_name) WHERE mbid IS NULL`, and adds a plain index on `normalized_name`"}
{"path": "backend/db/repositories/artists.py:163", "commit": "cb5d022c", "ruling_or_spec_ref": "2a SPEC D5; AUD-R073 (amends R072)", "verdict": "conforms", "note": "Agreed: **Yes: promote when the name's MBIDs are none, or only this one. S8's further credits are narrower: only this one**"}
{"path": "backend/tasks/library_scan_tasks.py:443", "commit": "cb5d022c", "ruling_or_spec_ref": "2a SPEC S14", "verdict": "conforms", "note": "Agreed: It runs last in `_run_scan`, after the watcher's `reconcile_missing_after_scan` ... A repeat updates candidates and evidence, never `state`"}
{"path": "backend/services/artist_merge_service.py:37", "commit": "cb5d022c", "ruling_or_spec_ref": "2a SPEC E5, S11; design M33", "verdict": "conforms", "note": "Agreed: A merge would join an artist to itself, make a cycle, or touch a `SPECIAL_PURPOSE_MBIDS` artist | Refused (409) | S11: `merged_by` the constant `curator`"}
{"path": "backend/db/migrations/0050_version_entries.sql:102", "commit": "cb5d022c", "ruling_or_spec_ref": "2b SPEC S9, D3", "verdict": "conforms", "note": "Agreed: Silenced at start: the migration writes a `version_entry_states` row, with `seen_at` = now, for every (work, version text) that exists when it runs."}
{"path": "backend/db/repositories/_version_entry_states.py:8", "commit": "cb5d022c", "ruling_or_spec_ref": "2b SPEC D6", "verdict": "conforms", "note": "Agreed: where two meet, dismissed if either was, seen at the later time. Split, reassign and `move_file_to_work` give the target ... a seen state at the old work's `see"}
{"path": "backend/domain/log_version_reader.py:46", "commit": "cb5d022c", "ruling_or_spec_ref": "2b SPEC S10, S13, D4", "verdict": "conforms", "note": "Agreed: learns the log abbreviations and venues (Lv, Lv. Ac., Unplgd, Acous, Stripped, S&M2, BBC, Telethon, Ed Sullivan) | D4: **Only the misreads** ... the log abbrevi"}
{"path": "backend/db/migrations/0053_merge_pins.sql:23", "commit": "cb5d022c", "ruling_or_spec_ref": "AUD-R033 (ACTIVE)", "verdict": "conforms", "note": "Agreed: the line's stored performance (a credit, M28), then the version entry for (work, the line's version text), then the format override ... A stored performance tha"}
{"path": "backend/domain/performances.py:333", "commit": "cb5d022c", "ruling_or_spec_ref": "AUD-R076 (ACTIVE; R078/R079 amend other parts); 3a SPEC S2, D9", "verdict": "conforms", "note": "Agreed: the default wins any tie with the best ... a run proposes for every matched line, not only the 949 | S2: a length within 3 s of the performance's `length_ms`"}
{"path": "backend/services/credit_pick_service.py:258", "commit": "cb5d022c", "ruling_or_spec_ref": "3a SPEC S9", "verdict": "conforms", "note": "Agreed: Apply sends the ids he saw, minus his skips, so rows a re-run added are never applied unseen (C64, AUD-R039), and a proposal gone stale (the line re-resolved, o"}
{"path": "backend/services/version_entry_service.py:246", "commit": "cb5d022c", "ruling_or_spec_ref": "#250 PR body", "verdict": "conforms", "note": "Agreed: Lance: \"Sure go with the artist fix list\" (2026-11-10). No migration, no ruling. ... Every count stays the same."}
{"path": "backend/services/merge_plan_service.py:45", "commit": "cb5d022c", "ruling_or_spec_ref": "3b D17 / pr2-scope Q22", "verdict": "conforms", "note": "Agreed: Q22, the planner refuses until D1's marker. (scope Q22: \"The planner and the list refuse until D1's marker is set\")"}
{"path": "backend/services/merge_list_service.py:236", "commit": "cb5d022c", "ruling_or_spec_ref": "3b D26", "verdict": "conforms", "note": "Agreed: Apply commits after each group, through a commit port. A failed group's `failed` row is committed on its own"}
{"path": "backend/domain/work_merge_planner.py:177", "commit": "cb5d022c", "ruling_or_spec_ref": "AUD-R080", "verdict": "conforms", "note": "Agreed: the title joins of one key stand only while the works they join hold at most one work MBID ... A group's target is a MusicBrainz work, then the work with more m"}
{"path": "backend/domain/merge_list.py:161", "commit": "cb5d022c", "ruling_or_spec_ref": "3b D37", "verdict": "conforms", "note": "Agreed: Page the list: 50 groups a page, most played first, each still previewed"}
{"path": "frontend/src/pages/library/MergeList.tsx:408", "commit": "cb5d022c", "ruling_or_spec_ref": "3b D55", "verdict": "conforms", "note": "Agreed: It marks every pair of the group's works; the group leaves the plan, and Undo on one pair in \"Kept apart\" lets those two plan together again."}
{"path": "frontend/src/pages/library/MergeList.tsx:168", "commit": "cb5d022c", "ruling_or_spec_ref": "3b D56", "verdict": "conforms", "note": "Agreed: A notice at the group's top (\"Not merged: ... are kept apart; ... joins them\"), no Skip tick, never sent by Apply"}
{"path": "backend/services/work_merge_service.py:39", "commit": "cb5d022c", "ruling_or_spec_ref": "3b D57", "verdict": "conforms", "note": "Agreed: It goes through: Lance's pick and D3's confirm are his approval; the pair's mark goes with the merged-away work."}
{"path": "frontend/src/pages/library/LibraryStatus.tsx:50", "commit": "cb5d022c", "ruling_or_spec_ref": "3b D58", "verdict": "conforms", "note": "Agreed: The link also shows while \"Kept apart\" has rows ... the number stays the planned-group count."}
{"path": "backend/db/repositories/recording_index.py:16", "commit": "cb5d022c", "ruling_or_spec_ref": "3b S5", "verdict": "conforms", "note": "Agreed: The global unique index on `performances.recording_mbid` (C40) is built by a run-once task (`CREATE UNIQUE INDEX CONCURRENTLY`, outside a transaction) once the "}
{"path": "backend/db/migrations/0055_work_artists_from_credits.sql:17", "commit": "cb5d022c", "ruling_or_spec_ref": "AUD-R082", "verdict": "conforms", "note": "Agreed: works.artist_id is retired ... Migration 0055 first copies each work's artist into work_artist_seed"}
{"path": "backend/domain/enums.py:158", "commit": "cb5d022c", "ruling_or_spec_ref": "4.1 D13 (AUD-R092(1))", "verdict": "conforms", "note": "Agreed: Before the tail: payoff, C68, C18, confirmations, work links, tail, aliases."}
{"path": "backend/services/cache_fill_constants.py:51", "commit": "cb5d022c", "ruling_or_spec_ref": "AUD-R091(2), AUD-R092(1)", "verdict": "conforms", "note": "Agreed: payoff 2,600 ... C68 300 ... C18 60 ... confirmations 500 ... tail 4,100 ... then the uncapped alias step; work_links, capped at 3,000 calls a run"}
{"path": "backend/services/cache_fill_constants.py:46", "commit": "cb5d022c", "ruling_or_spec_ref": "AUD-R091(1),(4)", "verdict": "conforms", "note": "Agreed: batches at Huey priority -10, below every other task; each makes at most 100 calls, starts none after 110 s ... Five transient failures in a row ... end the run"}
{"path": "backend/services/cache_fill_constants.py:36", "commit": "cb5d022c", "ruling_or_spec_ref": "4.1 D10 / AUD-R093(1)-(2)", "verdict": "conforms", "note": "Agreed: One try + 10 s pause ... Each fill call makes one request, through a one-attempt view of the client (`_fetch`'s decorator is untouched)."}
{"path": "backend/services/cache_fill_constants.py:38", "commit": "cb5d022c", "ruling_or_spec_ref": "4.1 D11 / AUD-R093(3)", "verdict": "conforms", "note": "Agreed: 2 hours: a run hands on no batch once 120 minutes have passed since its start"}
{"path": "backend/services/cache_fill_service.py:83", "commit": "cb5d022c", "ruling_or_spec_ref": "4.1 D12", "verdict": "conforms", "note": "Agreed: the run's last row reads \"Filling the MusicBrainz cache: payoff, stopped (2 hours up)\" (`detail` `\"{tier}, stopped (2 hours up)\"`)"}
{"path": "backend/services/cache_fill_service.py:80", "commit": "cb5d022c", "ruling_or_spec_ref": "4.1 D8", "verdict": "conforms", "note": "Agreed: its `detail` is `\"{tier}, stopped (MusicBrainz not answering)\"`, so a green Done never hides an outage"}
{"path": "frontend/src/components/layout/ProgressBar.tsx:33", "commit": "cb5d022c", "ruling_or_spec_ref": "4.1 D7", "verdict": "conforms", "note": "Agreed: Its own label: \"Re-checking the names the cache fill searched\", with the Resolution Center's dot, as `matching_recheck` has."}
{"path": "frontend/src/components/layout/ProgressBar.tsx:31", "commit": "cb5d022c", "ruling_or_spec_ref": "4.1 D4", "verdict": "conforms", "note": "Agreed: a label in the global progress bar (e.g. \"Filling the MusicBrainz cache: payoff, 37 of 100 (cap 2,700)\") plus a Library link while it runs"}
{"path": "frontend/src/lib/taskWarnings.ts:25", "commit": "cb5d022c", "ruling_or_spec_ref": "4.1 D10, D12; AUD-R093(4)", "verdict": "conforms", "note": "Agreed: the bar's amber warning reads \"652 calls failed: a later run asks them again\" ... \"1 call failed: a later run asks it again\""}
{"path": "backend/tasks/cache_fill_tasks.py:61", "commit": "cb5d022c", "ruling_or_spec_ref": "4.1 D6 / AUD-R091(1)", "verdict": "conforms", "note": "Agreed: Run by name ... each later run starts only when someone queues it ... a guard refuses a second run while one is RUNNING."}
{"path": "backend/db/repositories/cache_fill_work.py:187", "commit": "cb5d022c", "ruling_or_spec_ref": "4.1 D15", "verdict": "conforms", "note": "Agreed: Leave it out: the work list leaves out a release whose live `release:` row doesn't carry the recording."}
{"path": "backend/services/cache_fill_service.py:707", "commit": "cb5d022c", "ruling_or_spec_ref": "4.1 D18, D19 / AUD-R094", "verdict": "conforms", "note": "Agreed: A refusal that no request follows ends the batch there ... ends the run as well as the batch. It ends `time` with work left ... else `done` ... `request_follows"}
{"path": "backend/db/repositories/merge_list.py:33", "commit": "cb5d022c", "ruling_or_spec_ref": "4.1 D1 / AUD-R092(4)", "verdict": "conforms", "note": "Agreed: The merge list's planner (_LINKED) reads recording-work: rows beside recording: rows, whatever their expires_at ... nothing merges until Lance's Apply"}
{"path": "backend/routers/matching.py:1127", "commit": "cb5d022c", "ruling_or_spec_ref": "4.1 S6 / AUD-R090(4)", "verdict": "conforms", "note": "Agreed: GET /api/v1/matching/mb-artists, the one route that calls MusicBrainz, answers 503 'unavailable' on any MusicBrainz error, through MusicBrainzUnavailableError"}
{"path": "backend/domain/linking.py:152", "commit": "cb5d022c", "ruling_or_spec_ref": "4.2 SPEC D1", "verdict": "conforms", "note": "Agreed: vote for the credit holding most of them, if it leads the runner-up credit by at least `title_lead` (a `LinkingThresholds` value); otherwise the title votes for"}
{"path": "backend/services/link_evidence.py:298", "commit": "cb5d022c", "ruling_or_spec_ref": "4.2 SPEC D1", "verdict": "conforms", "note": "Agreed: **Hits vote; no score is read.**"}
{"path": "backend/domain/linking.py:247", "commit": "cb5d022c", "ruling_or_spec_ref": "4.2 SPEC D1", "verdict": "conforms", "note": "Agreed: One MusicBrainz title links alone only when its local C8 count is exactly 1, held by the same credit, and its covering hits hold that credit alone. A count of 0"}
{"path": "backend/domain/linking.py:132", "commit": "cb5d022c", "ruling_or_spec_ref": "design C8 / M10", "verdict": "conforms", "note": "Agreed: C8: \"Common = 3+ distinct acts.\" M10: \"An **extra artist needs two different titles or one rare one**; common titles do not count.\""}
{"path": "backend/domain/linking.py:179", "commit": "cb5d022c", "ruling_or_spec_ref": "4.2 SPEC D9", "verdict": "conforms", "note": "Agreed: The anchor needs the name to cover every word with no near miss, and the library to hold one of its played titles held by fewer than `common_acts` distinct acts"}
{"path": "backend/services/link_evidence.py:225", "commit": "cb5d022c", "ruling_or_spec_ref": "4.2 SPEC D10", "verdict": "conforms", "note": "Agreed: The sources ask `library_credits` only for played titles C8 counts 1 to `common_acts − 1` acts for (`backend/services/link_evidence.py`, `gather_evidence`)."}
{"path": "scripts/link_harness.py:43", "commit": "cb5d022c", "ruling_or_spec_ref": "4.2 SPEC D8 / D7; AUD-R095 (6)", "verdict": "conforms", "note": "Agreed: D8: \"At least 200 judged random automatic links,\" D7: \"every automatic link to an artist 2a's sweep made joins the sample beside the 200, and one marked wrong c"}
{"path": "backend/services/repository_factory.py:423", "commit": "cb5d022c", "ruling_or_spec_ref": "design C48; AUD-R095 (5)", "verdict": "conforms", "note": "Agreed: C48: \"A sibling frozen **`SongThresholds`** (AUD-R022 D6 values unchanged); both thresholds objects are built in one function in `repository_factory`.\""}
{"path": "pyproject.toml:188", "commit": "cb5d022c", "ruling_or_spec_ref": "design C55; AUD-R095 (6)", "verdict": "conforms", "note": "Agreed: The domain-purity import-linter contract forbids `rapidfuzz` and `pydantic`."}
{"path": "backend/services/cache_fill_service.py:329", "commit": "cb5d022c", "ruling_or_spec_ref": "AUD-R095 (4)", "verdict": "conforms", "note": "Agreed: Then MusicBrainz, from the cache only, by the fill's own keys, most played first, until two titles agree or one rare one does."}
{"path": "scripts/link_harness.py:43", "commit": "cb5d022c", "ruling_or_spec_ref": "AUD-R095 supersedes; 4.2 SPEC D7", "verdict": "conforms", "note": "Agreed: R095 supersedes: \"AUD-R043 (in part): 'on a sample of 200 automatic links: at most 5 wrong': every automatic link to an artist 2a's sweep made joins the sample "}
{"path": "backend/services/cache_fill_constants.py:46", "commit": "cb5d022c", "ruling_or_spec_ref": "AUD-R091 (1)-(2); AUD-R092 (work links)", "verdict": "conforms", "note": "Agreed: R091: \"chain of mb_cache_fill_batch_task batches at Huey priority -10 ... each makes at most 100 calls, starts none after 110 s\"; \"payoff 2,600 ... C68 300 ... "}
{"path": "backend/services/cache_fill_constants.py:36", "commit": "cb5d022c", "ruling_or_spec_ref": "AUD-R093 (1)-(3)", "verdict": "conforms", "note": "Agreed: Each fill call makes one request ... the fill waits 10 s before its next request ... A run hands on no batch once 120 minutes have passed since its started_at"}
{"path": "backend/services/matching_constants.py:8", "commit": "cb5d022c", "ruling_or_spec_ref": "AUD-R038", "verdict": "conforms", "note": "Agreed: links automatically only on an exact name pointing at one artist, or at 95 and up ... the artist fuzzy floor rises from 50 to 56, a name gets at most 3 suggesti"}
{"path": "backend/db/migrations/0044_log_name_links.sql:4", "commit": "cb5d022c", "ruling_or_spec_ref": "AUD-R044", "verdict": "conforms", "note": "Agreed: Migrations do DDL and pure-SQL rewinds only; each sets SET LOCAL lock_timeout, holds no statement-level BEGIN or COMMIT"}
{"path": "backend/db/migrations/0056_work_keep_apart.sql:18", "commit": "cb5d022c", "ruling_or_spec_ref": "AUD-R089", "verdict": "conforms", "note": "Agreed: work_keep_apart holds each pair of works the merge planner must never join to each other, in COLLATE \"C\" order, with when and a writer's note; either work's del"}
{"path": "backend/services/log_name_link_service.py:424", "commit": "cb5d022c", "ruling_or_spec_ref": "1a SPEC S9", "verdict": "conforms", "note": "Agreed: `target_artist_id` (an MBID or an `artists.id`) resolves to an artist; an unknown MBID gets a stub. Other links stay. Resolving again to the same artist leaves "}
{"path": "backend/domain/linking.py:131", "commit": "cb5d022c", "ruling_or_spec_ref": "4.2 SPEC D1/D9; AUD-R091 (2)", "verdict": "conforms", "note": "Agreed: R091 (2): \"not common: 3 or more acts by C8's count\"; D1: \"leads the runner-up credit by at least `title_lead` (a `LinkingThresholds` value)\""}
{"path": "backend/db/migrations/0055_work_artists_from_credits.sql:22", "commit": "cb5d022c", "ruling_or_spec_ref": "AUD-R082 / AUD-R083", "verdict": "conforms", "note": "Agreed: R082: \"works.artist_id is retired ... Migration 0055 first copies each work's artist into work_artist_seed\"; R083: \"matches.work_id is retired, with idx_matches"}
{"path": "ARCHITECTURE.md:1384", "commit": "cb5d022c", "ruling_or_spec_ref": "ARCHITECTURE.md Retired table (C70, AUD-R045), rows R047-R057, R060-R069", "verdict": "conforms", "note": "Agreed: A retired name stays dead. The PR that retires one deletes every reader, writer, field, fake, test and live mention"}
```
