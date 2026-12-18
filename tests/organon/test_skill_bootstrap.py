#!/usr/bin/env python3
# SPDX-License-Identifier: MIT-0
# Copyright 2026 ExoKomodo
"""Unit tests for the Organon companion skill manifests, SKILL.md, and bootstrap.py."""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import stat
import subprocess
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SKILL_DIR = REPO_ROOT / "skills" / "organon"
SKILL_MD = SKILL_DIR / "SKILL.md"
BOOTSTRAP_SCRIPT = SKILL_DIR / "scripts" / "bootstrap.py"


def load_bootstrap():
    spec = importlib.util.spec_from_file_location("organon_bootstrap", BOOTSTRAP_SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    import sys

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


class OrganonManifestAndSkillTests(unittest.TestCase):
    def test_plugin_manifests_register_organon(self) -> None:
        root_manifest = json.loads((REPO_ROOT / "plugin.json").read_text(encoding="utf-8"))
        claude_manifest = json.loads((REPO_ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))

        bs = load_bootstrap()
        for manifest in (root_manifest, claude_manifest):
            self.assertEqual(manifest["name"], "exokomodo-skills")
            self.assertTrue(bs.version_satisfies(manifest["version"], "0.2.0"))
            self.assertEqual(manifest["license"], "MIT-0")
            self.assertIn("./skills/organon", manifest["skills"])
            self.assertIn("Organon", manifest["description"])

        for kw in ("work-graph", "mcp", "workflow", "cycles", "orchestration"):
            self.assertIn(kw, claude_manifest["keywords"])

    def test_skill_markdown_frontmatter_and_playbook(self) -> None:
        self.assertTrue(SKILL_MD.is_file(), f"Missing {SKILL_MD}")
        text = SKILL_MD.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\n"))
        parts = text.split("---\n", 2)
        self.assertGreaterEqual(len(parts), 3, "Missing closing YAML frontmatter delimiter")
        frontmatter = parts[1]
        self.assertIn("name: organon", frontmatter)
        self.assertIn("persistent directed cyclic", frontmatter)
        self.assertIn("Automatically installs organon on the spot if missing.", frontmatter)

        required_snippets = [
            "bootstrap.py ensure --print-json",
            "bootstrap.py doctor --json",
            "cli <tool_name> --json",
            "graph_submit",
            "on_fail",
            "max_traversals",
            "visualizer_url",
            "graph_next_work",
            "node_claim",
            "node_progress",
            "node_complete",
            "node_fail",
            "graph_expand",
            "state_schema",
            "gate_resolve",
            "waiting_gate",
            "isolation_policy",
            "compartment",
            "session_id",
            "reads_state",
            "writes_state",
            "organon://runs",
            "organon://runs/{run_id}/summary",
            "locked_topology",
            "ERR_TOPOLOGY_LOCKED",
            "validators",
            "--allow-local-validators",
            "--file",
            "examples/locked-validated-workflow.json",
            "examples/demo-workflow.json",
            "Test Workflow Prompt",
        ]
        for snippet in required_snippets:
            self.assertIn(snippet, text, f"SKILL.md missing required section/token: {snippet}")

    def test_locked_validated_workflow_example_schema(self) -> None:
        locked_path = SKILL_DIR / "examples" / "locked-validated-workflow.json"
        self.assertTrue(locked_path.is_file(), f"Missing {locked_path}")
        payload = json.loads(locked_path.read_text(encoding="utf-8"))
        self.assertTrue(payload["locked_topology"])
        self.assertEqual(payload["metadata"]["license"], "CC0-1.0")
        verify_nodes = [n for n in payload["nodes"] if n["id"] == "verify"]
        self.assertEqual(len(verify_nodes), 1)
        validator_kinds = {v["kind"] for v in verify_nodes[0]["validators"]}
        self.assertEqual(validator_kinds, {"command", "shell", "file_exists", "file_contains"})
        self.assertTrue(any(e["kind"] == "on_fail" and e["max_traversals"] >= 1 for e in payload["edges"]))
        self.assertTrue(any(n["kind"] == "gate" for n in payload["nodes"]))

    def test_demo_workflow_example_is_valid_cyclic_graph(self) -> None:
        demo_path = SKILL_DIR / "examples" / "demo-workflow.json"
        self.assertTrue(demo_path.is_file(), f"Missing {demo_path}")
        demo = json.loads(demo_path.read_text(encoding="utf-8"))
        submit = demo["submit"]
        expand = demo["expand"]
        self.assertEqual(submit["graph_id"], "organon-skill-demo")
        node_ids = {n["id"] for n in submit["nodes"]}
        self.assertTrue({"discover", "fanout_work", "sg_parser", "join_checks", "gate_release", "publish"}.issubset(node_ids))
        self.assertEqual(expand["parent_node_id"], "sg_parser")
        self.assertTrue(any(e["kind"] == "on_fail" and e["max_traversals"] >= 1 for e in expand["edges"]))


class SemVerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.bs = load_bootstrap()

    def test_semver_ordering_and_prerelease_handling(self) -> None:
        self.assertTrue(self.bs.version_satisfies("0.1.0-dev", "0.1.0-dev"))
        self.assertTrue(self.bs.version_satisfies("0.1.0", "0.1.0-dev"))
        self.assertTrue(self.bs.version_satisfies("v0.1.0+abc123", "0.1.0"))
        self.assertTrue(self.bs.version_satisfies("0.2.0-rc.1", "0.1.0"))
        self.assertTrue(self.bs.version_satisfies("0.1.0-rc.10", "0.1.0-rc.2"))

        self.assertFalse(self.bs.version_satisfies("0.0.9", "0.1.0-dev"))
        self.assertFalse(self.bs.version_satisfies("0.1.0-alpha", "0.1.0-dev"))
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
        with tempfile.TemporaryDirectory(prefix="organon_doc_") as tmp:
            home = Path(tmp) / "home"
            install_dir = home / ".local" / "bin"
            install_dir.mkdir(parents=True)
            fake_bin = install_dir / "organon"
            fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")

            def fake_run(argv, env, cwd, timeout):
                if argv[1:] == ["version", "--json"]:
                    return self.bs.CommandResult(0, json.dumps({"version": "0.1.0-dev"}), "")
                if argv[1] == "doctor":
                    return self.bs.CommandResult(
                        0,
                        json.dumps(
                            {
                                "status": "ok",
                                "version": "0.1.0-dev",
                                "paths": {"db_path": "/tmp/test/state.db"},
                                "hub": {"visualizer_url": "http://127.0.0.1:7742/?token=abc"},
                            }
                        ),
                        "",
                    )
                if argv[0] == "/usr/bin/go" and argv[1] == "version":
                    return self.bs.CommandResult(0, "go version go1.25.0 darwin/arm64\n", "")
                return self.bs.CommandResult(1, "", "unexpected command")

            rt = self.bs.Runtime(
                env={"PATH": "/usr/bin"},
                home=home,
                cwd=Path(tmp),
                sys_platform="darwin",
                machine="arm64",
                which=lambda cmd, path=None: "/usr/bin/go" if cmd == "go" else None,
                run_cmd=fake_run,
                install_dir=install_dir,
            )

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = self.bs.main(["doctor", "--json"], rt=rt)
            self.assertEqual(rc, 0)
            report = json.loads(buf.getvalue())
            self.assertEqual(report["status"], "ok")
            self.assertTrue(report["binary"]["found"])
            self.assertEqual(report["binary"]["version"], "0.1.0-dev")
            self.assertEqual(report["db_path"], "/tmp/test/state.db")
            self.assertEqual(report["visualizer_url"], "http://127.0.0.1:7742/?token=abc")

            # Now remove binary -> missing
            fake_bin.unlink()
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                rc2 = self.bs.main(["doctor", "--json"], rt=rt)
            self.assertEqual(rc2, 1)
            report2 = json.loads(buf2.getvalue())
            self.assertEqual(report2["status"], "missing")
            self.assertFalse(report2["binary"]["found"])

    def test_tier1_go_install_and_symlink_into_local_bin(self) -> None:
        with tempfile.TemporaryDirectory(prefix="organon_t1_") as tmp:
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
                    built = gopath / "bin" / "organon"
                    built.write_bytes(b"#!/bin/sh\necho organon\n")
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
            self.assertEqual(installed.path, install_dir / "organon")
            self.assertTrue(installed.path.exists())

            install_calls = [c for c in calls if len(c[0]) >= 2 and c[0][1] == "install"]
            self.assertEqual(len(install_calls), 1)
            self.assertEqual(install_calls[0][0][2], "github.com/exokomodo/organon/cmd/organon@v0.1.0")
            self.assertEqual(install_calls[0][1]["GOTOOLCHAIN"], "go1.25.0+auto")

    def test_tier2_github_release_tar_gz_checksum_pass_and_tamper_rejection(self) -> None:
        with tempfile.TemporaryDirectory(prefix="organon_t2_") as tmp:
            tmp_path = Path(tmp)
            home = tmp_path / "home"
            install_dir = home / ".local" / "bin"

            fake_binary = b"#!/bin/sh\necho fake-organon-binary\n"
            archive_bytes = make_tar_gz({"organon_0.1.0_darwin_arm64/organon": fake_binary})
            valid_sha = hashlib.sha256(archive_bytes).hexdigest()
            asset_name = "organon_0.1.0_darwin_arm64.tar.gz"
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
            self.assertEqual(installed.path, install_dir / "organon")
            self.assertEqual(installed.path.read_bytes(), fake_binary)
            mode = stat.S_IMODE(installed.path.stat().st_mode)
            self.assertEqual(mode, 0o755)

            # Now tamper with one byte in the downloaded archive and verify strict rejection.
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
                self.bs.resolve_or_install_organon(rt_bad, min_version="0.1.0-dev", tag=tag)
            self.assertIn("SHA-256 checksum mismatch", str(ctx.exception))
            self.assertFalse((install_dir_tampered / "organon").exists())

    def test_tier2_github_release_windows_zip_checksum_pass(self) -> None:
        with tempfile.TemporaryDirectory(prefix="organon_t2_win_") as tmp:
            tmp_path = Path(tmp)
            install_dir = tmp_path / "bin"
            fake_exe = b"MZ-fake-windows-organon"
            zip_bytes = make_zip({"organon.exe": fake_exe})
            valid_sha = hashlib.sha256(zip_bytes).hexdigest()
            asset_name = "organon_0.1.0_windows_amd64.zip"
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
            self.assertEqual(installed.path.name, "organon.exe")
            self.assertEqual(installed.path.read_bytes(), fake_exe)

    def test_tier3_local_checkout_build_fallback(self) -> None:
        with tempfile.TemporaryDirectory(prefix="organon_t3_") as tmp:
            tmp_path = Path(tmp)
            ws = tmp_path / "workspace"
            checkout = ws / "repos" / "organon"
            (checkout / "cmd" / "organon").mkdir(parents=True)
            (checkout / "go.mod").write_text("module github.com/exokomodo/organon\n", encoding="utf-8")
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

            installed = self.bs.resolve_or_install_organon(rt, min_version="0.1.0-dev")
            self.assertEqual(installed.install_method, "local_checkout")
            self.assertEqual(installed.version, "0.1.0-dev")
            self.assertEqual(installed.path, install_dir / "organon")
            self.assertEqual(len(build_calls), 1)
            self.assertEqual(build_calls[0][0], ["/usr/local/go/bin/go", "build", "-o", str(install_dir / "organon"), "./cmd/organon"])
            self.assertEqual(build_calls[0][1], checkout)
            self.assertEqual(build_calls[0][2]["GOTOOLCHAIN"], "go1.25.0+auto")

    def test_ensure_print_json_emits_mcp_config_and_visualizer_url(self) -> None:
        with tempfile.TemporaryDirectory(prefix="organon_ensure_") as tmp:
            tmp_path = Path(tmp)
            install_dir = tmp_path / "bin"
            install_dir.mkdir()
            fake_bin = install_dir / "organon"
            fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")

            def fake_run(argv, env, cwd, timeout):
                if argv[1:] == ["version", "--json"]:
                    return self.bs.CommandResult(0, json.dumps({"version": "0.1.0-dev"}), "")
                if argv[1:3] == ["hub", "ensure"]:
                    return self.bs.CommandResult(
                        0,
                        json.dumps(
                            {
                                "pid": 4242,
                                "port": 7742,
                                "base_url": "http://127.0.0.1:7742",
                                "visualizer_url": "http://127.0.0.1:7742/?token=secret123",
                                "db_path": "/tmp/organon/state.db",
                                "reused": False,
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
                which=lambda cmd, path=None: str(fake_bin) if cmd == "organon" else None,
                run_cmd=fake_run,
                install_dir=install_dir,
            )

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = self.bs.main(["ensure", "--print-json", "--db", "/tmp/organon/state.db"], rt=rt)
            self.assertEqual(rc, 0)
            out = json.loads(buf.getvalue())
            self.assertEqual(out["binary_path"], str(fake_bin))
            self.assertEqual(out["version"], "0.1.0-dev")
            self.assertEqual(out["install_method"], "detected")
            self.assertEqual(out["db_path"], "/tmp/organon/state.db")
            self.assertEqual(out["visualizer_url"], "http://127.0.0.1:7742/?token=secret123")
            self.assertEqual(
                out["mcp_config"],
                {
                    "command": str(fake_bin),
                    "args": ["mcp", "--db", "/tmp/organon/state.db", "--ui"],
                },
            )
            self.assertIn("cli graph_status", out["cli_fallback_example"])
            self.assertIn("--db /tmp/organon/state.db", out["cli_fallback_example"])
            self.assertFalse(out["allow_local_validators"])

    def test_ensure_allow_local_validators_propagates_to_hub_and_mcp_config(self) -> None:
        with tempfile.TemporaryDirectory(prefix="organon_ensure_val_") as tmp:
            tmp_path = Path(tmp)
            install_dir = tmp_path / "bin"
            install_dir.mkdir()
            fake_bin = install_dir / "organon"
            fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
            hub_calls: list[list[str]] = []

            def fake_run(argv, env, cwd, timeout):
                if argv[1:] == ["version", "--json"]:
                    return self.bs.CommandResult(0, json.dumps({"version": "0.1.0-dev"}), "")
                if argv[1:3] == ["hub", "ensure"]:
                    hub_calls.append(list(argv))
                    return self.bs.CommandResult(
                        0,
                        json.dumps(
                            {
                                "pid": 5252,
                                "port": 7742,
                                "base_url": "http://127.0.0.1:7742",
                                "visualizer_url": "http://127.0.0.1:7742/?token=secret456",
                                "db_path": "/tmp/organon/state.db",
                                "reused": False,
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
                which=lambda cmd, path=None: str(fake_bin) if cmd == "organon" else None,
                run_cmd=fake_run,
                install_dir=install_dir,
            )

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = self.bs.main(
                    ["ensure", "--print-json", "--allow-local-validators", "--db", "/tmp/organon/state.db"],
                    rt=rt,
                )
            self.assertEqual(rc, 0)
            out = json.loads(buf.getvalue())
            self.assertTrue(out["allow_local_validators"])
            self.assertEqual(len(hub_calls), 1)
            self.assertIn("--allow-local-validators", hub_calls[0])
            self.assertEqual(
                out["mcp_config"]["args"],
                ["mcp", "--db", "/tmp/organon/state.db", "--ui", "--allow-local-validators"],
            )


if __name__ == "__main__":
    unittest.main()
