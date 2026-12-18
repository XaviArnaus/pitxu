"""
A whole remote turn, from the Client side, with no screen and no microphone: it sends the audio it is given through the
turn calls of the `Client` microservice and follows the flow until the audio of the answer. It is what
`poetry run test -t remote_turn -a <file.wav>` uses to try a Main in `public` mode (see docs/client_turns.md).
"""
from __future__ import annotations

import time
import wave

EXPECTED_SAMPLE_RATE = 16000


class TurnRunnerError(Exception):
    pass


def read_wav_as_pcm(path: str) -> bytes:
    """ The audio of a WAV file as raw PCM (16 kHz, 16 bit, mono, as Main expects it). It does not convert: it refuses what differs. """
    try:
        with wave.open(path, "rb") as wav:
            channels, width, rate = wav.getnchannels(), wav.getsampwidth(), wav.getframerate()
            if (channels, width, rate) != (1, 2, EXPECTED_SAMPLE_RATE):
                raise TurnRunnerError(
                    f"The WAV must be mono, 16 bit and {EXPECTED_SAMPLE_RATE} Hz, and it is {channels} channel(s), "
                    f"{width * 8} bit and {rate} Hz.")
            return wav.readframes(wav.getnframes())
    except (wave.Error, OSError, EOFError) as e:
        raise TurnRunnerError(f"The WAV file [{path}] cannot be read: {e}") from e


def run_remote_turn(client, pcm: bytes, say: callable = print, synthesize: bool = True, busy_retries: int = 3,
                    sleep: callable = time.sleep) -> dict:
    """
    Does one turn: start, audio in chunks, end, answer and (optionally) the synthesis of the answer.

    It never raises. Whenever a step fails, the turn is cancelled (so Main is free again) and the result tells where.

    Args:
        client: The `Client` microservice (or anything with its turn calls).
        pcm (bytes): The audio, raw 16 kHz 16 bit mono.
        say (callable): Where the progress is written.
        synthesize (bool): Ask for the audio of the answer too.
        busy_retries (int): How many times to ask again if Main is busy, waiting what it says.
        sleep (callable): For the tests.

    Returns:
        dict: `ok` (bool), `failed_at` (the step, when not ok), `error`, and what was got: `transcription`, `answer`, `audio_samples`.
    """
    result = {"ok": False, "failed_at": None, "error": None}

    def fail(step: str, reply: dict, turn_id: str = None) -> dict:
        error = reply.get("error") or reply.get("status") or "unknown"
        say(f"❌ {step}: {error}")
        result.update(failed_at=step, error=error)
        if turn_id is not None:
            client.cancel(turn_id)
        return result

    if not pcm:
        return fail("audio", {"error": "no audio"})

    # 1. The turn
    reply = {}
    for attempt in range(busy_retries + 1):
        reply = client.start_turn()
        if reply.get("status") != "busy":
            break
        wait = reply.get("retry_after_seconds") or 2
        say(f"⏳ Main is busy ({reply.get('reason')}), asking again in {wait} s")
        if attempt < busy_retries:
            sleep(wait)
    if reply.get("status") != "ok" or not reply.get("turn_id"):
        return fail("start", reply)
    turn_id = reply["turn_id"]
    chunk_bytes = int((reply.get("audio") or {}).get("chunk_bytes") or 4000)
    chunk_bytes -= chunk_bytes % 2   # whole samples
    chunk_bytes = max(chunk_bytes, 2)
    say(f"📡 Turn {turn_id} started ({chunk_bytes} bytes per chunk)")

    # 2. The audio
    chunks = [pcm[start:start + chunk_bytes] for start in range(0, len(pcm), chunk_bytes)]
    for seq, chunk in enumerate(chunks):
        reply = client.send_audio(turn_id, seq, chunk)
        if reply.get("status") != "ok":
            return fail(f"audio chunk {seq}", reply, turn_id)
        if reply.get("partial"):
            say(f"   … {reply['partial']}")
    say(f"🎙️ {len(chunks)} chunks sent")

    # 3. The end of the audio: the transcription
    reply = client.end_turn(turn_id, len(chunks) - 1)
    if reply.get("status") == "empty":
        say("🤷 Nothing was understood")
        result.update(ok=True, transcription="")
        return result
    if reply.get("status") != "ok":
        return fail("end", reply, turn_id)
    result["transcription"] = reply.get("transcription")
    say(f"📝 {result['transcription']}")

    # 4. The answer
    reply = client.answer(turn_id)
    if reply.get("status") != "ok":
        return fail("answer", reply, turn_id)
    result["answer"] = {key: reply.get(key) for key in ("text", "emotion", "function_calls", "end_of_conversation")}
    say(f"🤖 {reply.get('text')}")

    # 5. The audio of the answer
    if synthesize and reply.get("text"):
        try:
            audio = client.synthesize(reply["text"])
            result["audio_samples"] = len(audio["audio_bytes"])
            say(f"🔊 {result['audio_samples']} samples at {audio['sample_rate']} Hz")
        except Exception as e:
            return fail("synthesize", {"error": str(e)})

    result["ok"] = True
    return result
