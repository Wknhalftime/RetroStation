# RetroStation tune-in session: one Liquidsoap 2.4.5 process per listener (spec D6, D7).
# Three decks (A/B/C) are mixed with add(normalize=false). When the playing deck reaches
# its start-next point (source.on_position callback) the next prefetched item goes onto
# the next deck.
#
# Threads. The streaming thread owns every playback ref: the prefetch buffer, the seq
# counter, the decks, and the booted/starved/awaiting state. Only synchronous source
# callbacks read or write them, so pops and pushes never race (mutexify does not exist in
# 2.4.5). Worker threads (thread.run) do the blocking work, HTTP and request resolution,
# never on the streaming thread. A worker hands its result back by writing a ref that
# only it writes, then ringing the bell: a silent source whose on_metadata callback runs
# on the streaming thread. Rings carry no data and may merge, so the bell handler
# re-reads all state. No polling: a periodic thread.run froze the stream in the spike.
# One-shot timers only ring the bell.
#
# Env: SESSION_ID, HARBOR_PORT, BACKEND_URL (.../internal/stream/sessions/<id>),
#      SESSION_TOKEN, FILLER, INTRO_SFX (may be empty), INTRO_FADE_AT, NO_CLIENT_EXIT_S.
settings.log.stdout := true
settings.log.file := false
settings.log.level := 3
settings.harbor.bind_addrs := ["127.0.0.1"]
# The processing chain (R10-R17; on air since 2026-10-27, Lance): the chain the harness
# measured and the clipping guard passed, at the guarded preset's values (chain_params.liq is
# generated from scripts/processor_harness/presets/limiter/chain-r17.toml).
%include "chain_params.liq"
%include "chain.liq"

session_id = environment.get("SESSION_ID")
port = int_of_string(environment.get("HARBOR_PORT"))
base = environment.get("BACKEND_URL")
auth = [("X-Session-Token", environment.get("SESSION_TOKEN"))]
filler_file = environment.get("FILLER")
intro_sfx = environment.get(default="", "INTRO_SFX")
intro_fade_at =
  float_of_string(default=1., environment.get(default="1.0", "INTRO_FADE_AT"))
no_client_exit =
  float_of_string(default=15., environment.get(default="15.0", "NO_CLIENT_EXIT_S"))
# A push starts within 0.12 s (spike); one that has not started after this has failed.
play_check_s = 1.

def note(event, detail) =
  print("RS #{event} session=#{session_id} #{detail} t=#{time()}")
end

# ---- worker side: backend calls block, so they never run on the streaming thread ----
# http.post reports refused or failed calls as status codes (5xx), not as errors.
def post(route) =
  try
    resp = http.post(timeout=5., headers=auth, data="", "#{base}#{route}")
    if
      resp.status_code < 200 or resp.status_code >= 300
    then
      note("POST_FAILED", "route=#{route} code=#{resp.status_code}")
    end
  catch err do
    note("POST_FAILED", "route=#{route} err=#{err.kind} msg=#{string.quote(err.message)}")
  end
end

def post_in_background(route) =
  thread.run(fast=false, fun () -> post(route))
end

# ---- the bell: wakes the streaming thread from a worker or a one-shot timer ----
bell = blank(id="bell")
def ring() =
  bell.insert_metadata([("rs_bell", "1")])
end

# Set to the AGC's intro hold once the AGC exists (processing, below); a deck starting a song
# calls it. Liners and the sign-off clip carry no title, so they do not start a hold.
song_started = ref(fun () -> ())

# ---- decks and the intro queue (defined first: resolves check a file's content type) ----
def mkdeck(name) =
  q = request.queue(id="deck_#{name}")
  s = amplify(1., override="liq_amplify", q)
  s = fade.in(id="fi_#{name}", duration=0., track_sensitive=true, s)
  s = fade.out(id="fo_#{name}", duration=0., track_sensitive=true, s)
  (q, s)
