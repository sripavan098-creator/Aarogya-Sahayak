"""Voice adapter tests using real subprocesses and fake CLI binaries."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from src.pipeline import ANSWER, AarogyaPipeline
from src.voice import (
    LANGUAGE_CODES,
    PiperTTS,
    VoiceSession,
    VoiceUnavailable,
    WhisperCppSTT,
)

ROOT = Path(__file__).resolve().parents[1]


def _fake_whisper(tmp_path: Path, text: str = "how to prepare ORS at home") -> Path:
    script = tmp_path / "whisper-cli"
    script.write_text(
        "#!/bin/sh\n"
        'out=""\n'
        "while [ $# -gt 0 ]; do\n"
        '  if [ "$1" = "-of" ]; then out="$2"; shift 2; else shift; fi\n'
        "done\n"
        f'printf "%s" "{text}" > "${{out}}.txt"\n'
        "exit 0\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def _fake_piper(tmp_path: Path) -> Path:
    script = tmp_path / "piper"
    script.write_text(
        "#!/bin/sh\n"
        'out=""\n'
        "while [ $# -gt 0 ]; do\n"
        '  if [ "$1" = "--output_file" ]; then out="$2"; shift 2; else shift; fi\n'
        "done\n"
        'cat > "$out"\n'
        "exit 0\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def _dummy(path: Path) -> Path:
    path.write_bytes(b"RIFF0000WAVE")
    return path


def test_whisper_requires_a_model(tmp_path: Path) -> None:
    with pytest.raises(VoiceUnavailable, match="model"):
        WhisperCppSTT(model_path=None).transcribe(tmp_path / "audio.wav")


def test_whisper_requires_the_audio_file(tmp_path: Path) -> None:
    model = _dummy(tmp_path / "model.bin")
    stt = WhisperCppSTT(model_path=model, binary=str(_fake_whisper(tmp_path)))
    with pytest.raises(FileNotFoundError):
        stt.transcribe(tmp_path / "missing.wav")


def test_whisper_fake_binary_transcribes(tmp_path: Path) -> None:
    model = _dummy(tmp_path / "model.bin")
    audio = _dummy(tmp_path / "audio.wav")
    stt = WhisperCppSTT(model_path=model, binary=str(_fake_whisper(tmp_path)))
    transcript = stt.transcribe(audio, language="hindi")
    assert transcript.text == "how to prepare ORS at home"
    assert transcript.language == "hi"
    assert transcript.backend == "whisper.cpp"


def test_whisper_failure_is_reported(tmp_path: Path) -> None:
    model = _dummy(tmp_path / "model.bin")
    audio = _dummy(tmp_path / "audio.wav")
    script = tmp_path / "whisper-cli"
    script.write_text('#!/bin/sh\necho "model load failed" >&2\nexit 1\n', encoding="utf-8")
    script.chmod(0o755)
    stt = WhisperCppSTT(model_path=model, binary=str(script))
    with pytest.raises(VoiceUnavailable, match="model load failed"):
        stt.transcribe(audio)


def test_piper_requires_a_model(tmp_path: Path) -> None:
    with pytest.raises(VoiceUnavailable, match="model"):
        PiperTTS(model_path=None).synthesize("hello", tmp_path / "out.wav")


def test_piper_fake_binary_synthesizes(tmp_path: Path) -> None:
    model = _dummy(tmp_path / "voice.onnx")
    tts = PiperTTS(model_path=model, binary=str(_fake_piper(tmp_path)))
    output = tts.synthesize("hello from the protocol", tmp_path / "out.wav")
    assert output.exists()
    assert output.read_text(encoding="utf-8") == "hello from the protocol"


def test_language_codes() -> None:
    assert LANGUAGE_CODES["hindi"] == "hi"
    assert LANGUAGE_CODES["telugu"] == "te"
    assert LANGUAGE_CODES["english"] == "en"


def test_voice_session_end_to_end(pipeline: AarogyaPipeline, tmp_path: Path) -> None:
    model = _dummy(tmp_path / "model.bin")
    audio = _dummy(tmp_path / "audio.wav")
    stt = WhisperCppSTT(model_path=model, binary=str(_fake_whisper(tmp_path)))
    tts = PiperTTS(model_path=model, binary=str(_fake_piper(tmp_path)))
    session = VoiceSession(
        pipeline, stt=stt, tts=tts, language="en", output_dir=tmp_path / "voice"
    )
    turn = session.ask_audio(audio, output_name="answer.wav")
    assert turn.transcript.text == "how to prepare ORS at home"
    assert turn.answer.action == ANSWER
    assert turn.answer.citations == ["ORS-1.2"]
    assert turn.audio_path is not None and turn.audio_path.exists()
    assert "ORS" in turn.audio_path.read_text(encoding="utf-8")


def test_voice_session_requires_stt(pipeline: AarogyaPipeline, tmp_path: Path) -> None:
    with pytest.raises(VoiceUnavailable, match="speech-to-text"):
        VoiceSession(pipeline).ask_audio(tmp_path / "audio.wav")


def test_voice_demo_cli(pipeline: AarogyaPipeline, tmp_path: Path) -> None:
    model = _dummy(tmp_path / "model.bin")
    audio = _dummy(tmp_path / "audio.wav")
    stt = _fake_whisper(tmp_path)
    tts = _fake_piper(tmp_path)
    output = tmp_path / "voice" / "answer.wav"
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "voice_demo.py"),
            "--db", pipeline.db_path,
            "--audio", str(audio),
            "--stt-model", str(model),
            "--stt-binary", str(stt),
            "--tts-model", str(model),
            "--tts-binary", str(tts),
            "--output", str(output),
            "--language", "en",
        ],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["action"] == ANSWER
    assert data["transcript"] == "how to prepare ORS at home"
    assert Path(data["audio_path"]).exists()
