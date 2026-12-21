# Client turns: the contract between the Client and Main

**Status: implemented (Main side: endpoints, token registry, turn lock; Client side: `ClientTurn`). Decisions taken 2026-11-30. Not yet tried on the hardware.**

The Client (Pi Zero) is an extension of Main (Pi 5): one chatbot session, one memory, the same lists and reminders. The
Client captures a **turn** (the user speaks, the Client sends the audio), Main transcribes it with its own
FasterWhisperStream, asks the shared chatbot, and returns the answer. The Client shows it and says it.

This document defines the *turn*: who owns the microphone pipeline of Main, the endpoints, and the rules when it is busy.
The `server` execution mode (`/transcribe`, `/ask_chatbot`, `/synthesize`) is not touched: the endpoints below are added
in the `public` mode only.

## 1. The turn lock and the hold time

Main has one speech-to-text pipeline. It can serve one owner at a time. The **turn lock** covers only the *active* part of
an interaction: audio coming in, transcribing, thinking, speaking, announcing.

| Owner | What it is |
|---|---|
| `NONE` | Nobody has the pipeline. Main may listen to its own microphone for the trigger words (ambient). |
| `LOCAL` | A local interaction is active: the user speaks to Main, Main thinks, speaks or announces reminders. |
| `REMOTE(client_id, turn_id)` | A Client turn is active. |

Rules:

1. **Main has priority over its active interactions.** A remote turn cannot start while the owner is `LOCAL`.
2. **Speech going on right now is also `LOCAL`.** If Main's VAD detects speech at this moment, the remote turn is refused
   with `local_speech` (and a retry hint).
3. **A remote turn preempts the ambient listening.** If none of the above applies, the audio that Main may be
   transcribing is only ambient: it is discarded (`SttMarker.RESET`) and Main's microphone is muted for the whole turn.
4. **One remote turn at a time.** Another client gets `busy` with the reason `another_client`.
5. **The turn has a lease.** It expires if the Client sends nothing for `remote.turn_lease_seconds` (the Client died, the
   Wi-Fi went away). Expiring is a cancel: the pipeline is reset and the lock released.
6. **It always ends** the same way: cancelled, expired, or answered. When it ends, **Main goes idle**: the same as
   `_go_idle_now()` does after a local conversation (idle mode on, the hold time expired). Its microphone stays open for the
   trigger words, except when only the wake up button is wanted, then it stays muted. There is no hold time for Main after
   a remote turn: the use case is to interact with Main *or* with the Client, not both. A mixed use is an edge case.
7. While the turn lasts, Main shows the status line **"📡 Remote use via Client"** (and a closing one when it ends).

### The hold time is not a lock

After an answer, the device that had the turn runs its own **hold time** (the window in which the user can go on). It
is local state, not a lock: nothing is exclusive while it counts. Because both devices share the chatbot session, it
does not matter which one had the previous turn:

- a remote turn that starts while Main counts its hold time ends Main's listening phase and takes the pipeline;
- a local interaction that starts while the Client counts its hold time just takes the pipeline; the Client's countdown
  ends by itself, and its next press finds the lock free again.

On the Client the hold time has one effect for now: **the screen stays on until it ends, and then goes idle**. A button
press inside the window is a normal new turn (the button is already the explicit trigger). Hands-free continuation needs
pause detection on the Zero and comes later.

### What counts as `LOCAL`

Any of these: the chatbot is busy, the speaker is busy, an announcement is on, Main is closing, or the nightly memory
consolidation is running (it uses the chatbot). And speech going on right now (rule 2).

### The reasons of a busy

A refused turn answers HTTP 409 with `{"status": "busy", "reason": "...", "retry_after_seconds": n}`. The reasons are the
vocabulary of the Client's display and voice:

| Reason | Meaning |
|---|---|
| `local_speech` | Somebody is speaking to Main right now. |
| `chatbot_busy` | Main is waiting for the chatbot. |
| `speaking` | Main is speaking. |
| `announcing` | Main is announcing reminders. |
| `consolidating` | The nightly memory consolidation runs. |
| `another_client` | Another client has the turn. |
| `closing` | Main is shutting down. |

## 2. The endpoints

All of them are JSON. Every `/turn/*` call, and `/synthesize` in the `public` mode, **requires a token** (see section 6):
`Authorization: Bearer <token>`. `/status` stays open (the Client uses it to know that Main is alive). A missing or wrong
token is a 401 and Main does nothing else.