end
let (qa, sa) = mkdeck("A")
let (qb, sb) = mkdeck("B")
let (qc, sc) = mkdeck("C")
queues = [qa, qb, qc]
names = ["A", "B", "C"]
sfx = request.queue(id="sfx")

# ---- EXPERIMENTAL DJ voice tracks: a queue of their own, laid over the music ----
voice = request.queue(id="voice")
voice_lead_s = 1.5  # FolderVoiceTracks.LEAD_S
# (item_seq, resolved voice request, seconds into its song), written by the one fetch in
# flight; 0 seconds is the usual lead-in.
voice_ready = ref([])
# (due time, item_seq, request): voices waiting for their song to be under way. Streaming
# thread only; a one-shot timer rings the bell when one falls due.
voice_due = ref([])

# ---- fetch worker: GET /items/<seq>; the same seq always returns the same item ----
# Outcomes: "item" (resolved), "skip" (unplayable, reported failed), "end" (410),
# "retry" (any other answer, or no answer).
def fetch_item(seq) =
  try
    resp = http.get(timeout=10., headers=auth, "#{base}/items/#{seq}")
    if
      resp.status_code == 410
    then
      note("END_OF_SCHEDULE", "seq=#{seq}")
      ("end", null)
    elsif
      resp.status_code != 200
    then
      note("ITEM_UNAVAILABLE", "seq=#{seq} code=#{resp.status_code}")
      ("retry", null)
    else
      let json.parse (item :
        {path: string, annotations: [(string * string)] as json.object}
      ) = resp
      ann =
        string.concat(
          separator=",",
          list.map(fun (kv) -> "#{fst(kv)}=#{string.quote(snd(kv))}", item.annotations)
        )
      r = request.create("annotate:#{ann}:#{item.path}")
      voice_path = list.assoc(default="", "dj_voice", item.annotations)
      if
        voice_path != ""
      then
        v = request.create(voice_path)
        if
          request.resolve(content_type=voice, v)
        then
          after =
            float_of_string(
              default=0., list.assoc(default="", "dj_voice_after", item.annotations)
            )
          voice_ready := [...voice_ready(), ("#{seq}", v, after)]
        else
          note("VOICE_UNAVAILABLE", "seq=#{seq}")
        end
      end
      # content_type: a plain resolve accepts a corrupt file, which then fails at playback.
      if
        request.resolve(content_type=qa, r)
      then
        note("FETCHED", "seq=#{seq}")
        ("item", r)
      else
        note("RESOLVE_FAILED", "seq=#{seq}")
        post_in_background("/items/#{seq}/failed")
        ("skip", null)
      end
    end
  catch err do
    note("FETCH_ERROR", "seq=#{seq} err=#{err.kind} msg=#{string.quote(err.message)}")
    ("retry", null)
  end
end

# Written only by the one fetch in flight: (ticket, seq, outcome, request).
fetch_result = ref((0, 0, "none", null))

def fetch_in_background(ticket, seq) =
  thread.run(
    fast=false,
    fun () ->
      begin
        let (outcome, r) = fetch_item(seq)
        fetch_result := (ticket, seq, outcome, r)
        ring()
      end
  )
end

# ---- intro worker: resolving reads the file, so it runs off the streaming thread ----
# Written only by the intro worker.
intro_pushed_at = ref(null)
intro_unavailable = ref(false)

def start_intro() =
  intro = request.create("annotate:liq_fade_out=\"1.5\":#{intro_sfx}")
  if
    request.resolve(content_type=sfx, intro)
  then
    sfx.push(intro)
    intro_pushed_at := time()
    note("INTRO", "file=#{intro_sfx}")
    # One-shot: if the intro has not handed over by then, it failed at play time.
    thread.run(delay=intro_fade_at + play_check_s, ring)
  else
    note("INTRO_UNAVAILABLE", "file=#{intro_sfx}")
    intro_unavailable := true
    ring()
  end
end

