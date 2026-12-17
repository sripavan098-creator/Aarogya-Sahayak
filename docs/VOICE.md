# Offline voice I/O

Voice is optional and sits on top of the same safety gate and RAG pipeline. Audio
never leaves the device. The adapters call external binaries, so the Python
package stays standard-library only.

## Backends

| Direction | Binary | Model |
|---|---|---|
| Speech to text | `whisper-cli` from whisper.cpp | GGML model, e.g. `ggml-base.bin` |
| Text to speech | `piper` | Piper voice, e.g. `hi_IN-pratham-medium.onnx` |

Install the binaries outside Python. Keep the models on the device, for example
under `models/`. Do not commit model files to git.

## Language codes

`src/voice.py` maps friendly names to codes:

| Name | Code |
|---|---|
| English | `en` |
| Hindi | `hi` |
| Telugu | `te` |
| Bengali | `bn` |
| Tamil | `ta` |
| Kannada | `kn` |
| Marathi | `mr` |
| Urdu | `ur` |
| Auto-detect | `auto` |

## Run the demo

```bash
python scripts/voice_demo.py \
  --audio question.wav \
  --db arogya.db \
  --language hi \
  --stt-model models/ggml-base.bin \
  --tts-model models/hi_IN-pratham-medium.onnx \
  --output voice_out/answer.wav
```

Without `--tts-model`, the transcript and text answer are printed but no audio is
written. The output is JSON so another process can read it.

## Failure behaviour

- Missing model or binary raises `VoiceUnavailable`.
- Missing audio raises `FileNotFoundError`.
- A non-zero whisper or Piper exit raises `VoiceUnavailable` with the stderr tail.
- The text CLI keeps working when voice assets are absent.

## Privacy

- The whisper wrapper writes the transcript to a temporary directory and removes
  it when the call returns.
- The Piper wrapper writes only the requested output file.
- No audio, transcript, or answer is sent over the network.
- The voice layer does not bypass the danger-sign gate or the scope guard.
