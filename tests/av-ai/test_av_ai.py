#!/usr/bin/env python3
"""End-to-end tests for av-ai plugin manifests, audio_doc.py pipeline, and Signal attachment decryption."""

from __future__ import annotations

import importlib.util
import json
import math
import struct
import subprocess
import tempfile
import unittest
import wave
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
AUDIO_DOC_SCRIPT = REPO_ROOT / "skills" / "audio-documentary" / "scripts" / "audio_doc.py"
SIGNAL_SCRIPT = REPO_ROOT / "skills" / "source-signal-audio" / "scripts" / "extract_signal_desktop.py"


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def write_sine_wav(path: Path, duration_sec: float, freq_hz: float = 440.0, rate: int = 44100) -> None:
    n_frames = int(round(duration_sec * rate))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        samples = [
            int(12000 * math.sin(2.0 * math.pi * freq_hz * i / rate))
            for i in range(n_frames)
        ]
        wf.writeframes(struct.pack(f"<{n_frames}h", *samples))


class PluginManifestTests(unittest.TestCase):
    def test_manifests_and_skills_exist(self) -> None:
        root_manifest = json.loads((REPO_ROOT / "plugin.json").read_text())
        claude_manifest = json.loads((REPO_ROOT / ".claude-plugin" / "plugin.json").read_text())
        self.assertEqual(root_manifest["name"], "exokomodo-skills")
        self.assertEqual(claude_manifest["name"], "exokomodo-skills")

        for skill_name in ("cuj-design", "source-signal-audio", "audio-documentary", "ralph"):
            skill_md = REPO_ROOT / "skills" / skill_name / "SKILL.md"
            self.assertTrue(skill_md.exists(), f"Missing {skill_md}")
            text = skill_md.read_text()
            self.assertTrue(text.startswith("---\n"), f"{skill_md} must start with YAML frontmatter")
            self.assertIn(f"name: {skill_name}", text)