# ---- streaming-thread state: only synchronous callbacks below touch these ----
prefetched = ref([])  # up to 2 resolved (seq, request) pairs, oldest first
next_seq = ref(0)
ended = ref(false)
fetch_ticket = ref(0)  # fetches started; at most one is in flight
absorbed_ticket = ref(0)  # fetch results taken in
fetch_held = ref(false)  # the backend said "later": wait for a deck start or filler boundary
next_deck = ref(0)
booted = ref(false)
starved = ref(false)
awaiting = ref(null)  # (seq, pushed at, deck index, request) of a push not yet started
# When each deck's current track ends: its start plus liq_cue_out - liq_cue_in. A push
# only goes to a deck past that point, so the pushed item starts at once and the 1 s
# never-started check measures the item, not the track still playing ahead of it.
deck_free_at = [ref(0.), ref(0.), ref(0.)]
deck_wait_until = ref(0.)  # > 0: every deck was busy; push when the first frees up

# The deck the push waits on is taken even while idle.
def deck_is_free(k) =
  pushed = awaiting()
  taken =
    if
      null.defined(pushed)
    then
      let (_, _, awaited_deck, _) = null.get(pushed)
      awaited_deck == k
    else
      false
    end
  free_at = list.nth(deck_free_at, k)
  not taken and free_at() <= time()
end

# The next deck in A -> B -> C order that is free, or -1 if all three are busy.
def free_deck() =
  n = next_deck()
  list.find(default=-1, deck_is_free, [n, (n + 1) mod 3, (n + 2) mod 3])
end

def wait_for_a_free_deck(why) =
  free_at = list.fold(fun (soonest, deck_end) -> min(soonest, deck_end()), infinity, deck_free_at)
  deck_wait_until := free_at
  note("DECK_WAIT", "why=#{why} for=#{free_at - time()}")
  # One-shot: the bell handler pushes once the first deck frees up.
  thread.run(delay=max(0., free_at - time()) + 0.02, ring)
end

def push_next(why) =
  b = prefetched()
  i = free_deck()
  if
    list.is_empty(b)
  then
    deck_wait_until := 0.
    starved := true
    note("STARVED", "why=#{why}")
  elsif
    i < 0
  then
    starved := false
    wait_for_a_free_deck(why)
  else
    let (seq, r) = list.hd(b)
    prefetched := list.tl(b)
    next_deck := (i + 1) mod 3
    list.nth(queues, i).push(r)
    starved := false
    deck_wait_until := 0.
    awaiting := (seq, time(), i, r)
    note("PUSH", "deck=#{list.nth(names, i)} seq=#{seq} why=#{why}")
    # One-shot: if the item has not started by then, the bell handler fails it.
    thread.run(delay=play_check_s, ring)
  end
end

def push_when_a_deck_frees() =
  if
    deck_wait_until() > 0. and time() >= deck_wait_until()
  then
    push_next("deck_free")
  end
end

def boot(why) =
  if
    not booted()
  then
    booted := true
    push_next(why)
  end
end

def absorb_fetch_result() =
  let (ticket, seq, outcome, r) = fetch_result()
  if
    ticket > absorbed_ticket()
  then
    absorbed_ticket := ticket
    if
      outcome == "item"
    then
      prefetched := [...prefetched(), (seq, null.get(r))]
      next_seq := seq + 1
    elsif
      outcome == "skip"
    then
      next_seq := seq + 1
    elsif
      outcome == "end"
    then
      ended := true
    else
      fetch_held := true
    end
  end
end

def fetch_more() =
  if
    fetch_ticket() == absorbed_ticket()
  and
    not fetch_held()
  and
    not ended()
  and
    list.length(prefetched()) < 2
  then
    fetch_ticket := fetch_ticket() + 1
    fetch_in_background(fetch_ticket(), next_seq())
  end
end

# The first song starts INTRO_FADE_AT s into the intro (sfx on_position); without a
# playable intro it starts at once.
def boot_unless_intro_plays() =
  if
    not booted()
  then
    pushed_at = intro_pushed_at()
    if
      intro_sfx == ""
    then
      boot("boot")
    elsif
      intro_unavailable()
    then
      boot("intro_unavailable")
    elsif
      null.defined(pushed_at)
    and
      time() >= null.get(pushed_at) + intro_fade_at + play_check_s
    then
      note("INTRO_FAILED", "file=#{intro_sfx}")
      boot("intro_failed")
    end
  end
