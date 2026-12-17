"""Offline voice I/O adapters.

Both backends are external binaries so the Python package stays dependency-free:

* ``whisper.cpp`` (``whisper-cli``) for speech-to-text.
* ``piper`` for text-to-speech.

The adapters fail loudly with ``VoiceUnavailable`` when a model or binary is
missing, so the text CLI keeps working on a device without voice assets.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

LANGUAGE_CODES = {
    "english": "en",
    "hindi": "hi",
    "telugu": "te",
    "bengali": "bn",
    "tamil": "ta",
    "kannada": "kn",
    "marathi": "mr",
    "urdu": "ur",
    "auto": "auto",
}


class VoiceUnavailable(RuntimeError):
    """Raised when a voice model or binary is not installed."""


@dataclass(frozen=True)
class Transcript:
    text: str
    language: str
    backend: str


class SpeechToText(Protocol):
    name: str

    def transcribe(self, audio_path: str | Path, language: str | None = None) -> Transcript:
        ...


class TextToSpeech(Protocol):
    name: str

    def synthesize(
        self, text: str, output_path: str | Path, language: str | None = None
    ) -> Path:
        ...


def _binary_available(binary: str) -> bool:
    return bool(shutil.which(binary) or Path(binary).exists())


def _language_code(language: str | None) -> str:
    token = (language or "auto").strip().lower()
    return LANGUAGE_CODES.get(token, token or "auto")


class WhisperCppSTT:
    name = "whisper.cpp"

    def __init__(
        self,
        model_path: str | Path | None = None,
        binary: str = "whisper-cli",
        timeout: int = 120,
    ) -> None:
        self.model_path = Path(model_path) if model_path else None
        self.binary = binary
        self.timeout = timeout

    def transcribe(self, audio_path: str | Path, language: str | None = None) -> Transcript:
        if self.model_path is None or not self.model_path.exists():
            raise VoiceUnavailable("whisper.cpp model is not configured")
        if not _binary_available(self.binary):
            raise VoiceUnavailable(f"{self.binary} is not installed")
        audio = Path(audio_path)
        if not audio.exists():
            raise FileNotFoundError(audio)
        lang = _language_code(language)
        with tempfile.TemporaryDirectory(prefix="arogya-stt-") as temp_dir:
            output_base = Path(temp_dir) / "transcript"
            command = [
                self.binary,
                "-m", str(self.model_path),
                "-f", str(audio),
                "-l", lang,
                "-otxt",
                "-of", str(output_base),
            ]
            try:
                result = subprocess.run(
                    command, capture_output=True, text=True, timeout=self.timeout
                )
            except (OSError, subprocess.SubprocessError) as exc:
                raise VoiceUnavailable(str(exc)) from exc
            if result.returncode != 0:
                detail = (result.stderr or result.stdout or "").strip()[:200]
                raise VoiceUnavailable(f"whisper.cpp failed: {detail}")
            text_path = Path(f"{output_base}.txt")
            text = text_path.read_text(encoding="utf-8").strip() if text_path.exists() else result.stdout.strip()
        if not text:
            raise VoiceUnavailable("whisper.cpp returned an empty transcript")
        return Transcript(text=text, language=lang, backend=self.name)


class PiperTTS:
    name = "piper"

    def __init__(
        self,
        model_path: str | Path | None = None,
        binary: str = "piper",
        timeout: int = 120,
    ) -> None:
        self.model_path = Path(model_path) if model_path else None
        self.binary = binary
        self.timeout = timeout

    def synthesize(
        self, text: str, output_path: str | Path, language: str | None = None
    ) -> Path:
        if self.model_path is None or not self.model_path.exists():
            raise VoiceUnavailable("piper voice model is not configured")
        if not _binary_available(self.binary):
            raise VoiceUnavailable(f"{self.binary} is not installed")
        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        command = [self.binary, "--model", str(self.model_path), "--output_file", str(output)]
        try:
            result = subprocess.run(
                command, input=text, capture_output=True, text=True, timeout=self.timeout
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise VoiceUnavailable(str(exc)) from exc
        if result.returncode != 0 or not output.exists():
            detail = (result.stderr or result.stdout or "").strip()[:200]
            raise VoiceUnavailable(f"piper failed: {detail}")
        return output


@dataclass(frozen=True)
class VoiceTurn:
    transcript: Transcript
    answer: Any
    audio_path: Path | None = None


class VoiceSession:
    """Transcribe a clip, run the normal safety/RAG pipeline, optionally speak."""

    def __init__(
        self,
        pipeline: Any,
        stt: SpeechToText | None = None,
        tts: TextToSpeech | None = None,
        language: str = "hi",
        output_dir: str | Path = "voice_out",
    ) -> None:
        self.pipeline = pipeline
        self.stt = stt
        self.tts = tts
        self.language = language
        self.output_dir = Path(output_dir)

    def ask_audio(
        self,
        audio_path: str | Path,
        household_id: str | None = None,
        output_name: str | None = None,
    ) -> VoiceTurn:
        if self.stt is None:
            raise VoiceUnavailable("no speech-to-text backend is configured")
        transcript = self.stt.transcribe(audio_path, self.language)
        answer = self.pipeline.ask(transcript.text, household_id=household_id)
        audio_out: Path | None = None
        if self.tts is not None:
            self.output_dir.mkdir(parents=True, exist_ok=True)
            name = output_name or f"answer-{int(time.time())}.wav"
            audio_out = self.tts.synthesize(answer.text, self.output_dir / name, self.language)
        return VoiceTurn(transcript=transcript, answer=answer, audio_path=audio_out)
