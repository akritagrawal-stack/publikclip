# Invariants: stop and delete

Rules for what stops a run and what deletes files, what a run waits for, and what it makes of its input. Each rule has an id; its property test carries the id.

## Words

- `H`: the publikclip home (`PUBLIKCLIP_HOME`, else `~/.publikclip`). `J = H/jobs`.
- `sub(d)`: every path at or below folder `d`, without following links.
- `R(t)`: the pipelines the app started that still run at time `t`. For `r` in `R(t)`:
  `job(r)` is a job id or none, `run(r)` is true for a run or a resume (not for a clip edit or a
  download), `P(r)` is `r` with every process it started. The short commands that answer one question of the page
  (`run_cli_json`) are not in `R`.
- `F(t)`: the files on disk at time `t`.
- For a call `c`: `t0(c)` its start, `t1(c)` its return.
- `S`: the pipeline steps in order. `ck(j, s)`: step `s` of job `j` has a current checkpoint.

## Stop

- **STOP-1 (all of it).** `cancel_run` returns Ok ⇒ ∀ r ∈ R(t0), run(r): ∀ t ≥ t1: P(r) has no live process.
- **STOP-2 (nothing else).** ∀ r ∈ R(t0), ¬run(r): `cancel_run` sends no signal to P(r).
- **STOP-3 (at once).** Let `a` be the return of `run_job` or `resume_job` that started `r`. ∀ t0 ≥ a: r ∈ R(t0) or
  `r` has ended. There is no moment after the start at which a cancel misses the run.
- **STOP-4 (no false alarm).** r was stopped by the person ⇒ no `exited` event for r.
- **STOP-5 (keeps the work).** Let `K(t) = {(j, s) : ck(j, s) at t}`. For a cancel: K(t0) ⊆ K(t1), and a resume of `j`
  with the same settings runs no step `s` with ck(j, s) whose files are in place.
- **STOP-6 (bounded).** t1 − t0 ≤ 12 s plus the time the system's own kill command takes; past that the call returns an error and the page keeps showing the run.
- **STOP-7 (setup too).** A stop during the first-run install ⇒ after the next run's install step every installed
  package has every file its RECORD lists.
- **STOP-8 (quit).** Let `e` be the end of the app, by any way but a kill or a crash. ∀ r ∈ R(e): P(r) has no live
  process after e. If R ≠ ∅, the close button, the menu, Cmd-Q and the Dock first ask, and they
  end the app only after the answer Quit. (The updater's restart has its own question, which says that
  a running cut stops. On Windows its installer ends the app with no Exit event, so the updater stops R before
  the installer starts, and does not start it when that fails.)
- **STOP-9 (whose event).** While a run works, the page changes what it shows of the run only on an event of that run,
  not on one of any r with ¬run(r).

## Whole files

- **FILE-1.** Let `W` be the files a later step or run trusts because they exist: `media_cfr.mp4`, `audio16k.wav`,
  `audio32k.wav`, `transcript.json`, `diar_embeddings.npy`, `clips/clip_NN.mp4`, `clips-2/clip_NN.mp4`, `bin/ffmpeg`,
  `bin/ffprobe`. ∀ w ∈ W, for a stop at any time t: w ∉ F(t), or w holds the complete output of one finished write.
- **FILE-2.** A restyle or clip edit stopped at any time t: every clip file in F(t0) is in F(t) and is whole (the old or
  the new version). The same when ffmpeg fails, or ends more than 1.5 s too early and says all is well.
- **FILE-3.** A download stopped at any time t does not break a later run: the next run takes `bin/ffmpeg` for ours only
  with `bin/ffprobe` beside it and downloads what is missing, and the next try of a model download ends whole.

- **FILE-4 (old or new, never both).** Let `C(t)` be the render checkpoint of a session at t with the bytes of every
  clip and camera file it names. A restyle or camera change stopped at any time t: C(t) = C(t0), or C(t) is the complete
  new set. And the render step says "cached" ⇒ every clip that C names was made with the caption style and the camera
  settings of the run. (The two clip folders take turns: a restyle fills the one that the checkpoint does not name. The
  one it leaves stays until the next restyle or the delete. `camera.json` may already hold the next camera; the page
  and the clip edit read the style and the camera of the clips from `render.json`.)
- **FILE-5 (older sessions).** Let j be a session whose `render.json` names no camera (made before 0.2.15) and is not
  older than its `camera.json`. A camera change of j that is stopped at any time t: a clip edit of j after t that does
  not ask for a camera or new bounds uses the camera path that `camera.json` named at t0, and the clip editor shows that one.
- **FILE-6 (no silent loss).** A clip edit whose ffmpeg says all is well but whose file has no picture or no sound
  returns an error, and the clip on disk keeps its bytes.

## Delete