end

# A file that resolved at prefetch can still fail when its deck opens it (changed on
# disk): report it and play the next item instead.
def fail_push_that_never_started() =
  pushed = awaiting()
  if
    null.defined(pushed)
  then
    let (seq, pushed_at, i, r) = null.get(pushed)
    if
      time() >= pushed_at + play_check_s
    then
      awaiting := null
      list.nth(queues, i).remove(r)
      note("PLAY_FAILED", "seq=#{seq} deck=#{list.nth(names, i)}")
      post_in_background("/items/#{seq}/failed")
      push_next("play_failed")
    end
  end
end

# EXPERIMENTAL DJ: say the voices that were waiting for their song and have fallen due.
def say_due_voices() =
  now = time()
  list.iter(
    fun (entry) ->
      begin
        let (due, seq, v) = entry
        if
          now >= due
        then
          voice.push(v)
          note("VOICE", "seq=#{seq} why=late")
        end
      end,
    voice_due()
  )
  voice_due :=
    list.filter(
      fun (entry) ->
        begin
          let (due, _, _) = entry
          now < due
        end,
      voice_due()
    )
end

# The streaming thread's one decision point, run from every synchronous callback that
# may change what should happen next.
def settle() =
  say_due_voices()
  absorb_fetch_result()
  boot_unless_intro_plays()
  fail_push_that_never_started()
  push_when_a_deck_frees()
  if
    booted() and starved() and not list.is_empty(prefetched())
  then
    push_next("resume")
  end
  fetch_more()
end

# A deck start or a filler boundary lets a held fetch try the backend again.
def retry_fetch() =
  fetch_held := false
  settle()
end

bell.on_metadata(synchronous=true, fun (_) -> settle())

# How long a track that starts now keeps its deck busy.
def track_span(q, name, m) =
  if
    m["liq_cue_out"] == ""
  then
    note("METADATA_MISSING", "deck=#{name} seq=#{m['item_seq']} key=liq_cue_out")
    max(0., q.remaining())
  else
    float_of_string(default=0., m["liq_cue_out"]) -
      float_of_string(default=0., m["liq_cue_in"])
  end
end

# Push item_seq's leading voice track, once; nothing when it has none. A voice that waits
# for its song is left for say_later.
def say(seq, why) =
  list.iter(
    fun (entry) ->
      begin
        let (n, v, after) = entry
        if
          n == seq and after <= 0.
        then
          voice.push(v)
          note("VOICE", "seq=#{seq} why=#{why}")
        end
      end,
    voice_ready()
  )
  voice_ready :=
    list.filter(
      fun (entry) ->
        begin
          let (n, _, after) = entry
          n != seq or after > 0.
        end,
      voice_ready()
    )
end

# item_seq's song has just started: time its waiting voice, if it has one.
def say_later(seq) =
  list.iter(
    fun (entry) ->
      begin
        let (n, v, after) = entry
        if
          n == seq and after > 0.
        then
          voice_due := [...voice_due(), (time() + after, seq, v)]
          thread.run(delay=after + 0.02, ring)
        end
      end,
    voice_ready()
  )
  voice_ready :=
    list.filter(
      fun (entry) ->
        begin
          let (n, _, after) = entry
          n != seq or after <= 0.
        end,
      voice_ready()
    )
end

