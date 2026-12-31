----------------------------- MODULE ClickRecheck -----------------------------
(***************************************************************************)
(* The re-check after a click that changes what a log name's songs can     *)
(* match (phase 4.4 PR 1, AUD-R123): does recheck_linked_songs_task heal   *)
(* every result scored on the old links? ARCHITECTURE.md "Background work" *)
(* describes it.                                                           *)
(*                                                                         *)
(* What is modelled, and where it lives in the code:                       *)
(*   - One log name, matched before and after the click, and its songs.    *)
(*     reach is the committed set of artists the name reaches: 0 before    *)
(*     the click, 1 after it.                                              *)
(*   - A matching run: identity_matching_service.match_identities_for_     *)
(*     playlist. It lists the pending songs, reads the name's reach once,  *)
(*     writes each song while it is still pending (update_match_status_    *)
(*     if_pending) into its open transaction, and commits at the end.      *)
(*   - The merge click (routers/library/artists.py, Merge and Unmerge      *)
(*     alike): commits the new reach, then queues the job. It touches no   *)
(*     song itself.                                                        *)
(*   - The link click (routers/matching.py, resolve_artist): in one        *)
(*     transaction it commits the new reach and puts the name's undecided  *)
(*     songs back to pending, so it waits while a run holds one of their   *)
(*     rows. Then it queues the job, then a run.                           *)
(*   - The job (matching_recheck_tasks.recheck_linked_songs_task): puts    *)
(*     the undecided songs back to pending, commits, and queues a run when *)
(*     the name has a pending song.                                        *)
(*                                                                         *)
(* Abstractions:                                                           *)
(*   - A result is "undecided" (needs_review or auto_rejected) or "auto"   *)
(*     (auto_matched), whichever TLC picks, with the reach it was scored   *)
(*     on.                                                                 *)
(*   - Songs are written in one order, as one run's query lists them.      *)
(*   - All the name's songs are on one playlist.                           *)
(*   - A run killed after the click is queued again: its songs are still   *)
(*     pending, and the next re-check fans out by that. A killed job is    *)
(*     not: Huey takes a message off the queue when it starts it.          *)
(*   - Not modelled: Reject and Unmatch. They change the name's status,    *)
(*     which the run's guarded write and the job both check.               *)
(***************************************************************************)
EXTENDS Naturals, Sequences

CONSTANTS
    NSongs,      \* the name's songs
    Workers,     \* {w1} is the AUD-R017 constraint; {w1, w2} breaks it
    Click,       \* "merge" or "link"
    RecheckJob,  \* FALSE = negative control: the click queues no job
    RunDies,     \* a run may be killed after the click
    JobDies      \* TRUE = negative control: the job may be killed (the accepted gap)

ASSUME Click \in {"merge", "link"}

VARIABLES
    reach,    \* the committed reach
    song,     \* the committed result of each song
    clicked,
    queue,    \* Huey's queue, one priority: first in, first out
    worker    \* what each worker is doing

vars == <<reach, song, clicked, queue, worker>>

Songs == 1..NSongs
Pending == [kind |-> "pending", on |-> 0]
Results == [kind : {"undecided", "auto"}, on : 0..1]
NotWritten == [kind |-> "none", on |-> 0]
NotRead == 2
Idle == [at |-> "idle", read |-> NotRead, buffer |-> [s \in Songs |-> NotWritten], todo |-> {}]

(* The song rows a run holds locked until it commits, by any worker but w. *)
HeldByOthers(w) ==
    {s \in Songs : \E v \in Workers \ {w} : worker[v].buffer[s] # NotWritten}
Held == {s \in Songs : \E v \in Workers : worker[v].buffer[s] # NotWritten}
Undecided == {s \in Songs : song[s].kind = "undecided"}
JobMessage == IF RecheckJob THEN <<"job">> ELSE <<>>

TypeOK ==
    /\ reach \in 0..1
    /\ song \in [Songs -> Results \cup {Pending}]
    /\ clicked \in BOOLEAN
    /\ queue \in Seq({"run", "job"})
    /\ worker \in [Workers -> [at : {"idle", "run", "job"}, read : 0..2,
                               buffer : [Songs -> Results \cup {NotWritten}],
                               todo : SUBSET Songs]]

Init ==
    /\ reach = 0
    /\ song = [s \in Songs |-> Pending]
    /\ clicked = FALSE
    /\ queue = <<"run">>
    /\ worker = [w \in Workers |-> Idle]

ClickMerge ==
    /\ Click = "merge" /\ ~clicked
    /\ reach' = 1 /\ clicked' = TRUE
    /\ queue' = queue \o JobMessage
    /\ UNCHANGED <<song, worker>>

ClickLink ==
    /\ Click = "link" /\ ~clicked
    /\ LET wanted == {s \in Songs : song[s].kind # "auto"}
       IN /\ wanted \cap Held = {}
          /\ song' = [s \in Songs |-> IF s \in wanted THEN Pending ELSE song[s]]
    /\ reach' = 1 /\ clicked' = TRUE
    /\ queue' = queue \o JobMessage \o <<"run">>
    /\ UNCHANGED worker

Take(w) ==
    /\ worker[w].at = "idle" /\ queue # <<>>
    /\ worker' = [worker EXCEPT ![w] =
           [Idle EXCEPT !.at = Head(queue),
                        !.todo = IF Head(queue) = "run"
                                 THEN {s \in Songs : song[s] = Pending} ELSE {}]]
    /\ queue' = Tail(queue)
    /\ UNCHANGED <<reach, song, clicked>>

ReadReach(w) ==
    /\ worker[w].at = "run" /\ worker[w].read = NotRead
    /\ worker' = [worker EXCEPT ![w].read = reach]
    /\ UNCHANGED <<reach, song, clicked, queue>>

(* The guarded write: a song no longer pending is skipped. It waits for another worker's row. *)
WriteNext(w) ==
    /\ worker[w].at = "run" /\ worker[w].read # NotRead /\ worker[w].todo # {}
    /\ LET s == CHOOSE x \in worker[w].todo : \A y \in worker[w].todo : x <= y
       IN /\ s \notin HeldByOthers(w)
          /\ IF song[s] # Pending
             THEN worker' = [worker EXCEPT ![w].todo = @ \ {s}]
             ELSE \E kind \in {"undecided", "auto"} :
                    worker' = [worker EXCEPT
                        ![w].todo = @ \ {s},
                        ![w].buffer[s] = [kind |-> kind, on |-> worker[w].read]]
    /\ UNCHANGED <<reach, song, clicked, queue>>

CommitRun(w) ==
    /\ worker[w].at = "run" /\ worker[w].read # NotRead /\ worker[w].todo = {}
    /\ song' = [s \in Songs |-> IF worker[w].buffer[s] # NotWritten
                                THEN worker[w].buffer[s] ELSE song[s]]
    /\ worker' = [worker EXCEPT ![w] = Idle]
    /\ UNCHANGED <<reach, clicked, queue>>

RunKilled(w) ==
    /\ RunDies /\ clicked /\ worker[w].at = "run"
    /\ worker' = [worker EXCEPT ![w] = Idle]
    /\ queue' = Append(queue, "run")
    /\ UNCHANGED <<reach, song, clicked>>

RunJob(w) ==
    /\ worker[w].at = "job"
    /\ Undecided \cap Held = {}
    /\ song' = [s \in Songs |-> IF s \in Undecided THEN Pending ELSE song[s]]
    /\ queue' = IF \E s \in Songs : song'[s] = Pending THEN Append(queue, "run") ELSE queue
    /\ worker' = [worker EXCEPT ![w] = Idle]
    /\ UNCHANGED <<reach, clicked>>

JobKilled(w) ==
    /\ JobDies /\ worker[w].at = "job"
    /\ worker' = [worker EXCEPT ![w] = Idle]
    /\ UNCHANGED <<reach, song, clicked, queue>>

AtRest == clicked /\ queue = <<>> /\ \A w \in Workers : worker[w].at = "idle"

(* So TLC's deadlock check finds only a state that is stuck before it is at rest. *)
StayAtRest == AtRest /\ UNCHANGED vars

Next ==
    \/ ClickMerge
    \/ ClickLink
    \/ \E w \in Workers :
          \/ Take(w) \/ ReadReach(w) \/ WriteNext(w) \/ CommitRun(w) \/ RunKilled(w)
          \/ RunJob(w) \/ JobKilled(w)
    \/ StayAtRest

Spec == Init /\ [][Next]_vars

(* Once the queue has drained, every song has an answer, and no undecided one was scored on the *)
(* old reach.                                                                                   *)
NoStaleSong ==
    AtRest => \A s \in Songs : song[s] # Pending /\ song[s] # [kind |-> "undecided", on |-> 0]

(* Not a property we want: it fails, which shows that the runs do reach a song scored on the old *)
(* reach. An automatic match made on it stays (AUD-R022 D2, AUD-R123).                           *)
NoOldAutoMatch == AtRest => \A s \in Songs : song[s] # [kind |-> "auto", on |-> 0]
===============================================================================