### `POST /turn/start`

```json
{"kind": "voice"}
```

Granted (200):

```json
{"status": "ok", "turn_id": "t_20261130_101530_ab12", "audio": {"format": "pcm_s16le", "sample_rate": 16000,
 "channels": 1, "chunk_bytes": 4000}, "lease_seconds": 20}
```

Refused (409): the busy answer above. `kind` is `voice` for now (the door for others: `text`). Who the client is comes
from its token, not from the body.

Main, when granting: takes the lock, resets the STT context, mutes the local microphone, shows the status line, and puts
`SttMarker.START` in the STT capture queue.

### `POST /turn/{turn_id}/audio`

```json
{"seq": 17, "data_b64": "..."}
```

One chunk of audio, in the format of the grant. `seq` starts at 0 and grows by 1: a repeated `seq` is ignored (the
Client may retry), a gap is an error (`turn_gap`) and the turn is cancelled. Each call renews the lease. The chunk goes
to the STT queue as it arrives (on-the-go streaming: the transcription runs while the user speaks). Response: `{"status":
"ok", "partial": "..."}`. The partial is optional and for the Client's screen only.

### `POST /turn/{turn_id}/end`

```json
{"last_seq": 41}
```

The user finished: Main puts the end marker (`None`) in the queue. The call returns when the final transcription is known
(or the timeout `speech-to-text.transcription_timeout` passes):

```json
{"status": "ok", "transcription": "what time is it", "language": "en"}
```

An empty transcription is `{"status": "empty"}`, and the lock is released.

### `GET /turn/{turn_id}/answer`

Long poll: it returns once the shared chatbot answered (timeout configurable). Main asks the chatbot with the
transcription, **without** its local effects (no local thinking effect, no local speech):

```json
{"status": "ok", "text": "It is ten thirty.", "emotion": "neutral",
 "function_calls": [{"name": "show_time", "arguments": {}}], "end_of_conversation": false}
```

`function_calls` are what the Client's Reactions have to react on (see "Tools"). Releasing the lock happens here, when
this response is delivered (or the Client cancels / the lease expires).

#### Tools that run on the device (`tool_call`)

A Client may offer tools that the chatbot can use on it (battery, volume, a GPS...). Main only asks for the ones the Client
declared; everything is started by the Client (the Zero has no open port), so the call goes in the reply of `answer`:

- `POST /turn/start` takes an optional `"tools": ["get_battery_level", ...]` (a list of names: letters, digits, `_`, up to
  64 names). The reply has `"tools": [...]` with the names that Main accepted. A `tools` that is not a list is a 400.
- While the chatbot works, `answer` can return, instead of the answer, one call for the device:

  ```json
  {"status": "tool_call", "call_id": "c1", "name": "get_battery_level", "args": {}}
  ```

- The Client runs it and sends the result; the reply to this call is the next event of the same kind (another
  `tool_call`, or the final answer with `"status": "ok"`):

  ```
  POST /turn/{turn_id}/tool_result
  {"call_id": "c1", "ok": true, "result": 80}
  {"call_id": "c1", "ok": false, "error": "no sensor"}
  ```

  `result` is any JSON value; a failure of the device is told to the chatbot as an error, the turn goes on.

Rules: the turn stays alive while it waits (every `answer` and `tool_result` renews the lease). An `answer` asked again
while a call is pending gets the same call (same `call_id`); a `tool_result` sent again gets the same reply (the answer,
if the turn is over). A result that comes when Main no longer waits for it (the call timed out) is dropped and the Client
just goes on with the reply. Main waits `remote.tool_timeout_seconds` (8) for each call; no answer, a cancelled or
expired turn, or a result too big (`remote.tool_result_max_chars`, 2000) reach the chatbot as an error text, never
as an exception, so the chatbot is never left hanging. The time of the tools counts in the total `answer_timeout`. A Client
that declared nothing is never asked: the tool answers "not available from this device". The Client must only run the
names it offers.