def wire(q, name, free_at) =
  sn_rem = ref(0.)
  fired = ref(false)
  def started(m) =
    seq = m["item_seq"]
    if
      m["sn_rem"] == ""
    then
      note("METADATA_MISSING", "deck=#{name} seq=#{seq} key=sn_rem")
    end
    sn_rem := float_of_string(default=0., m["sn_rem"])
    fired := false
    free_at := time() + track_span(q, name, m)
    pushed = awaiting()
    if
      null.defined(pushed)
    then
      let (awaited, _, _, _) = null.get(pushed)
      if seq == "" or seq == "#{awaited}" then awaiting := null end
    end
    note("STARTED", "deck=#{name} seq=#{seq}")
    say(seq, "start")  # only if the lead-in below did not already
    say_later(seq)
    if
      seq == ""
    then
      note("METADATA_MISSING", "deck=#{name} key=item_seq")
    else
      post_in_background("/items/#{seq}/started")
    end
  end
  # No late-start skip (D41): a failed push's remove() clears its deck's queue at once, and
  # decks are pulled before the bell in every streaming step, so a pushed item always starts
  # before any check can fail it. A track reaching on_track is never one already abandoned.
  q.on_track(
    synchronous=true,
    fun (m) ->
      begin
        started(m)
        hold_agc = song_started()
        if m["title"] != "" then hold_agc() end
        retry_fetch()
      end
  )
  # The lead-in: voice_lead_s before this deck hands over, talk for the next item.
  q.on_position(
    synchronous=true,
    remaining=true,
    allow_partial=false,
    position={sn_rem() + voice_lead_s},
    fun (_, _) ->
      if
        not fired() and not list.is_empty(prefetched())
      then
        let (next_item, _) = list.hd(prefetched())
        say("#{next_item}", "lead_#{name}")
      end
  )
  q.on_position(
    synchronous=true,
    remaining=true,
    allow_partial=true,
    position={sn_rem()},
    fun (_, _) ->
      if
        not fired()
      then
        fired := true
        # on_position reads position when the deck's next track begins, before on_track
        # sets the new sn_rem. A stale sn_rem at least as long as that track's span makes
        # the callback count as spent, so a short liner after a long segue never starts the
        # next item and the stream drops to filler. A zero position cannot be met early.
        sn_rem := 0.
        push_next("startnext_#{name}")
      end
  )
end
wire(qa, "A", list.nth(deck_free_at, 0))
wire(qb, "B", list.nth(deck_free_at, 1))
wire(qc, "C", list.nth(deck_free_at, 2))
music = add(id="decks", normalize=false, [sa, sb, sc])

# ---- intro layer: one SFX file; the first song starts INTRO_FADE_AT s into it ----
sfx_out = fade.out(id="fo_sfx", duration=0., track_sensitive=true, sfx)
sfx.on_position(
  synchronous=true,
  allow_partial=true,
  position={intro_fade_at},
  fun (_, _) -> boot("intro")
)
# The music dips to 0.35 (-9 dB) while a voice track talks, about 0.4 s each way at 50 frames
# a second. Not smooth_add: it broke starvation, end of schedule and slow-backend playout.
# override=null: the decks have applied liq_amplify already.
duck_gain = ref(1.)
def ducking() =
  target = if voice.is_ready() then 0.35 else 1. end
  duck_gain := duck_gain() + max(-0.033, min(0.033, target - duck_gain()))
  duck_gain()
end
ducked = amplify(id="duck", override=null, ducking, music)
layers = add(id="layers", normalize=false, [ducked, sfx_out, voice])

# Ends the stream at the end of the schedule; set once the output exists (below).
close_stream = ref(fun () -> shutdown())

# ---- starvation and end of schedule: the looping filler's track boundaries drive retries ----
filler = single(id="filler", filler_file)
filler.on_track(
  synchronous=true,
  fun (_) ->
    if
      ended() and list.is_empty(prefetched()) and not null.defined(awaiting())
    then
      note("SCHEDULE_DONE", "")
      end_stream = close_stream()
      end_stream()
    else
      retry_fetch()
    end
)
main = fallback(id="main_or_filler", track_sensitive=false, [layers, filler])
# The bell is silent and its metadata is dropped: it only has to be pulled every frame.
s = add(id="main_and_bell", normalize=false, [main, source.drop.metadata(bell)])
# The AGC must never see an item's gain: the decks have applied liq_amplify already. On
# 2.4.5 amplify()'s override defaults to "liq_amplify", so in an AGC that ends in amplify a
# track boundary carrying it would replace the AGC gain with the item gain (applied twice,
# AGC off: -28.5 LUFS instead of -16, measured with normalize fed a deck straight in).
# agc.liq passes override=null as well; add() hides deck boundaries today; this holds
# without either (test_session_liq_agc.py). Not settings.amplify.metadata := null: other
# operators rely on that default.
def drop_item_gain(m) =
  list.filter(fun (kv) -> fst(kv) != "liq_amplify", m)
