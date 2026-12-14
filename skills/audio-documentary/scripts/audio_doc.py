#!/usr/bin/env python3
"""Audio documentary pipeline: transcribe, word-audit, splice, loudness-normalize, embed chapters, and package."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
import wave
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

SAMPLE_RATE = 44100
AUDIO_EXTENSIONS = {".aac", ".m4a", ".mp3", ".ogg", ".opus", ".wav", ".flac"}


def fmt_ts(sec: float) -> str:
    total = int(round(sec))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


def fmt_ts_long(sec: float) -> str:
    total = int(round(sec))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def fmt_clock(iso_str: str | None) -> str:
    if not iso_str:
        return "n/a"
    try:
        return datetime.fromisoformat(iso_str).strftime("%b %d, %I:%M:%S %p")
    except ValueError:
        return iso_str


def escape_ffmeta(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("=", "\\=")
        .replace(";", "\\;")
        .replace("#", "\\#")
        .replace("\n", " ")
    )


def apply_asr_fixes(text: str, fixes: list[list[str]] | None) -> str:
    out = text
    for pair in fixes or []:
        if len(pair) == 2:
            out = re.sub(pair[0], pair[1], out)
    return out.strip()


def resolve_clip_path(manifest_path: Path, raw_file: str) -> Path:
    p = Path(raw_file)
    if p.is_absolute():
        return p
    return (manifest_path.parent / p).resolve()


def probe_duration(audio_path: Path) -> float | None:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    proc = subprocess.run(
        [
            ffprobe,
            "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(audio_path),
        ],
        text=True,
        capture_output=True,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        try:
            return float(proc.stdout.strip())
        except ValueError:
            return None
    return None


def get_wav_frames_and_duration(path: Path) -> tuple[int, float]:
    with wave.open(str(path), "rb") as wf:
        frames = wf.getnframes()
        rate = wf.getframerate()
    return frames, frames / rate


def normalize_clip(src: Path, dst44: Path, dst16: Path | None, dur_hint: float | None = None) -> tuple[int, float]:
    """Loudness-normalize a clip to 44.1kHz mono PCM WAV (and optional 16kHz WAV for Whisper)."""
    if not dst44.exists():
        dur = dur_hint if dur_hint is not None else (probe_duration(src) or 0.0)
        af = (
            "loudnorm=I=-16:TP=-1.5:LRA=11"
            if dur >= 3.0
            else "acompressor=threshold=-20dB:ratio=2:attack=5:release=50"
        )
        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-i", str(src),
                "-af", af,
                "-ar", str(SAMPLE_RATE), "-ac", "1", "-c:a", "pcm_s16le",
                str(dst44),
            ],
            check=True,
        )
    if dst16 is not None and not dst16.exists():
        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-i", str(dst44),
                "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le",
                str(dst16),
            ],
            check=True,
        )
    return get_wav_frames_and_duration(dst44)


def run_whisper(
    wav16: Path,
    model: Path,
    out_prefix: Path,
    *,
    language: str = "en",
    full_json: bool = False,
    no_gpu: bool = False,
) -> dict:
    out_json = out_prefix.with_suffix(".json")
    if not out_json.exists():
        cmd = [
            "whisper-cli",
            "-m", str(model),
            "-f", str(wav16),
            "-l", language,
            "-ojf" if full_json else "-oj",
            "-of", str(out_prefix),
            "--no-prints",
        ]
        if no_gpu:
            cmd.append("--no-gpu")
        proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        if proc.returncode != 0:
            hint = ""
            if "metal" in proc.stderr.lower() or proc.returncode in (-6, 134):
                hint = " (Hint: Metal GPU allocation may be blocked in a sandbox; re-run unsandboxed or pass --no-gpu.)"
            raise RuntimeError(f"whisper-cli failed on {wav16.name} (rc={proc.returncode}): {proc.stderr.strip()}{hint}")
    return json.loads(out_json.read_text())


def splice_wav(
    src44: Path,
    dst44: Path,
    keep_ranges: list[list[float | None]],
    *,
    inter_splice_gap_sec: float = 0.12,
) -> tuple[int, float]:
    """Keep the specified [start, end] ranges from src44 with smooth fades and brief pauses between splices."""
    _, dur = get_wav_frames_and_duration(src44)
    resolved: list[tuple[float, float]] = []
    for pair in keep_ranges:
        if len(pair) != 2:
            raise ValueError(f"Invalid keep_range {pair!r}; expected [start_sec, end_sec_or_null]")
        s = float(pair[0])
        e = dur if pair[1] is None else min(float(pair[1]), dur)
        if e > s + 0.05:
            resolved.append((s, e))
    if not resolved:
        raise ValueError(f"keep_ranges produced empty audio for {src44.name}: {keep_ranges!r}")

    if len(resolved) == 1:
        s, e = resolved[0]
        seg_dur = e - s
        fc = (
            f"[0:a]atrim=start={s:.4f}:end={e:.4f},asetpts=PTS-STARTPTS,"
            f"afade=t=in:st=0:d=0.015,afade=t=out:st={max(0.0, seg_dur - 0.02):.4f}:d=0.02[out]"
        )
    else:
        parts = []
        labels = []
        for idx, (s, e) in enumerate(resolved):
            seg_dur = e - s
            lbl = f"s{idx}"
            parts.append(
                f"[0:a]atrim=start={s:.4f}:end={e:.4f},asetpts=PTS-STARTPTS,"
                f"afade=t=in:st=0:d=0.015,afade=t=out:st={max(0.0, seg_dur - 0.02):.4f}:d=0.02[{lbl}]"
            )
            labels.append(f"[{lbl}]")
            if idx < len(resolved) - 1 and inter_splice_gap_sec > 0:
                glbl = f"g{idx}"
                parts.append(f"aevalsrc=0:s={SAMPLE_RATE}:d={inter_splice_gap_sec:.4f}:c=mono[{glbl}]")
                labels.append(f"[{glbl}]")
        fc = ";".join(parts) + f";{''.join(labels)}concat=n={len(labels)}:v=0:a=1[out]"

    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-i", str(src44),
            "-filter_complex", fc,
            "-map", "[out]",
            "-ar", str(SAMPLE_RATE), "-ac", "1", "-c:a", "pcm_s16le",
            str(dst44),
        ],
        check=True,
    )
    return get_wav_frames_and_duration(dst44)


def build_ffmetadata(
    *,
    title: str,
    artist: str,
    album: str,
    subtitle: str,
    chapters: list[dict],
) -> str:
    lines = [
        ";FFMETADATA1",
        f"title={escape_ffmeta(title)}",
        f"artist={escape_ffmeta(artist)}",
        f"album={escape_ffmeta(album)}",
        f"comment={escape_ffmeta(subtitle)}",
        "",
    ]
    for ch in chapters:
        sp_str = ", ".join(ch["speakers"])
        label = f"{ch['title']} ({sp_str})" if sp_str else ch["title"]
        lines.extend(
            [
                "[CHAPTER]",
                "TIMEBASE=1/1000",
                f"START={int(round(ch['start_sec'] * 1000))}",
                f"END={int(round(ch['end_sec'] * 1000))}",
                f"title={escape_ffmeta(label)}",
                "",
            ]
        )
    return "\n".join(lines)


def cmd_doctor(args: argparse.Namespace) -> int:
    ok = True
    for tool, fix in (
        ("ffmpeg", "brew install ffmpeg"),
        ("ffprobe", "brew install ffmpeg"),
        ("whisper-cli", "brew install whisper-cpp"),
    ):
        found = shutil.which(tool)
        if found:
            print(f"[OK] {tool}: {found}")
        else:
            print(f"[MISSING] {tool} -> fix: {fix}")
            ok = False

    if args.model:
        mp = Path(args.model).expanduser()
        if mp.exists() and mp.stat().st_size > 1_000_000:
            mb = mp.stat().st_size / (1024 * 1024)
            print(f"[OK] Whisper GGML model: {mp} ({mb:.1f} MB)")
        else:
            print(
                f"[MISSING] Whisper model not found at {mp} -> fix:\n"
                f"  mkdir -p {mp.parent} && curl -fL -o {mp} "
                "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo-q5_0.bin"
            )
            ok = False
    else:
        print("[INFO] Pass --model <path/to/ggml-*.bin> to also verify a Whisper model file.")

    return 0 if ok else 1


def cmd_init_dir(args: argparse.Namespace) -> int:
    in_dir = Path(args.in_dir).expanduser().resolve()
    if not in_dir.is_dir():
        print(f"Error: input directory does not exist: {in_dir}", file=sys.stderr)
        return 1
    out_manifest = Path(args.out_manifest).expanduser().resolve()
    out_manifest.parent.mkdir(parents=True, exist_ok=True)

    files = sorted(p for p in in_dir.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS)
    if not files:
        print(f"Error: no supported audio files ({', '.join(sorted(AUDIO_EXTENSIONS))}) found in {in_dir}", file=sys.stderr)
        return 1

    clips = []
    for idx, f in enumerate(files, 1):
        mtime_iso = datetime.fromtimestamp(f.stat().st_mtime, tz=timezone.utc).isoformat()
        clips.append(
            {
                "clip_index": idx,
                "id": f.stem,
                "sent_at_iso": mtime_iso,
                "speaker": args.speaker,
                "file": str(f),
                "duration_sec": probe_duration(f),
                "content_type": f"audio/{f.suffix.lstrip('.').lower()}",
                "reply_to": None,
            }
        )

    manifest = {
        "schema_version": 1,
        "source": "local-dir",
        "conversation": {"id": in_dir.name, "name": in_dir.name, "type": "folder"},
        "window": {"since": None, "until": None},
        "extracted_at": datetime.now(timezone.utc).isoformat(),
        "clips": clips,
        "messages": [],
    }
    out_manifest.write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"Initialized manifest with {len(clips)} clips -> {out_manifest}")
    return 0


def cmd_transcribe(args: argparse.Namespace) -> int:
    manifest_path = Path(args.manifest).expanduser().resolve()
    model_path = Path(args.model).expanduser().resolve()
    work_dir = Path(args.work_dir).expanduser().resolve()

    if not model_path.exists():
        print(f"Error: Whisper model not found at {model_path}. Run `audio_doc.py doctor --model {model_path}`.", file=sys.stderr)
        return 1

    norm44_dir = work_dir / "norm44k"
    norm16_dir = work_dir / "norm16k"
    wjson_dir = work_dir / "whisper_json"
    for d in (norm44_dir, norm16_dir, wjson_dir):
        d.mkdir(parents=True, exist_ok=True)

    manifest = json.loads(manifest_path.read_text())
    clips = manifest.get("clips", [])
    if not clips:
        print(f"Error: manifest has no clips: {manifest_path}", file=sys.stderr)
        return 1

    print(f"Normalizing {len(clips)} clips to 44.1kHz + 16kHz WAV...", flush=True)

    def _norm(c: dict) -> tuple[int, float]:
        ci = int(c["clip_index"])
        src = resolve_clip_path(manifest_path, c["file"])
        _, dur = normalize_clip(src, norm44_dir / f"{ci:03d}.wav", norm16_dir / f"{ci:03d}.wav", c.get("duration_sec"))
        return ci, dur

    norm_durs: dict[int, float] = {}
    with ThreadPoolExecutor(max_workers=min(8, len(clips))) as pool:
        for ci, dur in pool.map(_norm, clips):
            norm_durs[ci] = dur

    total_min = sum(norm_durs.values()) / 60.0
    print(f"Transcribing {len(clips)} clips ({total_min:.1f} min) with whisper-cli...", flush=True)
    t0 = time.time()

    results = []
    for idx, c in enumerate(clips, 1):
        ci = int(c["clip_index"])
        wj = run_whisper(
            norm16_dir / f"{ci:03d}.wav",
            model_path,
            wjson_dir / f"{ci:03d}",
            language=args.language,
            full_json=False,
            no_gpu=args.no_gpu,
        )
        segs = []
        parts = []
        for seg in wj.get("transcription", []):
            txt = (seg.get("text") or "").strip()
            if not txt:
                continue
            off = seg.get("offsets") or {}
            segs.append(
                {
                    "start": (off.get("from") or 0) / 1000.0,
                    "end": (off.get("to") or 0) / 1000.0,
                    "text": txt,
                }
            )
            parts.append(txt)

        entry = dict(c)
        entry["norm_duration_sec"] = norm_durs[ci]
        entry["segments"] = segs
        entry["text"] = " ".join(parts)
        results.append(entry)

        if idx % 10 == 0 or idx == len(clips):
            print(f"  [{idx}/{len(clips)}] elapsed {time.time() - t0:.1f}s (last: #{ci:02d})", flush=True)

    tr_path = work_dir / "transcripts.json"
    tr_path.write_text(json.dumps(results, indent=2) + "\n")

    # Build interleaved text + clip transcript timeline for editorial analysis
    by_ci = {int(r["clip_index"]): r for r in results}
    lines = []
    messages = manifest.get("messages") or []
    if messages:
        for m in messages:
            ts = (m.get("sent_at_iso") or "")[:19].replace("T", " ")
            sp = m.get("speaker") or "Unknown"
            q = ""
            rt = m.get("reply_to")
            if rt and rt.get("text"):
                qsnip = rt["text"].replace("\n", " ")[:100]
                q = f' [replying to {rt.get("speaker", "Unknown")}: "{qsnip}"]'
            if m.get("body"):
                lines.append(f"[{ts}] {sp}{q}: {m['body'].replace(chr(10), ' | ')}")
            for ci in m.get("clip_indices") or []:
                r = by_ci.get(int(ci))
                if r:
                    lines.append(f"[{ts}] {sp}{q} <<<CLIP #{int(ci):02d} ({r['norm_duration_sec']:.1f}s)>>>: {r['text']}")
    else:
        for r in results:
            ts = (r.get("sent_at_iso") or "")[:19].replace("T", " ")
            lines.append(f"[{ts}] {r['speaker']} <<<CLIP #{int(r['clip_index']):02d} ({r['norm_duration_sec']:.1f}s)>>>: {r['text']}")

    interleaved_path = work_dir / "interleaved.txt"
    interleaved_path.write_text("\n".join(lines) + "\n")
    print(f"Wrote {tr_path} and {interleaved_path}")
    return 0


def cmd_word_audit(args: argparse.Namespace) -> int:
    manifest_path = Path(args.manifest).expanduser().resolve()
    model_path = Path(args.model).expanduser().resolve()
    work_dir = Path(args.work_dir).expanduser().resolve()

    norm44_dir = work_dir / "norm44k"
    norm16_dir = work_dir / "norm16k"
    ojf_dir = work_dir / "whisper_ojf"
    for d in (norm44_dir, norm16_dir, ojf_dir):
        d.mkdir(parents=True, exist_ok=True)

    manifest = json.loads(manifest_path.read_text())
    clips_by_id = {int(c["clip_index"]): c for c in manifest.get("clips", [])}
    clip_ids = [int(x.strip()) for x in args.clips.split(",") if x.strip()]

    lines = []
    for idx, ci in enumerate(clip_ids, 1):
        if ci not in clips_by_id:
            print(f"Error: clip #{ci} not found in {manifest_path}", file=sys.stderr)
            return 1
        c = clips_by_id[ci]
        src = resolve_clip_path(manifest_path, c["file"])
        normalize_clip(src, norm44_dir / f"{ci:03d}.wav", norm16_dir / f"{ci:03d}.wav", c.get("duration_sec"))
        wj = run_whisper(
            norm16_dir / f"{ci:03d}.wav",
            model_path,
            ojf_dir / f"{ci:03d}",
            language=args.language,
            full_json=True,
            no_gpu=args.no_gpu,
        )
        lines.append(f"=== CLIP #{ci:02d} ({c.get('speaker', 'Unknown')}) ===")
        for seg in wj.get("transcription", []):
            off = seg.get("offsets") or {}
            s0 = (off.get("from") or 0) / 1000.0
            s1 = (off.get("to") or 0) / 1000.0
            lines.append(f"  [{s0:6.2f}-{s1:6.2f}] {(seg.get('text') or '').strip()}")
            toks = []
            for tok in seg.get("tokens", []):
                tt = tok.get("text", "")
                if tt.startswith("[_") and tt.endswith("]"):
                    continue
                toff = tok.get("offsets") or {}
                toks.append(f"{tt}@{(toff.get('from') or 0)/1000.0:.2f}-{(toff.get('to') or 0)/1000.0:.2f}")
            if toks:
                lines.append("    TOKENS: " + " ".join(toks))
        print(f"  [{idx}/{len(clip_ids)}] audited clip #{ci:02d}", flush=True)

    out_path = work_dir / "word_audit.txt"
    out_path.write_text("\n".join(lines) + "\n")
    print(f"Wrote {out_path}")
    return 0


def cmd_build(args: argparse.Namespace) -> int:
    manifest_path = Path(args.manifest).expanduser().resolve()
    work_dir = Path(args.work_dir).expanduser().resolve()
    spec_path = Path(args.spec).expanduser().resolve()
    out_dir = Path(args.out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    norm44_dir = work_dir / "norm44k"
    spliced_dir = work_dir / "spliced44k"
    norm44_dir.mkdir(parents=True, exist_ok=True)
    spliced_dir.mkdir(parents=True, exist_ok=True)

    manifest = json.loads(manifest_path.read_text())
    spec = json.loads(spec_path.read_text())
    transcripts_path = work_dir / "transcripts.json"
    tr_by_id: dict[int, dict] = {}
    if transcripts_path.exists():
        for item in json.loads(transcripts_path.read_text()):
            tr_by_id[int(item["clip_index"])] = item

    clips_by_id = {int(c["clip_index"]): c for c in manifest.get("clips", [])}
    speaker_labels: dict[str, str] = spec.get("speaker_labels") or {}
    asr_fixes: list[list[str]] = spec.get("asr_fixes") or []
    artist = spec.get("artist") or (manifest.get("conversation") or {}).get("name") or "Audio Documentary"
    album = spec.get("album") or artist

    gap_samples = int(round(SAMPLE_RATE * args.gap_sec))
    silence_bytes = b"\x00\x00" * gap_samples

    # Ensure every referenced clip is normalized
    needed_ids: set[int] = set()
    for cut in spec.get("cuts", []):
        for ch in cut.get("chapters", []):
            for ci in ch.get("clips", []):
                needed_ids.add(int(ci))

    for ci in sorted(needed_ids):
        if ci not in clips_by_id:
            print(f"Error: cut spec references missing clip #{ci}", file=sys.stderr)
            return 1
        src = resolve_clip_path(manifest_path, clips_by_id[ci]["file"])
        normalize_clip(src, norm44_dir / f"{ci:03d}.wav", None, clips_by_id[ci].get("duration_sec"))

    summary_cuts = {}
    spliced_verifications: dict[str, str] = {}

    for cut in spec.get("cuts", []):
        cut_id = cut["id"]
        title = cut["title"]
        subtitle = cut.get("subtitle") or title
        scope_note = cut.get("scope_note") or subtitle
        excluded_summary = cut.get("excluded_summary")
        edits_map = {int(k): v for k, v in (cut.get("edits") or {}).items()}
        clip_order = [int(ci) for ch in cut["chapters"] for ci in ch["clips"]]

        # Prepare spliced WAVs for this cut if edits exist
        cut_wav_by_id: dict[int, Path] = {}
        cut_frames_by_id: dict[int, int] = {}
        for ci in clip_order:
            if ci in edits_map and edits_map[ci].get("keep_ranges"):
                dst = spliced_dir / f"{cut_id}_{ci:03d}.wav"
                frames, _ = splice_wav(norm44_dir / f"{ci:03d}.wav", dst, edits_map[ci]["keep_ranges"])
                cut_wav_by_id[ci] = dst
                cut_frames_by_id[ci] = frames
                if args.verify_splices:
                    if not args.model:
                        print("Error: --verify-splices requires --model <path/to/ggml.bin>", file=sys.stderr)
                        return 1
                    w16 = spliced_dir / f"{cut_id}_{ci:03d}_16k.wav"
                    subprocess.run(
                        ["ffmpeg", "-y", "-v", "error", "-i", str(dst), "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(w16)],
                        check=True,
                    )
                    pref = spliced_dir / f"{cut_id}_{ci:03d}_verify"
                    if pref.with_suffix(".json").exists():
                        pref.with_suffix(".json").unlink()
                    wj = run_whisper(w16, Path(args.model).expanduser(), pref, language=args.language, no_gpu=args.no_gpu)
                    spliced_verifications[f"{cut_id}:#{ci:02d}"] = " ".join(
                        (s.get("text") or "").strip() for s in wj.get("transcription", []) if (s.get("text") or "").strip()
                    )
            else:
                p = norm44_dir / f"{ci:03d}.wav"
                frames, _ = get_wav_frames_and_duration(p)
                cut_wav_by_id[ci] = p
                cut_frames_by_id[ci] = frames

        # Concatenate PCM with exact sample tracking
        concat_wav = work_dir / f"{cut_id}_concat.wav"
        clip_timing: dict[int, dict] = {}
        cur_sample = 0
        with wave.open(str(concat_wav), "wb") as out_wf:
            out_wf.setnchannels(1)
            out_wf.setsampwidth(2)
            out_wf.setframerate(SAMPLE_RATE)
            for idx, ci in enumerate(clip_order):
                if idx > 0 and gap_samples > 0:
                    out_wf.writeframes(silence_bytes)
                    cur_sample += gap_samples
                start_sample = cur_sample
                with wave.open(str(cut_wav_by_id[ci]), "rb") as in_wf:
                    out_wf.writeframes(in_wf.readframes(in_wf.getnframes()))
                n_frames = cut_frames_by_id[ci]
                cur_sample += n_frames
                clip_timing[ci] = {
                    "order": idx + 1,
                    "start_sec": start_sample / SAMPLE_RATE,
                    "end_sec": cur_sample / SAMPLE_RATE,
                    "duration_sec": n_frames / SAMPLE_RATE,
                    "edited": ci in edits_map and bool(edits_map[ci].get("keep_ranges")),
                }
        total_sec = cur_sample / SAMPLE_RATE

        # Resolve chapters
        def disp_speaker(ci: int) -> str:
            raw = clips_by_id[ci].get("speaker") or "Unknown"
            return speaker_labels.get(raw, raw)

        resolved_chapters = []
        for ch_idx, ch in enumerate(cut["chapters"], 1):
            ch_clips = [int(ci) for ci in ch["clips"]]
            if not ch_clips:
                continue
            speakers: list[str] = []
            for ci in ch_clips:
                sp = disp_speaker(ci)
                if sp not in speakers:
                    speakers.append(sp)
            start_s = clip_timing[ch_clips[0]]["start_sec"]
            end_s = clip_timing[ch_clips[-1]]["end_sec"]
            resolved_chapters.append(
                {
                    "num": ch_idx,
                    "title": ch["title"],
                    "summary": ch.get("summary") or "",
                    "clips": ch_clips,
                    "start_sec": start_s,
                    "end_sec": end_s,
                    "duration_sec": end_s - start_s,
                    "speakers": speakers,
                }
            )

        # Write FFMETADATA1 + encode M4A
        ffmeta_path = work_dir / f"{cut_id}_ffmeta.txt"
        ffmeta_path.write_text(
            build_ffmetadata(
                title=title,
                artist=artist,
                album=album,
                subtitle=subtitle,
                chapters=resolved_chapters,
            )
        )

        audio_name = f"{cut_id}-audio.m4a"
        bm_name = f"{cut_id}-bookmarks.md"
        tr_name = f"{cut_id}-transcript.md"
        audio_out = out_dir / audio_name

        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-i", str(concat_wav),
                "-i", str(ffmeta_path),
                "-map", "0:a",
                "-map_metadata", "1",
                "-c:a", "aac", "-b:a", args.bitrate,
                "-movflags", "+faststart",
                str(audio_out),
            ],
            check=True,
        )

        # Speaker totals
        all_speakers: list[str] = []
        sp_counts: dict[str, int] = {}
        sp_durs: dict[str, float] = {}
        for ci in clip_order:
            sp = disp_speaker(ci)
            if sp not in all_speakers:
                all_speakers.append(sp)
            sp_counts[sp] = sp_counts.get(sp, 0) + 1
            sp_durs[sp] = sp_durs.get(sp, 0.0) + clip_timing[ci]["duration_sec"]

        # Write bookmarks markdown
        bm = [
            f"# {title} — Topic & Speaker Bookmark Log",
            "",
            f"- **Audio file:** `{audio_name}`",
            f"- **Transcript file:** `{tr_name}`",
            f"- **Source:** {artist}",
            f"- **Total collated duration:** {fmt_ts_long(total_sec)} ({len(clip_order)} clips, {args.gap_sec:.2f}s gap between clips)",
            "- **Speakers:** "
            + ", ".join(
                f"{sp} ({sp_counts[sp]} {'clip' if sp_counts[sp] == 1 else 'clips'}, {fmt_ts(sp_durs[sp])})"
                for sp in all_speakers
            ),
            f"- **Scope:** {scope_note}",
            "",
            "Chapter markers matching the table below are embedded directly in the `.m4a` file.",
            "",
            "## Topic Chapters",
            "",
            "| # | Start | End | Length | Topic | Speakers | Clips |",
            "|---:|---:|---:|---:|---|---|---|",
        ]
        for ch in resolved_chapters:
            clips_str = ", ".join(f"#{ci:02d}" for ci in ch["clips"])
            bm.append(
                f"| {ch['num']} | `{fmt_ts_long(ch['start_sec'])}` | `{fmt_ts_long(ch['end_sec'])}` | "
                f"{fmt_ts(ch['duration_sec'])} | {ch['title']} | {', '.join(ch['speakers'])} | {clips_str} |"
            )
        bm.extend(["", "## Chapter Notes", ""])
        for ch in resolved_chapters:
            bm.append(f"### {ch['num']}. `{fmt_ts_long(ch['start_sec'])}` – `{fmt_ts_long(ch['end_sec'])}` — {ch['title']}")
            bm.append(f"Speakers: {', '.join(ch['speakers'])}")
            bm.append("")
            if ch["summary"]:
                bm.append(ch["summary"])
                bm.append("")

        edited_entries = [ci for ci in clip_order if ci in edits_map and edits_map[ci].get("note")]
        if excluded_summary or edited_entries:
            bm.extend(["## Edits & Redactions", ""])
            if excluded_summary:
                bm.append(f"- **Excluded clips:** {excluded_summary}")
            if edited_entries:
                bm.append(f"- **Surgical clip edits ({len(edited_entries)}):**")
                for ci in edited_entries:
                    bm.append(f"  - Clip #{ci:02d}: {edits_map[ci]['note']}")
            bm.append("")

        bm.extend(
            [
                "## Per-Clip Timestamp Index",
                "",
                "| Seq | Orig Clip | Audio Start | Audio End | Duration | Sent | Speaker | Edited |",
                "|---:|---:|---:|---:|---:|---|---|---|",
            ]
        )
        for ci in clip_order:
            t = clip_timing[ci]
            bm.append(
                f"| {t['order']} | #{ci:02d} | `{fmt_ts_long(t['start_sec'])}` | `{fmt_ts_long(t['end_sec'])}` | "
                f"{fmt_ts(t['duration_sec'])} | {fmt_clock(clips_by_id[ci].get('sent_at_iso'))} | "
                f"{disp_speaker(ci)} | {'Yes' if t['edited'] else 'No'} |"
            )
        bm.append("")
        (out_dir / bm_name).write_text("\n".join(bm))

        # Write transcript markdown
        tr = [
            f"# {title} — Timestamped Transcript",
            "",
            f"- **Audio file:** `{audio_name}`",
            f"- **Bookmark log:** `{bm_name}`",
            f"- **Total duration:** {fmt_ts_long(total_sec)} ({len(clip_order)} clips)",
            f"- **Scope:** {scope_note}",
            "",
            "Timestamps `[HH:MM:SS]` correspond to positions in the collated `.m4a` file.",
            "",
        ]
        for ch in resolved_chapters:
            tr.append(f"## {ch['num']}. `{fmt_ts_long(ch['start_sec'])}` – `{fmt_ts_long(ch['end_sec'])}` — {ch['title']}")
            tr.append(f"*Speakers: {', '.join(ch['speakers'])}*")
            tr.append("")
            for ci in ch["clips"]:
                t = clip_timing[ci]
                edit_tag = ", edited" if t["edited"] else ""
                tr.append(
                    f"### [{fmt_ts_long(t['start_sec'])} – {fmt_ts_long(t['end_sec'])}] "
                    f"{disp_speaker(ci)} (Orig Clip #{ci:02d}, sent {fmt_clock(clips_by_id[ci].get('sent_at_iso'))}{edit_tag})"
                )
                edit_obj = edits_map.get(ci) or {}
                if edit_obj.get("transcript"):
                    body_text = edit_obj["transcript"].strip()
                elif f"{cut_id}:#{ci:02d}" in spliced_verifications:
                    body_text = apply_asr_fixes(spliced_verifications[f"{cut_id}:#{ci:02d}"], asr_fixes)
                else:
                    raw_text = (tr_by_id.get(ci) or {}).get("text") or "[Transcript unavailable; run transcribe first]"
                    body_text = apply_asr_fixes(raw_text, asr_fixes)
                tr.append(body_text)
                tr.append("")
        (out_dir / tr_name).write_text("\n".join(tr))

        summary_cuts[cut_id] = {
            "audio": str(audio_out),
            "audio_bytes": audio_out.stat().st_size,
            "duration_sec": round(total_sec, 2),
            "clips": len(clip_order),
            "chapters": len(resolved_chapters),
        }

    if spliced_verifications:
        ver_path = work_dir / "spliced_verification.json"
        ver_path.write_text(json.dumps(spliced_verifications, indent=2) + "\n")

    zip_summary = None
    if args.zip:
        zip_path = Path(args.zip).expanduser().resolve()
        zip_path.parent.mkdir(parents=True, exist_ok=True)
        if zip_path.exists():
            zip_path.unlink()
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for p in sorted(out_dir.iterdir()):
                if p.is_file():
                    ctype = zipfile.ZIP_STORED if p.suffix.lower() == ".m4a" else zipfile.ZIP_DEFLATED
                    zf.write(p, arcname=f"{out_dir.name}/{p.name}", compress_type=ctype)
        zip_summary = {"path": str(zip_path), "bytes": zip_path.stat().st_size}

    print(json.dumps({"out_dir": str(out_dir), "cuts": summary_cuts, "zip": zip_summary}, indent=2))
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    out_dir = Path(args.out_dir).expanduser().resolve()
    ok = True

    m4as = sorted(out_dir.glob("*.m4a"))
    if not m4as:
        print(f"[FAIL] No .m4a files found in {out_dir}")
        return 1

    for m4a in m4as:
        proc = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration,size", "-show_chapters", "-of", "json", str(m4a)],
            text=True,
            capture_output=True,
        )
        if proc.returncode != 0:
            print(f"[FAIL] ffprobe failed on {m4a.name}: {proc.stderr.strip()}")
            ok = False
            continue
        info = json.loads(proc.stdout)
        dur = float(info["format"]["duration"])
        ch_count = len(info.get("chapters", []))
        mb = int(info["format"]["size"]) / (1024 * 1024)
        print(f"[OK] {m4a.name}: {fmt_ts_long(dur)}, {mb:.2f} MB, {ch_count} embedded chapters")

    if args.zip:
        zp = Path(args.zip).expanduser().resolve()
        if not zp.exists():
            print(f"[FAIL] Zip not found: {zp}")
            ok = False
        else:
            with zipfile.ZipFile(zp, "r") as zf:
                bad = zf.testzip()
                if bad is not None:
                    print(f"[FAIL] Corrupted entry in {zp.name}: {bad}")
                    ok = False
                else:
                    mb = zp.stat().st_size / (1024 * 1024)
                    print(f"[OK] {zp.name}: {len(zf.namelist())} files, {mb:.2f} MB, CRC clean")

    if args.forbid_regex:
        pat = re.compile(args.forbid_regex, re.IGNORECASE)
        targets = sorted(out_dir.glob("*transcript*.md"))
        for md in targets:
            matches = pat.findall(md.read_text())
            if matches:
                print(f"[WARN] {md.name}: {len(matches)} forbidden regex matches ({matches[:5]})")
                ok = False
            else:
                print(f"[OK] {md.name}: 0 forbidden regex matches")

    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="audio_doc.py",
        description="Transcribe, surgically splice, loudness-normalize, chapter, and package audio documentaries.",
    )
    sub = parser.add_subparsers(dest="command")

    p_doc = sub.add_parser("doctor", help="Check ffmpeg, ffprobe, whisper-cli, and Whisper model.")
    p_doc.add_argument("--model", default=None, help="Optional path to a GGML Whisper model (.bin) to verify.")

    p_init = sub.add_parser("init-dir", help="Create a manifest.json from a plain directory of audio files.")
    p_init.add_argument("--in-dir", required=True, help="Directory containing audio files.")
    p_init.add_argument("--out-manifest", required=True, help="Output path for manifest.json.")
    p_init.add_argument("--speaker", default="Speaker", help="Default speaker label.")

    p_tr = sub.add_parser("transcribe", help="Normalize and transcribe all clips in manifest.json.")
    p_tr.add_argument("--manifest", required=True, help="Path to manifest.json.")
    p_tr.add_argument("--model", required=True, help="Path to GGML Whisper model (.bin).")
    p_tr.add_argument("--work-dir", required=True, help="Working directory for cached WAVs and transcripts.")
    p_tr.add_argument("--language", default="en", help="Whisper language code (default: en).")
    p_tr.add_argument("--no-gpu", action="store_true", help="Disable GPU acceleration in whisper-cli.")

    p_wa = sub.add_parser("word-audit", help="Extract millisecond word-level timestamps (-ojf) for selected clips.")
    p_wa.add_argument("--manifest", required=True, help="Path to manifest.json.")
    p_wa.add_argument("--model", required=True, help="Path to GGML Whisper model (.bin).")
    p_wa.add_argument("--work-dir", required=True, help="Working directory.")
    p_wa.add_argument("--clips", required=True, help="Comma-separated clip indices, e.g. 15,16,48.")
    p_wa.add_argument("--language", default="en", help="Whisper language code (default: en).")
    p_wa.add_argument("--no-gpu", action="store_true", help="Disable GPU acceleration in whisper-cli.")

    p_bld = sub.add_parser("build", help="Build chaptered M4A files, bookmark logs, transcripts, and optional zip.")
    p_bld.add_argument("--manifest", required=True, help="Path to manifest.json.")
    p_bld.add_argument("--work-dir", required=True, help="Working directory containing cached WAVs & transcripts.json.")
    p_bld.add_argument("--spec", required=True, help="Path to cut_spec.json.")
    p_bld.add_argument("--out-dir", required=True, help="Destination directory for final outputs.")
    p_bld.add_argument("--zip", default=None, help="Optional .zip output path packaging out-dir.")
    p_bld.add_argument("--bitrate", default="64k", help="AAC audio bitrate (default: 64k).")
    p_bld.add_argument("--gap-sec", type=float, default=0.75, help="Silence gap between clips in seconds (default: 0.75).")
    p_bld.add_argument("--verify-splices", action="store_true", help="Re-transcribe spliced clips with whisper-cli.")
    p_bld.add_argument("--model", default=None, help="Whisper GGML model path (required if --verify-splices is set).")
    p_bld.add_argument("--language", default="en", help="Whisper language code for --verify-splices.")
    p_bld.add_argument("--no-gpu", action="store_true", help="Disable GPU acceleration for --verify-splices.")

    p_ver = sub.add_parser("verify", help="Verify M4A chapters, zip CRC integrity, and optional redaction regex.")
    p_ver.add_argument("--out-dir", required=True, help="Export directory to verify.")
    p_ver.add_argument("--zip", default=None, help="Optional zip file to test.")
    p_ver.add_argument("--forbid-regex", default=None, help="Regex that must not match in *transcript*.md files.")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 2
    if args.command == "doctor":
        return cmd_doctor(args)
    if args.command == "init-dir":
        return cmd_init_dir(args)
    if args.command == "transcribe":
        return cmd_transcribe(args)
    if args.command == "word-audit":
        return cmd_word_audit(args)
    if args.command == "build":
        return cmd_build(args)
    if args.command == "verify":
        return cmd_verify(args)
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