On the Client (`ClientToolHost`, `client.tools` in `microservice.yaml`, empty by default): it offers the names of its allowlist
that exist among its tools (the same Command classes as Main, with the Client's own monitors, so what they read or change is
the Client). It refuses any other name (`not_offered`), arguments that do not fit the signature (`bad_arguments`), a tool that
takes longer than `client.tool_timeout_seconds` (`timeout`, keep it under Main's wait) or a result that is not JSON or too big;
a tool that raises is `failed`. Nothing here raises: the result is always sent. `ClientTurn` loops on `tool_call` (at most 12
per turn) until the answer, and a cancel of the user stops the loop. A call that comes twice is run once. The reactions of the
answer on the Client skip the calls of tools that did not run on it: the blocked ones, and the device tools that it does not
offer; the device tools that it offers (shutdown, reboot...) react on it.

### `POST /turn/{turn_id}/cancel`

Always allowed, always idempotent. Resets the STT context, releases the lock.

### Repeated calls (a client on a poor network)

A call whose reply was lost is sent again by the Client, so every call of a turn gives the same reply to the same request:

- `audio`: a repeated `seq` is a duplicate, answered `ok`.
- `end`: the same `last_seq` again joins the wait for the transcription (the end marker goes to the queue once), or gets the
  stored transcription. A different `last_seq` is another request (`wrong_phase`). If the turn ended with nothing (`empty`),
  the same `end` gets `empty` again.
- `answer`: asked again while the chatbot works, it waits for the same task (the chatbot is asked once); asked again after
  the turn gave the answer, it gets that answer.
- `cancel`: always.

Only the empty `end` and the `answer` of a turn that is over are kept, for `reply_retention_seconds` (60) and for up to 8
turns, and only for the client that owned the turn. A failed or cancelled turn is just unknown afterwards.

The Client repeats only when the transport fails (timeout, no connection), waiting 0.5, 1, 2, 2... seconds within
`client.retry_budget_seconds` (8; `cancel`: 3). `start` is never repeated.

### `POST /synthesize` (already exists)

The second call: the Client sends the text of the answer and gets its audio, and plays it. The Zero cannot run the voice
model, so this stays on Main. It is not part of the lock: it may run after the turn was released.

`GET /turn/{id}/answer` takes the place of `/ask_chatbot` for the Client: it belongs to a turn (lock, lease, no local
effects). `/ask_chatbot` stays as it is for the `server` mode.

### `GET /status` (already exists)

Gets a `turn` block: `{"owner": "NONE|LOCAL|REMOTE", "client_id": ..., "busy_reason": ...}`, so the Client can show
the reason before trying. It does not need a token, so the block carries no more than that.

## 3. The flow

```
Client                                   Main
  | POST /turn/start ------------------> lock? mute mic, RESET, START marker, status line
  | <------------------ 200 turn_id
  | POST /turn/t/audio  (x N) ---------> queue.put(chunk)  -- STT works while the user speaks
  | POST /turn/t/end ------------------> queue.put(None)
  | <------------------ transcription
  | GET  /turn/t/answer ---------------> chatbot (shared session), tools run in Main
  | <------------------ text, emotion, function_calls
  | POST /synthesize ------------------> Piper
  | <------------------ audio              (lock was released with the answer)
```

On the Client the trigger button is push to talk: **press** = `start` and start sending; **release** = `end`.
(Later: end by a long pause, with the same endpoints.) A release that comes while the turn is still being asked is
remembered, so a quick tap ends the audio as soon as it starts.

The press means what the turn is doing (`pitxu/lib/core/client_turn.py`):

| State | Press |
|---|---|
| idle, or the hold time after an answer | a new turn |
| asking Main for the turn, or the user speaks | ignored (a bounce); the release ends the audio, Main transcribes |
| Main transcribes or the chatbot thinks | cancels the turn: `cancel` goes to Main at once, no answer, no error |
| the answer is spoken | skips the speech, as the button of Main does |

How it goes: the button and the audio callbacks never block (they note the press, or queue audio); one worker thread per turn
does the calls to Main in order. The audio waits in a queue of `client.audio_queue_seconds`: if the network is so slow that
it fills, the turn is cancelled ("the network is too slow"). When audio waits (a slow call), the backlog goes in one bigger
chunk under one `seq` (up to `client.audio_batch_seconds`, in whole chunks of the size Main asked), so every slow round trip
clears more; with nothing waiting a chunk goes alone, as always. A repeated `seq` carries the same bytes. After the release the audio goes on for
`client.end_tail_seconds` so the end of the sentence is not cut. Any failure after `start` gives the turn back to Main with
`cancel`, and a closing Client cancels the turn in course; the lease of Main covers a Client that dies.

By voice (`ClientTurn.speech_started` / `speech_ended`, called by the listener instead of the button): the turn is asked at the
first word and the audio is kept from that moment, so a slow or failing `start` loses nothing until the queue is full (then
`network_slow`). The silence that ends the speech is the tail, so `end_tail_seconds` does not apply, and the button pin is not
read; `max_turn_seconds` still limits the audio. If the speech ends while the turn is still not granted (the link is down) the turn
is asked again for `client.speech_retry_seconds` more, as a last try, before the error. A press while speaking or thinking cancels the turn. If Main hears nothing
(`empty`) it is not an error: `turn_empty` and the turn ends quietly (`empty`), and the Client goes on listening.

**Listening by voice** (`client.listening: vad`, default `ptt`). The listener (`ClientListener`) is what calls `speech_started` and
`speech_ended`. The trigger button only wakes the Client up: it opens a listening window (the hold time, with the microphone
open), as Main does after an answer and after the greeting. In it the VAD decides when the user starts and stops
speaking; the button skips the listening (the Client goes idle). The window closes (microphone stream stopped) when the speech
ends, while Main thinks and while the Client speaks, so it does not hear itself; it opens again after the answer, and after
an `empty` turn without starting the hold time again: the countdown stays where it was (the closed microphone time is not the
user's to lose), and only after `client.max_empty_turns` empties in a row (3) does the time of the turn count, so a noisy room
does not keep the Client awake for ever. After a failure or a cancel the Client does not listen: the button wakes it up again. Threads: the microphone callback only
queues the block (`ClientListener.feed`, it never blocks, as a late callback makes sounddevice drop audio); one worker thread
(`ClientVAD`) cuts it, feeds the VAD and calls back; the callbacks only queue or note (`ClientTurn` works in its own thread).
The speaker flag is asked for every block and `client.echo_guard_seconds` is ignored after it. The VAD settings are those of Main
(`speech-to-text.vad.*`) unless `client.vad.*` is set. The logs say, per speech, its peak level and the threshold, and per
window the loudest silence: that is what to tune with. The VAD adapts its threshold to the room (it drops to just above the
silence, ~0.03), so a quiet sound can start a "speech" that Main then finds `empty`. `client.vad.min_peak_level` stops that
before the network: the speech is held in the listener until it gets that loud (its audio and pre-buffer are kept and
told at that moment, nothing is lost), and a sound that ends, or lasts 4 seconds, below it is dropped ("Noise ignored").
It is off by default (0): a quiet speaker would be dropped too, so set it between the peaks of the noises and of the
speech in the logs.

The answer is reacted to as in Main (`Reactions.react_on_answer`, the emotion animation) and said with `deliver_outcome`.
The calls of the tools that Main did not run for a Client (`remote.blocked_tools`) are dropped from the reactions. A text with
the exit words closes the Client and does not go to the chatbot (the turn is cancelled). The hold time on the Client is
the screen on after the answer for `hold time`, then idle; the end of the conversation (tool) goes idle at once. The Client has
no reminders of its own: they live in Main. Main announces them, and the Client announces them too after it (it asks
`GET /announcements` when the `/status` that it already asks every minute says that some wait, and confirms with `POST /announcements/<id>/done`, both with its token):
see [reminders.md](reminders.md#on-the-client-the-zero).

## 4. Inside Main

- **`TurnLock`**: a small class, no hardware: `try_acquire(client_id)` → granted or the busy reason, `release(turn_id)`,
  `touch(turn_id)` (the lease), `expired()`, `owner`. Tested on its own.
- **Where the audio goes**: the FasterWhisperStream already has one entry queue with `START`, chunks, `None`, `RESET`.
  A remote turn writes in the same queue. While a remote turn lasts, the local `CaptureHandler` does not write (the
  microphone is muted).
- **Where the transcription goes**: the two callbacks of the stream (`finished`, `empty`) go through a *router* in Main:
  if the owner is `REMOTE`, the transcription resolves the turn's future; if not, the local flow as today.
- **The shared chatbot**: `ask_async` is the same call. What changes is what surrounds it: for a remote turn, Main does
  not show thinking on its displays, does not speak, and does not give itself a hold time. It does keep the
  conversation history and the memory summary as they are.
- **The Flask thread**: the endpoints run in the Server's thread and talk to the Main's event loop with
  `run_coroutine_threadsafe`, the way the rest of Main already does with callbacks.

## 5. Tools

Today the Client also reacts to tool calls (animations, language change, ending the conversation, shutdown). With a shared
session the tools run in Main, and the Client only receives `function_calls`. Two kinds:

- **Information tools** (lists, reminders, memory, search, maps): they run in Main, their result goes in the answer. No
  difference between a local and a remote turn.
- **Device tools** (volume and mute of the speaker and the microphone, shutdown, reboot, the screen, the language of the
  *device*): they act on a device. The SDK runs the tools by itself when the model asks for them, so they are blocked
  where they are registered (`ChatbotSessionManager.initialize_tooling`): the ones in `remote.blocked_tools` are wrapped
  (same name, signature and description for the model) and, while a Client has the turn, they do not run and answer
  "Error: this action is not available from this device." The wrapper asks Main every time, so it works with the tools
  registered before the turn. Without the key a default list is used (the same one as in `config/main.yaml.dist`); an
  empty list blocks nothing. The callbacks of the screen are not affected: in a remote turn they do not run anyway. The
  Client reacts on its own subset of `function_calls` (animations, end of conversation). The rest is for a later step,
  once the Client has its own tools (GPS, temperature...).
- **Device tools run on the device with the turn** (`remote.device_tools`, empty by default): `ChatbotSessionManager._place_tool`
  wraps them with `route_tool` (same name, signature and description for the model). In a turn of Main they run on Main as
  always; in a turn of a Client they are sent to the Client through the broker (see "Tools that run on the device"), or, if
  the Client does not offer them, the chatbot is told they are not available. A name goes in `device_tools` or in
  `blocked_tools`, not in both (`device_tools` wins). The Gemini SDK is not involved: the wrapper is a plain function.

### Which device the model thinks it is on

When the turns of the clients are available, Main puts a line at the start of the question (plain text, no provider
involved): `(System note, not said by the user: the user is now speaking through the separate device "zero-1", not the main
one...)`, or the same for the main device. It is in parentheses on purpose: with square brackets the model copied the look
of the line and answered with `[content: ...]` tags. It is added only when the device is not the one that the model was told about last (so a conversation costs
it once), again after the end of a conversation (new session), and not when the question failed. `remote.device_context:
false` switches it off; without the turns of clients nothing is added.

The device is called by its id unless the Client sets a name: `client.name` (microservice.yaml, optional) goes in `POST
/turn/start` as `"name"`. Main keeps the last one of each client (`RemoteTurnController.name_of`) and cleans it (it ends up in
the text that the model reads: plain printable characters, no quotes nor brackets, single spaces, 40 characters at most). A
`name` that is not a text is a 400. A changed name is told to the model again at its next question. The id is untouched:
tokens, logs and the registry still use it.

### The language

The language belongs to Main (its speech-to-text, its voice, its chatbot). The clients have no models: they follow it.

- `POST /turn/start` and the final `answer` carry `"language"`: the language of Main (omitted if the host does not say it). The
  Client compares it with its own (`ClientTurn._report_language` → `turn_language` of the application): if it differs and is
  supported, it takes it: its parameters, the ones of its Interaction and Reactions, its state (so a restart keeps it) and the
  sentences it says by itself (greeting, goodbye, exit and trigger words, power notices). They are spoken with Main's voice, so
  they have to be in Main's language.
- `change_system_language` runs on Main also in the turn of a Client (it is not a device tool and not blocked). The Client
  never reacts to it (`ChatbotSessionManager.MAIN_TOOLS_WITHOUT_CLIENT_REACTION`): the reaction would restart the Client.
- Main applies it itself: when the last tool call of the answer is a supported new language, Main saves it and restarts, but
  not at once: the Client still needs the audio of the answer from `/synthesize`. It waits at least 3 s after the answer, while a
  turn is active, the speaker is busy or audio was generated in the last 3 s, and never more than 30 s
  (`Main.LANGUAGE_RESTART_*`).
- The answer of such a turn adds `"restarting": true` and `"running_since"` (the start timestamp of this Main process), and its
  text is the fixed notice (Main's voice is still the old language). The Client says it and, at the end of the turn, does **not**
  open the listening window: it shows `animations.restarting` (default `gear`) and polls `GET /status` (every
  `client.restart_poll_seconds`, one call at a time) until `app.running_since` differs from the one of the answer and
  `app.ready` is true (Main sets it when its initialisation is done). Failures meanwhile are expected and not counted by the
  connection health. Then it takes `parameters.language`, removes the animation, says the greeting in the new language and opens
  the listening window. Gives up after `client.restart_wait_seconds` (the connection error) or when the button is pressed (idle).
- A turn of Main itself is as it was: the reaction says a notice (`language.power_notice.language`), closes and restarts.

## 6. Security: tokens per client

Every Client has its own token. Main keeps the list of allowed clients, and checks the token of every `/turn/*` and
`/synthesize` call. No registration protocol: one command on Main.

- **The registry**: `storage/clients.yaml` (not in git). For each client: its id, the **hash** of its token (SHA-256: the
  token is long and random, so a plain hash is enough), when it was created and when it was last used. The token itself is
  never stored in Main.
- **The check**: the token of the request is hashed and compared in constant time (`hmac.compare_digest`). It identifies
  the client: the id of a turn always comes from the registry. The file is read when it changes, so adding or revoking a
  client does not need a restart.
- **The command** (`bin/pitxu`, with the same pattern as the other utilities):

  ```
  bin/pitxu generate_token <client_id>   # creates the token, shows it ONCE on the screen, and registers it
  bin/pitxu clients                      # lists the allowed clients and when they were last used
  bin/pitxu revoke_token <client_id>     # removes it
  ```

  `generate_token` on an existing id replaces its token (rotation). It prints the two lines to copy into the `.env` of the
  Client:

  ```
  PITXU_CLIENT_ID=pitxu-zero-1
  PITXU_SERVER_TOKEN=<the token>
  ```
- **Mandatory**: with no registered client, `/turn/*` and `/synthesize` answer 401 to everybody. The Client reads its
  two values from its `.env`; without them it tells so on its screen instead of trying.
- **Not covered** (it is a home network): encryption in transit (plain HTTP), limits of requests. A leaked token is
  revoked with one command.

## 7. Open decisions

None for now. The decisions of the review are taken:

| Decision | Taken |
|---|---|
| Speech going on right now | Refuse with `local_speech`. |
| Hold time | Local state of each device, not a lock. A new turn of the other device ends it. On the Client: screen on, then idle. |
| Answer and audio | Two calls: `/turn/{id}/answer`, then `/synthesize`. |
| After a remote turn | Main goes idle (microphone for trigger words unless only the button is wanted). |
| Token | Per client, mandatory, generated with `bin/pitxu generate_token`. |
| Several clients | Known by the registry of tokens; one remote turn at a time. Anything more (names, permissions) later. |

## 8. Order of implementation (Chapter 2)

All done.

1. `TurnLock` (`pitxu/lib/core/turn_lock.py`).
2. The registry of clients and tokens (`pitxu/lib/core/client_registry.py`, `storage/clients.yaml`) and the `bin/pitxu` commands.
3. The router of the transcription callbacks and the gating of the local audio in Main.
4. The remote turn controller (`pitxu/lib/core/remote_turns.py`).
5. The endpoints (`pitxu/lib/microservice/turn_endpoints.py`, routes in `server.py`, `public` mode only), with the token check.
6. The turn calls of the `Client` microservice, with the `.env` values.
7. The block of the device tools, the config keys (`remote.*`, `server.clients_file`, `client.*` timeouts), the `turn` block in
   `/status` and the `dd(...)` of the turn path removed.

## 9. Trying it without a Client

With Main in `public` mode and the token of a client in the `.env` of the machine that runs the test:

```
poetry run test -t remote_turn -a path/to/question.wav
```

The WAV must be mono, 16 bit, 16 kHz (it is refused with the reason otherwise). The test follows the whole turn (start,
audio in chunks, end, answer, synthesis) and cancels it if a step fails, so Main is free again.

## 10. The Client, in short (Chapter 3)

- `MainClient` (`pitxu/main_client.py`) is the screen of the turn: it implements the `turn_*` methods that `ClientTurn` calls
  (mute, show, say) and the hold time. It does not use `SpeechToText` or `GenericChatbot` anymore (they stay for the `server` mode).
- The microphone is a `sounddevice.RawInputStream` at `client.input_samplerate` (16000), and its callback feeds the turn. Main refuses
  a turn if the rate it asks for differs.
- `.env`: `PITXU_CLIENT_ID` and `PITXU_SERVER_TOKEN`. Without them the Client says so on the screen when it starts and at every press.
- Messages for the user: `language.client_turn.*` (busy, another_client, unauthorized, no_credentials, network_slow, failed), and
  the existing `connectivity_error` and `transcription_error`.