class AudioDocPipelineTests(unittest.TestCase):
    def test_no_args_prints_usage_and_exits_2(self) -> None:
        for script in (AUDIO_DOC_SCRIPT, SIGNAL_SCRIPT):
            proc = subprocess.run(["python3", str(script)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 2)
            self.assertIn("usage:", proc.stdout.lower())

    def test_doctor_succeeds_for_audio_doc(self) -> None:
        proc = subprocess.run(["python3", str(AUDIO_DOC_SCRIPT), "doctor"], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("[OK] ffmpeg:", proc.stdout)
        self.assertIn("[OK] whisper-cli:", proc.stdout)

    def test_init_dir_build_reorder_splice_chapters_and_verify(self) -> None:
        with tempfile.TemporaryDirectory(prefix="av_ai_test_") as tmp:
            tmp_path = Path(tmp)
            raw_dir = tmp_path / "raw"
            work_dir = tmp_path / "work"
            out_dir = tmp_path / "export"
            zip_path = tmp_path / "export.zip"
            raw_dir.mkdir()
            work_dir.mkdir()

            # Create 3 synthetic clips (4.0s, 3.5s, 2.0s)
            write_sine_wav(raw_dir / "01_first.wav", 4.0, freq_hz=440.0)
            write_sine_wav(raw_dir / "02_second.wav", 3.5, freq_hz=554.37)
            write_sine_wav(raw_dir / "03_third.wav", 2.0, freq_hz=659.25)

            manifest_path = work_dir / "manifest.json"
            proc = subprocess.run(
                [
                    "python3", str(AUDIO_DOC_SCRIPT), "init-dir",
                    "--in-dir", str(raw_dir),
                    "--out-manifest", str(manifest_path),
                    "--speaker", "Alice",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            manifest = json.loads(manifest_path.read_text())
            self.assertEqual(manifest["schema_version"], 1)
            self.assertEqual(len(manifest["clips"]), 3)

            # Seed synthetic transcripts.json so build exercises full transcript + redaction path
            (work_dir / "transcripts.json").write_text(
                json.dumps(
                    [
                        {"clip_index": 1, "text": "Clip one discusses the subtuagent and has badword inside."},
                        {"clip_index": 2, "text": "Clip two covers historical manuscripts cleanly."},
                        {"clip_index": 3, "text": "Clip three closes the argument."},
                    ]
                )
            )

            spec = {
                "artist": "Test Chat",
                "album": "Test Album",
                "asr_fixes": [[r"\bsubtuagent\b", "Septuagint"]],
                "cuts": [
                    {
                        "id": "edited",
                        "title": "Reordered Edited Cut",
                        "subtitle": "Reordered with clip 1 spliced",
                        "scope_note": "Reordered 3 -> 1 (spliced) -> 2.",
                        "excluded_summary": "None excluded.",
                        "chapters": [
                            {"title": "Opening Frame", "summary": "Starts with clip 3.", "clips": [3]},
                            {"title": "Core Argument", "summary": "Spliced clip 1 then clip 2.", "clips": [1, 2]},
                        ],
                        "edits": {
                            "1": {
                                "keep_ranges": [[0.0, 1.5], [2.5, 4.0]],
                                "note": "Removed 1.0s middle section containing badword.",
                                "transcript": "Clip one discusses the Septuagint cleanly.",
                            }
                        },
                    }
                ],
            }
            spec_path = work_dir / "cut_spec.json"
            spec_path.write_text(json.dumps(spec, indent=2))

            build_proc = subprocess.run(
                [
                    "python3", str(AUDIO_DOC_SCRIPT), "build",
                    "--manifest", str(manifest_path),
                    "--work-dir", str(work_dir),
                    "--spec", str(spec_path),
                    "--out-dir", str(out_dir),
                    "--zip", str(zip_path),
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            res = json.loads(build_proc.stdout)
            self.assertEqual(res["cuts"]["edited"]["chapters"], 2)
            self.assertEqual(res["cuts"]["edited"]["clips"], 3)
            # Clip 1 was trimmed from 4.0s to ~3.12s (3.0s kept + 0.12s splice gap), plus 2.0s + 3.5s + 2*0.75s gaps ≈ 10.12s
            self.assertGreater(res["cuts"]["edited"]["duration_sec"], 9.5)
            self.assertLess(res["cuts"]["edited"]["duration_sec"], 10.8)

            # Verify via built-in verify subcommand (ffprobe chapters + zip CRC + forbid-regex)
            ver_proc = subprocess.run(
                [
                    "python3", str(AUDIO_DOC_SCRIPT), "verify",
                    "--out-dir", str(out_dir),
                    "--zip", str(zip_path),
                    "--forbid-regex", "badword",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("2 embedded chapters", ver_proc.stdout)
            self.assertIn("0 forbidden regex matches", ver_proc.stdout)

            # Confirm zip contains all 3 deliverables under export/
            with zipfile.ZipFile(zip_path, "r") as zf:
                names = set(zf.namelist())
                self.assertEqual(
                    names,
                    {
                        "export/edited-audio.m4a",
                        "export/edited-bookmarks.md",
                        "export/edited-transcript.md",
                    },
                )


class SignalExtractorUnitTests(unittest.TestCase):
    def test_decrypt_attachment_trims_exponential_padding(self) -> None:
        sig_mod = load_module("extract_signal_desktop", SIGNAL_SCRIPT)
        with tempfile.TemporaryDirectory(prefix="av_ai_sig_") as tmp:
            raw = Path(tmp) / "plain.aac"
            payload = b"REAL_AUDIO_PAYLOAD_12345"
            padded_bucket = payload + b"\x00" * 40
            raw.write_bytes(padded_bucket)
            import hashlib
            expected_sha = hashlib.sha256(payload).hexdigest()
            out = sig_mod.decrypt_attachment(raw, None, len(payload), expected_sha)
            self.assertEqual(out, payload)

    def test_parse_speaker_map(self) -> None:
        sig_mod = load_module("extract_signal_desktop", SIGNAL_SCRIPT)
        m = sig_mod.parse_speaker_map(["W=W (Greg)", "J=James O"])
        self.assertEqual(m, {"W": "W (Greg)", "J": "James O"})


if __name__ == "__main__":
    unittest.main()
