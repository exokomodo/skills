---
name: audio-documentary
description: >-
  Assemble multiple voice messages or audio clips into one or more chaptered M4A audio
  documentaries paired with timestamped transcripts, topic/speaker bookmark logs, optional
  word-level surgical audio cuts (removing tangents or personal attacks), and zip packaging.
  Use when turning a manifest.json from a source-*-audio skill or a folder of audio clips
  into a collated, transcribed, chaptered listening package.
---

# Audio Documentary

Turns an audio clip collection (a [manifest.json](../../docs/av-ai/manifest-schema.md) from any `source-*-audio` skill, or a plain folder of audio files) into one or more polished `.m4a` audio documentaries with embedded chapter markers, timestamped transcripts, topic/speaker bookmark logs, and optional `.zip` packaging.

## Required tooling

- `ffmpeg` and `ffprobe` (loudness normalization, surgical splicing, AAC encoding, M4A chapter embedding)
- `whisper-cpp` (`whisper-cli`) plus a local GGML Whisper model (recommended: `ggml-large-v3-turbo-q5_0.bin`, ~547 MB)
- Python 3.11+ (stdlib only)

```bash
brew install ffmpeg whisper-cpp
curl -fL -o ./models/ggml-large-v3-turbo-q5_0.bin \
  https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo-q5_0.bin
```

Note on macOS sandboxes: `whisper-cli` uses Metal GPU acceleration by default, which can fail with `failed to allocate Metal buffer` inside restricted sandboxes. Run outside the sandbox for GPU speed or pass `--no-gpu` to fall back to CPU.

## Workflow

All steps run through [scripts/audio_doc.py](./scripts/audio_doc.py).

### 1. Check prerequisites

```bash
python3 scripts/audio_doc.py doctor --model ./models/ggml-large-v3-turbo-q5_0.bin
```

### 2. Prepare a manifest (skip if using a `source-*` skill)

If starting from a raw folder of audio files instead of a `source-*` skill:

```bash
python3 scripts/audio_doc.py init-dir \
  --in-dir ./raw_clips \
  --out-manifest ./work/manifest.json \
  --speaker "Speaker"
```

### 3. Transcribe all clips and build an interleaved timeline

```bash
python3 scripts/audio_doc.py transcribe \
  --manifest ./work/manifest.json \
  --model ./models/ggml-large-v3-turbo-q5_0.bin \
  --work-dir ./work
```

This normalizes each clip to 44.1 kHz mono PCM WAV (cached in `./work/norm44k/` so timestamps stay identical across transcription, auditing, and splicing), runs `whisper-cli`, and writes:
- `./work/transcripts.json` (segment-level timestamps per clip)
- `./work/interleaved.txt` (chronological text messages and voice transcripts interleaved for editorial review)

### 4. Plan chapters, reordering, and optional surgical cuts

Read `./work/interleaved.txt` carefully to decide:
- Whether to produce one cut or multiple cuts (for example, an unedited chronological `full` cut plus a logically reordered, topic-focused `targeted` cut).
- Which clips need surgical trims (for example, removing personal attacks, slurs, driving logistics, or off-topic tangents).

For every clip that will be trimmed or spliced, extract exact word-level timestamps on the normalized WAV:

```bash
python3 scripts/audio_doc.py word-audit \
  --manifest ./work/manifest.json \
  --model ./models/ggml-large-v3-turbo-q5_0.bin \
  --work-dir ./work \
  --clips 15,16,48,56,57
```

Inspect `./work/word_audit.txt` to pick clean `[start, end]` keep-ranges at clause/breath boundaries, then write a `cut_spec.json` following [references/cut-spec-schema.md](./references/cut-spec-schema.md).

### 5. Build audio files, transcripts, bookmark logs, and `.zip`

```bash
python3 scripts/audio_doc.py build \
  --manifest ./work/manifest.json \
  --work-dir ./work \
  --spec ./work/cut_spec.json \
  --out-dir ./exports/my-documentary \
  --zip ./exports/my-documentary.zip
```

Add `--verify-splices --model ./models/ggml-large-v3-turbo-q5_0.bin` when splicing clips so `whisper-cli` re-transcribes every edited clip and saves `./work/spliced_verification.json`. Review that output before finalizing to confirm zero clipped syllables and zero residual unwanted phrases, then adjust keep-ranges by 0.1–0.5s if needed and re-run `build`.

What `build` guarantees:
- Exact sample-counted offsets (`44100 Hz` mono PCM + `0.75s` silence gaps by default), so `.m4a` chapter markers, bookmark tables, and transcript `[HH:MM:SS]` headers stay locked to the exact second with zero drift.
- Smooth `15ms` fade-in, `20ms` fade-out, and `0.12s` inter-splice pauses around internal edits so cuts never pop or feel rushed.
- `64k` mono AAC `.m4a` with `-movflags +faststart` and embedded `FFMETADATA1` chapters (compact enough for messaging apps; ~43 MB per 90 minutes).

### 6. Verify outputs

```bash
python3 scripts/audio_doc.py verify \
  --out-dir ./exports/my-documentary \
  --zip ./exports/my-documentary.zip \
  --forbid-regex "optional-redacted-pattern"
```

Confirm every `.m4a` reports the expected duration and embedded chapters via `ffprobe`, the `.zip` passes integrity checks, and any redacted terms have zero matches in edited transcripts.
