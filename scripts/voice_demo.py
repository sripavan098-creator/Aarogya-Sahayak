"""Offline voice demo: transcribe a WAV, answer, and synthesize a WAV."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.pipeline import AarogyaPipeline
from src.voice import PiperTTS, VoiceSession, VoiceUnavailable, WhisperCppSTT


def main() -> int:
    parser = argparse.ArgumentParser(description="Offline voice question demo")
    parser.add_argument("--audio", required=True, help="input WAV file")
    parser.add_argument("--db", default="arogya.db")
    parser.add_argument("--config", default="config")
    parser.add_argument("--language", default="hi", help="hindi, telugu, english, ...")
    parser.add_argument("--stt-model", required=True, help="whisper.cpp GGML model")
    parser.add_argument("--stt-binary", default="whisper-cli")
    parser.add_argument("--tts-model", default=None, help="optional Piper voice model")
    parser.add_argument("--tts-binary", default="piper")
    parser.add_argument("--output", default="voice_out/answer.wav")
    parser.add_argument("--household", default=None)
    args = parser.parse_args()

    stt = WhisperCppSTT(args.stt_model, args.stt_binary)
    tts = PiperTTS(args.tts_model, args.tts_binary) if args.tts_model else None
    pipeline = AarogyaPipeline(args.db, config_dir=args.config)
    output = Path(args.output)
    session = VoiceSession(
        pipeline,
        stt=stt,
        tts=tts,
        language=args.language,
        output_dir=output.parent,
    )
    try:
        turn = session.ask_audio(args.audio, household_id=args.household, output_name=output.name)
    except VoiceUnavailable as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        pipeline.close()
        return 2

    print(
        json.dumps(
            {
                "ok": True,
                "transcript": turn.transcript.text,
                "language": turn.transcript.language,
                "backend": turn.transcript.backend,
                "action": turn.answer.action,
                "citations": turn.answer.citations,
                "answer": turn.answer.text,
                "audio_path": str(turn.audio_path) if turn.audio_path else None,
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    pipeline.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
