#!/usr/bin/env python3
# SPDX-License-Identifier: MIT-0
# Copyright 2026 ExoKomodo
"""Unit tests for the Lysis companion skill manifests, SKILL.md, and bootstrap.py."""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SKILL_DIR = REPO_ROOT / "skills" / "lysis"
SKILL_MD = SKILL_DIR / "SKILL.md"
BOOTSTRAP_SCRIPT = SKILL_DIR / "scripts" / "bootstrap.py"


def load_bootstrap():
    spec = importlib.util.spec_from_file_location("lysis_bootstrap", BOOTSTRAP_SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def make_tar_gz(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in entries.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mode = 0o755
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def make_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


SAMPLE_LYSIS_DOCTOR = {
    "status": "ok",
    "version": "0.1.0-dev",
    "go_version": "go1.25.7",
    "adapter_protocol": "lysis-adapter.v1",
    "embedded_schemas": 5,
    "schema_names": [
        "behavioral-spec.v1.json",
        "conformance-manifest.v1.json",
        "feature-inventory.v1.json",
        "issue.v1.json",
        "provenance-audit.v1.json",
    ],
    "organon": {
        "name": "organon",
        "candidates": ["organon"],
        "available": True,
        "matched_binary": "organon",
        "path": "/tmp/bin/organon",
    },
    "external_tools": [
        {"name": "ghidra", "candidates": ["analyzeHeadless", "ghidra"], "available": False},
        {"name": "radare2", "candidates": ["radare2", "rizin"], "available": False},
        {"name": "playwright", "candidates": ["playwright"], "available": False},
        {"name": "mitmproxy", "candidates": ["mitmproxy"], "available": False},
        {"name": "wasm-tools", "candidates": ["wasm-tools"], "available": False},
        {"name": "python3", "candidates": ["python3"], "available": True, "path": "/usr/bin/python3"},
    ],
}


class LysisManifestAndSkillTests(unittest.TestCase):
    def test_plugin_manifests_register_lysis_and_organon(self) -> None:
        root_manifest = json.loads((REPO_ROOT / "plugin.json").read_text(encoding="utf-8"))
        claude_manifest = json.loads((REPO_ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))

        for manifest in (root_manifest, claude_manifest):
            self.assertEqual(manifest["name"], "exokomodo-skills")
            self.assertEqual(manifest["version"], "0.3.0")
            self.assertEqual(manifest["license"], "MIT-0")
            self.assertIn("./skills/organon", manifest["skills"])
            self.assertIn("./skills/lysis", manifest["skills"])
            self.assertIn("Lysis", manifest["description"])

        for kw in ("reverse-engineering", "clean-room", "rea", "conformance"):
            self.assertIn(kw, claude_manifest["keywords"])

    def test_skill_markdown_frontmatter_hygiene_and_composition(self) -> None:
        self.assertTrue(SKILL_MD.is_file(), f"Missing {SKILL_MD}")
        text = SKILL_MD.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\n"))
        parts = text.split("---\n", 2)
        self.assertGreaterEqual(len(parts), 3, "Missing closing YAML frontmatter delimiter")
        frontmatter = parts[1]
        self.assertIn("name: lysis", frontmatter)
        self.assertIn("clean-room", frontmatter)
        self.assertIn("Organon", frontmatter)
        self.assertIn("differential", frontmatter)

        required_snippets = [
            "bootstrap.py ensure --print-json",
            "bootstrap.py doctor --json",
            "skills/organon",
            "skills/cuj-design",
            "cuj/<slug>/cuj.md",
            "spec.md",
            "clean-room",
            "standard",
            "room_a",
            "room_b",
            "session_id",
            "ERR_CLEAN_ROOM_TAINT_VIOLATION",
            "firewall_audit",
            "firewall_signoff",
            "architecture_gate",
            "release_gate",
            "--auto-approve-clean-audit",
            "visualizer_url",
            "organon",
            "cli <tool_name> --json",
            "lysis init",
            "lysis run",
            "lysis analyze",
            "lysis audit",
            "lysis scaffold",
            "lysis compile-issues",
            "graph_expand",
            "lysis oracle-serve",
            "lysis verify",
            "lysis_adapter_probe",
            "lysis_contamination_scan",
            "lysis_oracle_diff",
            "lysis_scaffold_target",
            "lysis_issue_query",
            "CC0-1.0",
        ]
        for snippet in required_snippets:
            self.assertIn(snippet, text, f"SKILL.md missing required section/token: {snippet}")


class SemVerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.bs = load_bootstrap()

    def test_semver_ordering_and_prerelease_handling(self) -> None:
        self.assertTrue(self.bs.version_satisfies("0.1.0-dev", "0.1.0-dev"))
        self.assertTrue(self.bs.version_satisfies("0.1.0", "0.1.0-dev"))
        self.assertTrue(self.bs.version_satisfies("v0.2.0+abc123", "0.1.0"))
        self.assertFalse(self.bs.version_satisfies("0.0.9", "0.1.0-dev"))
        self.assertFalse(self.bs.version_satisfies("0.1.0-dev", "0.1.0"))
        self.assertFalse(self.bs.version_satisfies("not-a-version", "0.1.0-dev"))


class BootstrapCLITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.bs = load_bootstrap()

    def test_no_args_prints_usage_and_exits_2(self) -> None:
        proc = subprocess.run(["python3", str(BOOTSTRAP_SCRIPT)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("usage:", proc.stdout.lower())

    def test_invalid_subcommand_exits_2(self) -> None:
        proc = subprocess.run(["python3", str(BOOTSTRAP_SCRIPT), "bogus"], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)

    def test_doctor_json_when_detected_and_when_missing(self) -> None:
        with tempfile.TemporaryDirectory(prefix="lysis_doc_") as tmp:
            tmp_path = Path(tmp)
            home = tmp_path / "home"
            install_dir = home / ".local" / "bin"
            install_dir.mkdir(parents=True)
            fake_bin = install_dir / "lysis"
            fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
            fake_org_bs = tmp_path / "organon_bootstrap.py"
            fake_org_bs.write_text("# stub\n", encoding="utf-8")

            def fake_run(argv, env, cwd, timeout):
                if argv[1:] == ["version", "--json"]:
                    return self.bs.CommandResult(0, json.dumps({"version": "0.1.0-dev"}), "")
                if argv[1:] == ["doctor", "--json"] and argv[0] == str(fake_bin):
                    return self.bs.CommandResult(0, json.dumps(SAMPLE_LYSIS_DOCTOR), "")
                if len(argv) >= 3 and argv[1] == str(fake_org_bs) and argv[2] == "doctor":
                    return self.bs.CommandResult(
                        0,
                        json.dumps(
                            {
                                "status": "ok",
                                "binary": {"found": True, "path": "/tmp/bin/organon", "version": "0.1.0-dev"},
                                "db_path": "/tmp/test/state.db",
                                "visualizer_url": "http://127.0.0.1:7742/?token=abc",
                            }
                        ),
                        "",
                    )
                if argv[0] == "/usr/bin/go" and argv[1] == "version":
                    return self.bs.CommandResult(0, "go version go1.25.0 darwin/arm64\n", "")
                return self.bs.CommandResult(1, "", f"unexpected command: {argv}")

            rt = self.bs.Runtime(
                env={"PATH": "/usr/bin"},
                home=home,
                cwd=tmp_path,
                sys_platform="darwin",
                machine="arm64",
                which=lambda cmd, path=None: "/usr/bin/go" if cmd == "go" else None,
                run_cmd=fake_run,
                install_dir=install_dir,
                organon_bootstrap_path=fake_org_bs,
            )

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = self.bs.main(["doctor", "--json"], rt=rt)
            self.assertEqual(rc, 0)
            report = json.loads(buf.getvalue())
            self.assertEqual(report["status"], "ok")
            self.assertTrue(report["binary"]["found"])
            self.assertEqual(report["binary"]["version"], "0.1.0-dev")
            self.assertEqual(report["organon"]["status"], "ok")
            self.assertEqual(report["db_path"], "/tmp/test/state.db")
            self.assertEqual(report["visualizer_url"], "http://127.0.0.1:7742/?token=abc")
            self.assertEqual(report["adapters"]["protocol"], "lysis-adapter.v1")
            self.assertEqual(report["adapters"]["embedded_schemas"], 5)
            self.assertEqual(report["mcp_config"]["lysis"]["args"], ["mcp"])
            self.assertEqual(report["mcp_config"]["organon"]["command"], "/tmp/bin/organon")

            # Remove binary -> missing (exit code 1)
            fake_bin.unlink()
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                rc2 = self.bs.main(["doctor", "--json"], rt=rt)
            self.assertEqual(rc2, 1)
            report2 = json.loads(buf2.getvalue())
            self.assertEqual(report2["status"], "missing")
            self.assertFalse(report2["binary"]["found"])

    def test_tier1_go_install_and_symlink_into_local_bin(self) -> None:
        with tempfile.TemporaryDirectory(prefix="lysis_t1_") as tmp:
            tmp_path = Path(tmp)
            home = tmp_path / "home"
            gopath = tmp_path / "gopath"
            install_dir = home / ".local" / "bin"
            (gopath / "bin").mkdir(parents=True)
            calls: list[tuple[list[str], dict[str, str] | None]] = []

            def fake_run(argv, env, cwd, timeout):
                calls.append((list(argv), env))
                if argv == ["/usr/local/go/bin/go", "version"]:
                    return self.bs.CommandResult(0, "go version go1.25.0 darwin/arm64\n", "")
                if argv[:2] == ["/usr/local/go/bin/go", "install"]:
                    built = gopath / "bin" / "lysis"
                    built.write_bytes(b"#!/bin/sh\necho lysis\n")
                    os.chmod(built, 0o755)
                    return self.bs.CommandResult(0, "", "")
                if argv == ["/usr/local/go/bin/go", "env", "GOBIN"]:
                    return self.bs.CommandResult(0, "\n", "")
                if argv == ["/usr/local/go/bin/go", "env", "GOPATH"]:
                    return self.bs.CommandResult(0, f"{gopath}\n", "")
                if argv[1:] == ["version", "--json"]:
                    return self.bs.CommandResult(0, json.dumps({"version": "0.1.0"}), "")
                return self.bs.CommandResult(1, "", f"unexpected: {argv}")

            rt = self.bs.Runtime(
                env={"PATH": "/usr/local/go/bin:/usr/bin"},
                home=home,
                cwd=tmp_path,
                sys_platform="darwin",
                machine="arm64",
                which=lambda cmd, path=None: "/usr/local/go/bin/go" if cmd == "go" else None,
                run_cmd=fake_run,
                install_dir=install_dir,
            )

            installed = self.bs.install_via_go(rt, tag="v0.1.0", min_version="0.1.0-dev")
            self.assertEqual(installed.install_method, "go_install")
            self.assertEqual(installed.version, "0.1.0")
            self.assertEqual(installed.path, install_dir / "lysis")
            self.assertTrue(installed.path.exists())

            install_calls = [c for c in calls if len(c[0]) >= 2 and c[0][1] == "install"]
            self.assertEqual(len(install_calls), 1)
            self.assertEqual(install_calls[0][0][2], "github.com/exokomodo/lysis/cmd/lysis@v0.1.0")
            self.assertEqual(install_calls[0][1]["GOTOOLCHAIN"], "go1.25.0+auto")

    def test_tier2_github_release_tar_gz_checksum_pass_and_tamper_rejection(self) -> None:
        with tempfile.TemporaryDirectory(prefix="lysis_t2_") as tmp:
            tmp_path = Path(tmp)
            home = tmp_path / "home"
            install_dir = home / ".local" / "bin"

            fake_binary = b"#!/bin/sh\necho fake-lysis-binary\n"
            archive_bytes = make_tar_gz({"lysis_0.1.0_darwin_arm64/lysis": fake_binary})
            valid_sha = hashlib.sha256(archive_bytes).hexdigest()
            asset_name = "lysis_0.1.0_darwin_arm64.tar.gz"
            checksums_txt = f"{valid_sha}  {asset_name}\n".encode("utf-8")

            tag = "v0.1.0"
            urls = {
                f"{self.bs.GITHUB_RELEASES_BASE}/{tag}/checksums.txt": checksums_txt,
                f"{self.bs.GITHUB_RELEASES_BASE}/{tag}/{asset_name}": archive_bytes,
            }

            def fake_run(argv, env, cwd, timeout):
                if argv[1:] == ["version", "--json"]:
                    return self.bs.CommandResult(0, json.dumps({"version": "0.1.0"}), "")
                return self.bs.CommandResult(1, "", "unexpected")

            rt_ok = self.bs.Runtime(
                env={"PATH": "/usr/bin"},
                home=home,
                cwd=tmp_path,
                sys_platform="darwin",
                machine="arm64",
                which=lambda cmd, path=None: None,
                run_cmd=fake_run,
                fetch_bytes=lambda url: urls[url],
                install_dir=install_dir,
            )

            installed = self.bs.install_via_github_release(rt_ok, tag=tag, min_version="0.1.0-dev")
            self.assertEqual(installed.install_method, "github_release")
            self.assertEqual(installed.version, "0.1.0")
            self.assertEqual(installed.path, install_dir / "lysis")
            self.assertEqual(installed.path.read_bytes(), fake_binary)
            mode = stat.S_IMODE(installed.path.stat().st_mode)
            self.assertEqual(mode, 0o755)

            # Tamper with one byte in the downloaded archive and verify strict ChecksumError rejection.
            tampered = bytearray(archive_bytes)
            tampered[-1] ^= 0xFF
            tampered_urls = {
                f"{self.bs.GITHUB_RELEASES_BASE}/{tag}/checksums.txt": checksums_txt,
                f"{self.bs.GITHUB_RELEASES_BASE}/{tag}/{asset_name}": bytes(tampered),
            }
            install_dir_tampered = tmp_path / "tampered_bin"
            rt_bad = self.bs.Runtime(
                env={"PATH": "/usr/bin"},
                home=home,
                cwd=tmp_path,
                sys_platform="darwin",
                machine="arm64",
                which=lambda cmd, path=None: None,
                run_cmd=fake_run,
                fetch_bytes=lambda url: tampered_urls[url],
                install_dir=install_dir_tampered,
            )

            with self.assertRaises(self.bs.ChecksumError) as ctx:
                self.bs.resolve_or_install_lysis(rt_bad, min_version="0.1.0-dev", tag=tag)
            self.assertIn("SHA-256 checksum mismatch", str(ctx.exception))
            self.assertFalse((install_dir_tampered / "lysis").exists())

    def test_tier2_github_release_windows_zip_checksum_pass(self) -> None:
        with tempfile.TemporaryDirectory(prefix="lysis_t2_win_") as tmp:
            tmp_path = Path(tmp)
            install_dir = tmp_path / "bin"
            fake_exe = b"MZ-fake-windows-lysis"
            zip_bytes = make_zip({"lysis.exe": fake_exe})
            valid_sha = hashlib.sha256(zip_bytes).hexdigest()
            asset_name = "lysis_0.1.0_windows_amd64.zip"
            tag = "v0.1.0"

            urls = {
                self.bs.GITHUB_LATEST_RELEASE_API: json.dumps({"tag_name": tag}).encode("utf-8"),
                f"{self.bs.GITHUB_RELEASES_BASE}/{tag}/checksums.txt": f"{valid_sha} *{asset_name}\n".encode("utf-8"),
                f"{self.bs.GITHUB_RELEASES_BASE}/{tag}/{asset_name}": zip_bytes,
            }

            def fake_run(argv, env, cwd, timeout):
                if argv[1:] == ["version", "--json"]:
                    return self.bs.CommandResult(0, json.dumps({"version": "0.1.0"}), "")
                return self.bs.CommandResult(1, "", "unexpected")

            rt = self.bs.Runtime(
                env={"PATH": ""},
                home=tmp_path,
                cwd=tmp_path,
                sys_platform="win32",
                machine="AMD64",
                which=lambda cmd, path=None: None,
                run_cmd=fake_run,
                fetch_bytes=lambda url: urls[url],
                install_dir=install_dir,
            )

            installed = self.bs.install_via_github_release(rt, tag=None, min_version="0.1.0")
            self.assertEqual(installed.install_method, "github_release")
            self.assertEqual(installed.path.name, "lysis.exe")
            self.assertEqual(installed.path.read_bytes(), fake_exe)

    def test_tier3_local_checkout_build_fallback(self) -> None:
        with tempfile.TemporaryDirectory(prefix="lysis_t3_") as tmp:
            tmp_path = Path(tmp)
            ws = tmp_path / "workspace"
            checkout = ws / "repos" / "lysis"
            (checkout / "cmd" / "lysis").mkdir(parents=True)
            (checkout / "go.mod").write_text("module github.com/exokomodo/lysis\n", encoding="utf-8")
            install_dir = tmp_path / "home" / ".local" / "bin"
            build_calls: list[tuple[list[str], Path | None, dict[str, str] | None]] = []

            def fake_run(argv, env, cwd, timeout):
                if argv == ["/usr/local/go/bin/go", "version"]:
                    return self.bs.CommandResult(0, "go version go1.25.0 linux/amd64\n", "")
                if argv[:2] == ["/usr/local/go/bin/go", "install"]:
                    return self.bs.CommandResult(1, "", "offline: proxy unreachable")
                if argv[:2] == ["/usr/local/go/bin/go", "build"]:
                    build_calls.append((list(argv), cwd, env))
                    out_path = Path(argv[3])
                    out_path.write_bytes(b"#!/bin/sh\necho built-locally\n")
                    return self.bs.CommandResult(0, "", "")
                if argv[1:] == ["version", "--json"]:
                    return self.bs.CommandResult(0, json.dumps({"version": "0.1.0-dev"}), "")
                return self.bs.CommandResult(1, "", f"unexpected: {argv}")

            def fake_fetch(url: str) -> bytes:
                raise self.bs.BootstrapError(f"HTTP 404 fetching {url}: Not Found")

            rt = self.bs.Runtime(
                env={
                    "PATH": "/usr/local/go/bin:/usr/bin",
                    "EXOKOMODO_WORKSPACE": str(ws),
                },
                home=tmp_path / "home",
                cwd=tmp_path,
                sys_platform="linux",
                machine="x86_64",
                which=lambda cmd, path=None: "/usr/local/go/bin/go" if cmd == "go" else None,
                run_cmd=fake_run,
                fetch_bytes=fake_fetch,
                install_dir=install_dir,
            )

            installed = self.bs.resolve_or_install_lysis(rt, min_version="0.1.0-dev")
            self.assertEqual(installed.install_method, "local_checkout")
            self.assertEqual(installed.version, "0.1.0-dev")
            self.assertEqual(installed.path, install_dir / "lysis")
            self.assertEqual(len(build_calls), 1)
            self.assertEqual(
                build_calls[0][0],
                ["/usr/local/go/bin/go", "build", "-o", str(install_dir / "lysis"), "./cmd/lysis"],
            )
            self.assertEqual(build_calls[0][1], checkout)
            self.assertEqual(build_calls[0][2]["GOTOOLCHAIN"], "go1.25.0+auto")

    def test_ensure_print_json_composes_with_organon_and_skip_organon(self) -> None:
        with tempfile.TemporaryDirectory(prefix="lysis_ensure_") as tmp:
            tmp_path = Path(tmp)
            install_dir = tmp_path / "bin"
            install_dir.mkdir()
            fake_lysis = install_dir / "lysis"
            fake_lysis.write_text("#!/bin/sh\n", encoding="utf-8")
            fake_org_bs = tmp_path / "organon_bootstrap.py"
            fake_org_bs.write_text("# stub\n", encoding="utf-8")
            seen_org_calls: list[list[str]] = []

            def fake_run(argv, env, cwd, timeout):
                if argv[0] == str(fake_lysis) and argv[1:] == ["version", "--json"]:
                    return self.bs.CommandResult(0, json.dumps({"version": "0.1.0-dev"}), "")
                if argv[0] == str(fake_lysis) and argv[1:] == ["doctor", "--json"]:
                    return self.bs.CommandResult(0, json.dumps(SAMPLE_LYSIS_DOCTOR), "")
                if len(argv) >= 3 and argv[1] == str(fake_org_bs) and argv[2] == "ensure":
                    seen_org_calls.append(list(argv))
                    return self.bs.CommandResult(
                        0,
                        json.dumps(
                            {
                                "binary_path": "/tmp/bin/organon",
                                "version": "0.1.0-dev",
                                "install_method": "detected",
                                "db_path": "/tmp/organon/state.db",
                                "visualizer_url": "http://127.0.0.1:7742/?token=secret123",
                                "mcp_config": {
                                    "command": "/tmp/bin/organon",
                                    "args": ["mcp", "--db", "/tmp/organon/state.db", "--ui"],
                                },
                                "cli_fallback_example": "/tmp/bin/organon cli graph_status --json '{\"run_id\": \"<run_id>\"}'",
                            }
                        ),
                        "",
                    )
                return self.bs.CommandResult(1, "", f"unexpected: {argv}")

            rt = self.bs.Runtime(
                env={"PATH": str(install_dir)},
                home=tmp_path,
                cwd=tmp_path,
                sys_platform="darwin",
                machine="arm64",
                which=lambda cmd, path=None: str(fake_lysis) if cmd == "lysis" else None,
                run_cmd=fake_run,
                install_dir=install_dir,
                organon_bootstrap_path=fake_org_bs,
            )

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = self.bs.main(
                    [
                        "ensure",
                        "--print-json",
                        "--workspace",
                        "/tmp/lysis-run",
                        "--db",
                        "/tmp/organon/state.db",
                        "--no-hub",
                    ],
                    rt=rt,
                )
            self.assertEqual(rc, 0)
            out = json.loads(buf.getvalue())
            self.assertEqual(out["binary_path"], str(fake_lysis))
            self.assertEqual(out["version"], "0.1.0-dev")
            self.assertEqual(out["install_method"], "detected")
            self.assertEqual(out["workspace"], "/tmp/lysis-run")
            self.assertEqual(out["db_path"], "/tmp/organon/state.db")
            self.assertEqual(out["visualizer_url"], "http://127.0.0.1:7742/?token=secret123")
            self.assertEqual(out["organon"]["status"], "ok")
            self.assertTrue(out["organon"]["ready"])
            self.assertEqual(out["adapters"]["protocol"], "lysis-adapter.v1")
            self.assertEqual(len(out["adapters"]["external_tools"]), 6)
            self.assertEqual(
                out["mcp_config"]["lysis"],
                {"command": str(fake_lysis), "args": ["mcp", "--workspace", "/tmp/lysis-run"]},
            )
            self.assertEqual(
                out["mcp_config"]["organon"],
                {
                    "command": "/tmp/bin/organon",
                    "args": ["mcp", "--db", "/tmp/organon/state.db", "--ui"],
                },
            )
            self.assertEqual(len(seen_org_calls), 1)
            self.assertIn("--no-hub", seen_org_calls[0])
            self.assertIn("--db", seen_org_calls[0])

            # Verify --skip-organon does not call organon bootstrap
            buf_skip = io.StringIO()
            with contextlib.redirect_stdout(buf_skip):
                rc_skip = self.bs.main(["ensure", "--print-json", "--skip-organon"], rt=rt)
            self.assertEqual(rc_skip, 0)
            out_skip = json.loads(buf_skip.getvalue())
            self.assertEqual(out_skip["organon"]["status"], "skipped")
            self.assertTrue(out_skip["organon"]["skipped"])
            self.assertIsNone(out_skip["mcp_config"]["organon"])
            self.assertEqual(len(seen_org_calls), 1)


if __name__ == "__main__":
    unittest.main()