- **DEL-1 (which folder).** `delete_job(x)` may delete only if `x` is one plain name (no separator, not empty, not `.`
  or `..`) and `J/x` is a real folder, not a link. Otherwise it returns an error and F(t1) = F(t0).
- **DEL-2 (only that folder).** F(t0) \ F(t1) ⊆ sub(J/x). So a source video v ∉ sub(J/x), an export in Downloads, the
  models and every other job stay, also when a link inside J/x points at them.
- **DEL-3 (all of it).** `delete_job(x)` returns Ok ⇒ F(t1) ∩ sub(J/x) = ∅, and ∀ r ∈ R(t0), job(r) = x: P(r) has no live process.
- **DEL-4 (order).** Every process of a pipeline with job(r) = x has ended before the first file of J/x is deleted.
- **DEL-5 (ask first).** The page calls `delete_job(x)` only after the person answered Delete to a question that names
  the session and says that finished clips in it go too. Keep, or closing the question, changes nothing.

## Waits

- **WAIT-1.** For every download in TRANSCRIBE, also one that a library starts by itself: a connection that delivers no
  byte ends in an error or a retry within 60 s, and the number of retries is finite. So no download waits for ever.
  In every other step of a run, a connection of a Python library that names no limit of its own (or names one for
  connecting and none for reading, or the other way round) has the same 60 s
  (`compat.limit_waits`).
- **WAIT-2.** In TRANSCRIBE the shown fraction never falls: transcribing is in [0, 0.7], aligning in [0.7, 0.99], and
  only the finished step shows 1. A download shows its megabytes and no fraction (−1).
- **WAIT-3.** For each question q that a step of the run asks the internet, let b(q) be the time of the last byte that came.
  If no byte comes in (b(q), b(q) + 5 min], a line on the page ends in an error or in a next try before b(q) + 5 min, and
  the number of tries of q is finite.
- **WAIT-4 (a video link).** Let a(t) be the last arrival before t: a file of the download has more bytes than at its
  last report, or a step of reading the link began with no failed request before it. Retry and warning lines are no
  arrivals. yt-dlp is stopped, with every process it started, when t − a(t) ≥ 60 s and a request found the connection
  dead since a(t), or when t − a(t) ≥ 120 s in any case. The run then ends "the connection stopped", starts no second
  try or update by itself, and the .part files stay for Try again. While arrivals are less than 60 s apart, no clock
  stops it (at 16 KiB a report, that is every download of at least 16 KiB a minute). One request with no byte for 20 s
  is asked again after 3 s, at most 30 times for a file, so a connection that returns in time is used by itself.
  While yt-dlp joins files on this computer the limit is 1 h.
- **KEEP-1.** Let the transcription of a session be finished at time t. For every later end of the run (an error, a
  cancel, a kill), the next run of the session starts no speech engine: it aligns the words of `transcript.json`.
  (Not when `PUBLIKCLIP_ASR_MODEL` then names another model.)

- **WAIT-5 (first install).** While the packages install, the page shows the megabytes that arrived of the megabytes
  announced so far and the name of the package, then that they are being put in place. The fraction is in [0, 1] or −1
  and never falls, also when a new, larger package is announced. Before the first step of any run the page shows what
  is loading and the time since the run began, and a step with no fraction shows the time since it last said something
  new.

## Input

- **INPUT-1 (what was typed).** Let s be the typed text without the spaces around it. s is an address when it begins
  with `http://` or `https://` (any case), or when it is no file on this computer and is a host name followed by a path,
  or begins with `www.`; such an address without a scheme is used with `https://`. Every other s is a file path.
- **INPUT-2 (a video that cannot be read).** A video (a file, or what an address gave) that ffmpeg cannot open, or that
  has no picture, ends INGEST with "This video file cannot be read", not as a fault of publikclip. A downloaded one is
  deleted, so Try again downloads it anew; the person's own file is never touched. An error of the disk or of memory
  stays that error.

## Names

- **NAME-1.** The name of a session is its video's title; else the file's name without folders and extension; else the
  address without scheme and `www.`. The title is stored in `job.json` as soon as it is known. The id is never shown
  as the name. The reason of a failed session is shown whole.

## Asking and ending

- **SIGNIN-1.** While the gate waits for a sign-in, let t be the time since that screen (or the last press of Sign in)
  and p(t) the pause before the balance is asked again: p(t) = 3 s for t < 60 s, 10 s for t < 300 s, else 30 s. After
  600 s nothing is asked until the person presses the button.
- **END-1.** Let e be the end of the app, by any way but a kill or a crash. No `curl` that the app started lives after
  e, and none starts after the end began. (The pipelines: STOP-8.)

The job's row in `db.sqlite3` is bookkeeping and stays after a delete; the app reads only the folders.
