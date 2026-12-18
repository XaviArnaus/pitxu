from pyxavi import Config

from pitxu.lib.abstract.xprocess import Xprocess
from pitxu.lib.objects import XprocAction
from pitxu.lib.microservice.client import Client
import numpy as np
import sounddevice
import logging
import time

from pitxu.lib.text_to_speech.speaker_level_meter import SpeakerLevelMeter
from definitions import SHARED_CHATBOT_BUSY, SHARED_SPEAKER_BUSY, SHARED_NETWORK_BUSY, SHARED_SPEECH_INTERRUPT_REQUESTED, SHARED_SPEAKER_LEVEL

class TextToSpeech(Xprocess):

    _client: Client = None
    _output_stream: sounddevice.OutputStream = None
    _last_gathered_audio: bytes = None
    # Optional VU meter: publishes the level of the audio being played to drive the speaking animation (same as Piper does).
    _level_meter: SpeakerLevelMeter = None

    DEFAULT_SAMPLERATE: int = 22050

    def get_process_name(self) -> str:
        return "TTS"
    
    def initialize(self):
        self._client = Client(config=self._xconfig, params=self._xparams)
        self._client.initialize()

        self._log_debug("Creating Piper Output Stream with samplerate: " + str(self.DEFAULT_SAMPLERATE))
        self._output_stream = sounddevice.OutputStream(
            samplerate=self.DEFAULT_SAMPLERATE,
            blocksize=0,
            channels=1,
            dtype='int16'
        )
        self._level_meter = self._create_level_meter()

    def _create_level_meter(self) -> SpeakerLevelMeter | None:
        """
        The VU meter of the speaking animation, built like the one of Piper (same config: `text-to-speech.vu.*`).
        Only when the animation is asked to follow the audio (`speaking_animation: vu`) and there is real audio to measure.
        It is a nicety: if it can not be made, the speech goes on and the animation loops.
        """
        if self._xconfig.get("text-to-speech.speaking_animation", "loop") != "vu" or self._xconfig.get("text-to-speech.mock", True):
            return None
        try:
            # The level is published in a shared value.
            self._shared_memory.initialize_existing_shared_memory_values()
            vu_config = "text-to-speech.vu."
            meter = SpeakerLevelMeter(
                publish=lambda level: self._shared_memory.write_shared_memory_value(SHARED_SPEAKER_LEVEL, level),
                slice_seconds=self._xconfig.get(vu_config + "slice_seconds", 0.03),
                floor_db=self._xconfig.get(vu_config + "floor_db", -45.0),
                ceil_db=self._xconfig.get(vu_config + "ceil_db", -8.0),
                attack=self._xconfig.get(vu_config + "attack", 0.7),
                release=self._xconfig.get(vu_config + "release", 0.4),
                latency_offset=float(self._output_stream.latency) + self._xconfig.get(vu_config + "latency_offset", 0.0),
                log=self._xlog.info if self._xconfig.get(vu_config + "log_levels", True) else None
            )
            self._xlog.info("Speaker level meter enabled for the speaking animation")
            return meter
        except Exception as e:
            self._xlog.warning(f"🟠 The speaker level meter could not be created, the speaking animation will loop: {e}")
            return None

    def _feed_level_meter(self, audio: bytes):
        """ Schedules the levels of the audio that is about to be played (non blocking). Never gets in the way of the speech. """
        if self._level_meter is None:
            return
        try:
            usable = len(audio) // 2 * 2
            self._level_meter.feed(np.frombuffer(audio[:usable], dtype=np.int16), self.DEFAULT_SAMPLERATE)
        except Exception as e:
            self._log_debug(f"Could not feed the speaker level meter: {e}")

    def _stop_level_meter(self):
        """ The stream has drained (or was cut): bars back to zero, and the levels not played are dropped. """
        if self._level_meter is None:
            return
        try:
            self._level_meter.stop()
        except Exception as e:
            self._log_debug(f"Could not stop the speaker level meter: {e}")

    def finish(self):
        if self._level_meter is not None:
            self._level_meter.close()
        self._xlog.debug("Closing output stream")
        if self._output_stream is not None:
            self._output_stream.close()
        self._xlog.debug("Done finishing TTS Worker")
    
    def run_with_context(self, config: Config, logger: logging, action: XprocAction, param: any):
        
        if action == XprocAction.GATHER_TTS and param != "":
            self.get_audio_from_text(param)
        
        if action == XprocAction.PLAY_TTS:
            self.write_audio_to_output_stream()

    
    def get_audio_from_text(self, text: str):

        if self._xconfig.get("text-to-speech.mock", True):
            self._xlog.warning("Mocking TTS by Config. Should have said [" + text + "]")
            # Emulate that we're doing something by waiting a second per 10 words
            words = text.split(" ")
            wait_time = max(1, len(words) / 10)
            self._xlog.debug(f"Mocking TTS wait time for {wait_time} seconds")
            time.sleep(wait_time)

            self._last_gathered_audio = b"MOCK_AUDIO_BYTES_FOR_" + text.encode("utf-8")
        else:
            self._log_debug("Getting audio data from the server")

            # What an earlier answer left must never be played for this one if the server does not give the voice.
            self._last_gathered_audio = b""
            self.set_communication_busy()
            try:
                audio_data = self._client.synthesize(text=text)
                audio_bytes = audio_data.get("audio_bytes", b"")
                sample_rate = audio_data.get("sample_rate", self.DEFAULT_SAMPLERATE)

                self._last_gathered_audio = audio_bytes
            finally:
                # The turn waits for this flag: a failure that left it up would leave the device waiting for ever.
                self.unset_communication_busy()
    
    def write_audio_to_output_stream(self):

        # An old request (a press that came too late for the previous speech) must never cut this one.
        self.write_shared_memory_flag(SHARED_SPEECH_INTERRUPT_REQUESTED, False)

        if not self._xconfig.get("text-to-speech.mock", True) and (self._last_gathered_audio is None or len(self._last_gathered_audio) == 0):
            # The voice could not be gathered (the server did not answer): nothing to play, the answer is shown only.
            self._xlog.warning("🟠 There is no audio to play: the voice of this answer could not be gathered.")
            return

        if self._xconfig.get("text-to-speech.mock", True):
            self._xlog.warning("Mocking TTS by Config. It would be playing [" + str(len(self._last_gathered_audio)) + "] bytes of audio.")
            # Emulate that we're doing something by waiting 3 seconds, in slices so it can be interrupted.
            for _ in range(30):
                if self._is_speech_interrupt_requested():
                    self._xlog.info("🤐 Speech interrupted (mocked).")
                    break
                time.sleep(0.1)
        else:
            self.set_speaking_busy()

            self._log_debug("Writing audio bytes to output stream")
            self._output_stream.start()

            # The same bytes, in order, in slices: the blocking write keeps pacing the playback,
            # and we get the chance to look at the interruption between slices.
            # 16 bit samples: 2 bytes per frame. 0 slice seconds writes everything at once.
            slice_bytes = int(self.DEFAULT_SAMPLERATE * float(self._xconfig.get("text-to-speech.interrupt_slice_seconds", 0.1))) * 2
            step = slice_bytes if slice_bytes > 0 else len(self._last_gathered_audio)
            interrupted = False
            # The levels are scheduled on the wall clock as if the audio started playing now: it stays right before the writes.
            self._feed_level_meter(self._last_gathered_audio)
            for start in range(0, len(self._last_gathered_audio), max(step, 1)):
                if self._is_speech_interrupt_requested():
                    interrupted = True
                    break
                self._output_stream.write(self._last_gathered_audio[start:start + step])

            if interrupted:
                self._xlog.info("🤐 Speech interrupted by the user.")
                # abort() drops what is already in the sound card buffer, stop() would play it out.
                self._output_stream.abort()
                # The microphone stays closed (the speaker is still busy) for a moment: the button press, the hand
                # and the sound that is still in the air must not be heard as if the user had started to speak.
                time.sleep(float(self._xconfig.get("text-to-speech.interrupt_settle_seconds", 0.4)))
            else:
                self._log_debug("All audio chunks processed, stopping output stream")
                self._output_stream.stop()

            self._stop_level_meter()
            self.unset_speaking_busy()

        # Done, interrupted or not: the request is consumed.
        self.write_shared_memory_flag(SHARED_SPEECH_INTERRUPT_REQUESTED, False)

    def _is_speech_interrupt_requested(self) -> bool:
        try:
            return bool(self.read_shared_memory_flag(SHARED_SPEECH_INTERRUPT_REQUESTED))
        except Exception as e:
            self._log_debug(f"Could not read the speech interrupt flag: {e}")
            return False
    
    # Overloading the busy methods to set a flag that the chatbot is busy, so that the UI can show some feedback to the user.
    # We'll controll the flags from here.
    
    def set_busy(self):
        pass

    def unset_busy(self):
        pass

    def set_speaking_busy(self):
        self.write_shared_memory_flag(SHARED_SPEAKER_BUSY, True)
        self._log_debug("🔈 Setting Speaker as busy.")
    
    def unset_speaking_busy(self):
        self.write_shared_memory_flag(SHARED_SPEAKER_BUSY, False)
        self._log_debug("🔈 Unsetting Speaker as busy.")
    
    def set_chatbot_busy(self):
        self.write_shared_memory_flag(SHARED_CHATBOT_BUSY, True)
        self._log_debug("🔈 Setting Chatbot as busy.")
    
    def unset_chatbot_busy(self):
        self.write_shared_memory_flag(SHARED_CHATBOT_BUSY, False)
        self._log_debug("🔈 Unsetting Chatbot as busy.")
    
    def set_communication_busy(self):
        self.write_shared_memory_flag(SHARED_NETWORK_BUSY, True)
        self._log_debug("🔈 Setting Communication as busy.")
    
    def unset_communication_busy(self):
        self.write_shared_memory_flag(SHARED_NETWORK_BUSY, False)
        self._log_debug("🔈 Unsetting Communication as busy.")

        
    