end
s = metadata.map(id="no_item_gain", update=false, drop_item_gain, s)
# ---- processing: the R17 chain (the processor build brief, R8-R18) ----
# The DC blocker (R16); agc.liq at -18 LUFS with T3 timing and a 12 s intro hold (R10, R11):
# songs arrive at -18 LUFS (liq_amplify), so the AGC idles at 0 dB; the linear-phase five-band
# multiband (R6, R12-R14); makeup to R8's -14 LUFS; and alimiter, 4x oversampled, at -2.5 dBFS
# (R17), whose decoded MP3 stays under -1.0 dBTP in 95% of encoder states and under -0.3 dBTP
# in all (the clipping guard's record beside chain-r17.toml). The chain's graphs' output is
# fallible; mksafe plays silence if it ever stops. Its hold is the AGC's: called as each song
# starts (above), so a quiet intro is not lifted into the band's entrance.
processed = chain(s)
song_started := processed.hold
s = mksafe(processed)

o =
  output.harbor(
    %ffmpeg(format = "mp3", %audio(codec = "libmp3lame", b = "256k", ar = 44100)),
    port=port,
    mount="stream",
    s
  )

# The end of the schedule closes the listeners' connections before the process exits: a
# socket still open when it exits is reset (Windows), so the listener gets a connection
# reset instead of the end of the stream. Neither shutdown() nor o.stop() alone is enough on
# Liquidsoap 2.4.5. shutdown() tears down only one of the source groups when the ffmpeg
# limiter's graph is in the chain, sometimes not the harbor's. And the harbor's stop wakes
# each listener's writer with one broadcast, which a writer that has just found its buffer
# empty, and is not yet waiting, misses: it then waits forever and never closes its socket
# (harbor_output.ml, client_task and stop). Restarting the harbor and connecting to it once
# makes it broadcast again as it sends to that connection, which wakes such a writer: it
# sees it is done and closes. Measured on the end-of-schedule test under load (32 copies,
# 16 at a time): shutdown() reset 1 to 3 in 32; stopping first, 2 in 32; this, 1 in 192.
def wake_writers() =
  try
    ignore(http.get(timeout=1., "http://127.0.0.1:#{port}/stream"))
  catch _ do
    ()
  end
end
close_stream :=
  fun () ->
    begin
      o.stop()
      o.start()
      thread.run(wake_writers)
      thread.run(delay=1.5, shutdown)
    end

# Boot when the output starts: the listener connects within about 1 s of launch, and the
# harbor burst then carries the intro to it. A process nobody connects to is shut down
# after NO_CLIENT_EXIT_S (below).
o.on_start(
  synchronous=false,
  fun () -> if intro_sfx == "" then ring() else start_intro() end
)

clients = ref(0)
o.on_connect(
  synchronous=true,
  fun (_) ->
    begin
      clients := clients() + 1
      note("CLIENT_CONNECT", "n=#{clients()}")
    end
)
o.on_disconnect(
  synchronous=true,
  fun (_) ->
    begin
      clients := clients() - 1
      note("CLIENT_DISCONNECT", "n=#{clients()}")
      if clients() <= 0 then shutdown() end
    end
)

# One-shot (not polling): a process nobody ever connects to must not live forever.
thread.run(
  delay=no_client_exit,
  fun () ->
    if
      clients() == 0
    then
      note("NO_CLIENT_EXIT", "")
      shutdown()
    end
)
