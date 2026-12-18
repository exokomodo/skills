#!/usr/bin/env python3
# SPDX-License-Identifier: MIT-0
# Copyright 2026 ExoKomodo
"""Zero-dependency Python 3.11+ detector, installer, and doctor for Organon."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import io
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

MIN_VERSION = "0.1.0-dev"
MIN_GO_VERSION = (1, 24)
DEFAULT_GO_TOOLCHAIN = "go1.25.0+auto"
GO_MODULE_TARGET = "github.com/exokomodo/organon/cmd/organon"
GITHUB_RELEASES_BASE = "https://github.com/exokomodo/organon/releases/download"
GITHUB_LATEST_RELEASE_API = "https://api.github.com/repos/exokomodo/organon/releases/latest"

SUPPORTED_TARGETS: frozenset[tuple[str, str]] = frozenset(
    {
        ("darwin", "arm64"),
        ("darwin", "amd64"),
        ("linux", "arm64"),
        ("linux", "amd64"),
        ("windows", "amd64"),
    }
)

_SEMVER_RE = re.compile(
    r"^[vV]?(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    r"(?:-(?P<prerelease>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+(?P<build>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)
_GO_VERSION_RE = re.compile(r"\bgo(\d+)\.(\d+)(?:\.(\d+))?")
_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class BootstrapError(RuntimeError):
    """Base error for organon bootstrap resolution failures."""


class ChecksumError(BootstrapError):
    """Raised when a downloaded release artifact fails SHA-256 verification."""


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str


@dataclass(frozen=True)
class SemVer:
    major: int
    minor: int
    patch: int
    prerelease: tuple[int | str, ...] = ()
    raw: str = ""


@dataclass(frozen=True)
class DetectedBinary:
    path: Path
    version: str


@dataclass(frozen=True)
class InstalledBinary:
    path: Path
    version: str
    install_method: str  # detected | go_install | github_release | local_checkout


def _default_which(cmd: str, path: str | None = None) -> str | None:
    return shutil.which(cmd, path=path)


def _default_run_cmd(
    argv: list[str],
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
    timeout: float | None = 180.0,
) -> CommandResult:
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            env=env,
            cwd=str(cwd) if cwd is not None else None,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        return CommandResult(returncode=127, stdout="", stderr=str(exc))
    except subprocess.TimeoutExpired as exc:
        return CommandResult(
            returncode=124,
            stdout=exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or ""),
            stderr=f"command timed out after {timeout}s: {' '.join(argv)}",
        )
    except OSError as exc:
        return CommandResult(returncode=1, stdout="", stderr=str(exc))
    return CommandResult(returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)


def _default_fetch_bytes(url: str) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "exokomodo-organon-bootstrap/0.2.0",
            "Accept": "application/octet-stream, application/vnd.github+json, text/plain",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        raise BootstrapError(f"HTTP {exc.code} fetching {url}: {exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise BootstrapError(f"network error fetching {url}: {exc.reason}") from exc


@dataclass
class Runtime:
    """Injectable environment, filesystem, subprocess, and HTTP hooks for testability."""

    env: dict[str, str] = field(default_factory=lambda: dict(os.environ))
    home: Path = field(default_factory=Path.home)
    cwd: Path = field(default_factory=Path.cwd)
    sys_platform: str = field(default_factory=lambda: sys.platform)
    machine: str = field(default_factory=platform.machine)
    which: Callable[[str, str | None], str | None] = _default_which
    run_cmd: Callable[
        [list[str], dict[str, str] | None, Path | None, float | None], CommandResult
    ] = _default_run_cmd
    fetch_bytes: Callable[[str], bytes] = _default_fetch_bytes
    install_dir: Path | None = None

    def resolved_install_dir(self) -> Path:
        if self.install_dir is not None:
            return self.install_dir
        return self.home / ".local" / "bin"


def binary_name(sys_platform: str) -> str:
    """Return the platform-specific organon executable filename."""
    return "organon.exe" if sys_platform.lower().startswith("win") else "organon"


def parse_semver(raw: str) -> SemVer:
    """Parse a SemVer 2.0.0 string (optional leading 'v', optional prerelease/build)."""
    text = raw.strip()
    match = _SEMVER_RE.match(text)
    if not match:
        raise ValueError(f"invalid SemVer string: {raw!r}")
    pre_raw = match.group("prerelease")
    pre_parts: list[int | str] = []
    if pre_raw:
        for part in pre_raw.split("."):
            if part.isdigit():
                pre_parts.append(int(part))
            else:
                pre_parts.append(part)
    return SemVer(
        major=int(match.group("major")),
        minor=int(match.group("minor")),
        patch=int(match.group("patch")),
        prerelease=tuple(pre_parts),
        raw=text,
    )


def compare_semver(a: SemVer, b: SemVer) -> int:
    """Compare two SemVer values according to SemVer 2.0.0 precedence (-1, 0, or 1)."""
    core_a = (a.major, a.minor, a.patch)
    core_b = (b.major, b.minor, b.patch)
    if core_a != core_b:
        return -1 if core_a < core_b else 1

    if not a.prerelease and not b.prerelease:
        return 0
    if not a.prerelease and b.prerelease:
        return 1
    if a.prerelease and not b.prerelease:
        return -1

    for id_a, id_b in zip(a.prerelease, b.prerelease):
        if id_a == id_b:
            continue
        if isinstance(id_a, int) and isinstance(id_b, int):
            return -1 if id_a < id_b else 1
        if isinstance(id_a, int) and isinstance(id_b, str):
            return -1
        if isinstance(id_a, str) and isinstance(id_b, int):
            return 1
        return -1 if str(id_a) < str(id_b) else 1

    if len(a.prerelease) != len(b.prerelease):
        return -1 if len(a.prerelease) < len(b.prerelease) else 1
    return 0


def version_satisfies(found: str, min_version: str = MIN_VERSION) -> bool:
    """Return True if `found` is a valid SemVer >= `min_version`."""
    try:
        return compare_semver(parse_semver(found), parse_semver(min_version)) >= 0
    except ValueError:
        return False


def detect_target(sys_platform: str, machine: str) -> tuple[str, str]:
    """Map Python platform strings to supported Organon (goos, goarch) release targets."""
    plat = sys_platform.lower()
    if plat == "darwin":
        goos = "darwin"
    elif plat.startswith("linux"):
        goos = "linux"
    elif plat in {"win32", "cygwin", "msys"} or plat.startswith("win"):
        goos = "windows"
    else:
        raise BootstrapError(f"unsupported operating system for prebuilt release: {sys_platform!r}")

    arch_raw = machine.lower()
    if arch_raw in {"arm64", "aarch64"}:
        goarch = "arm64"
    elif arch_raw in {"x86_64", "amd64", "x64"}:
        goarch = "amd64"
    else:
        raise BootstrapError(f"unsupported CPU architecture for prebuilt release: {machine!r}")

    target = (goos, goarch)
    if target not in SUPPORTED_TARGETS:
        raise BootstrapError(f"unsupported prebuilt release target: {goos}/{goarch}")
    return target


def parse_go_version(output: str) -> tuple[int, int, int] | None:
    """Extract (major, minor, patch) from `go version` output."""
    match = _GO_VERSION_RE.search(output)
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3) or 0))


def probe_organon_version(binary_path: Path, rt: Runtime) -> str | None:
    """Run `<binary> version --json` and return the version string if valid."""
    res = rt.run_cmd([str(binary_path), "version", "--json"], rt.env, None, 15.0)
    if res.returncode != 0:
        return None
    stdout = res.stdout.strip()
    if not stdout:
        return None
    try:
        data = json.loads(stdout)
        if isinstance(data, dict) and isinstance(data.get("version"), str) and data["version"].strip():
            return data["version"].strip()
    except json.JSONDecodeError:
        # Fallback if a custom build outputs plain `organon <ver> ...`
        parts = stdout.split()
        if len(parts) >= 2 and parts[0].lower() == "organon":
            return parts[1].strip()
    return None


def candidate_binary_paths(rt: Runtime) -> list[Path]:
    """Return ordered, deduplicated candidate locations for an existing organon binary."""
    exe = binary_name(rt.sys_platform)
    raw_candidates: list[Path] = []

    on_path = rt.which("organon", rt.env.get("PATH"))
    if on_path:
        raw_candidates.append(Path(on_path))

    gobin = rt.env.get("GOBIN", "").strip()
    if gobin:
        raw_candidates.append(Path(gobin) / exe)

    gopath = rt.env.get("GOPATH", "").strip()
    if gopath:
        for entry in gopath.split(os.pathsep):
            entry = entry.strip()
            if entry:
                raw_candidates.append(Path(entry) / "bin" / exe)

    raw_candidates.append(rt.home / "go" / "bin" / exe)
    raw_candidates.append(rt.resolved_install_dir() / exe)

    deduped: list[Path] = []
    seen: set[str] = set()
    for cand in raw_candidates:
        try:
            key = str(cand.expanduser().resolve())
        except OSError:
            key = str(cand.expanduser())
        if key not in seen:
            seen.add(key)
            deduped.append(cand.expanduser())
    return deduped


def detect_organon(
    rt: Runtime,
    min_version: str = MIN_VERSION,
) -> tuple[DetectedBinary | None, list[dict[str, Any]]]:
    """Search standard locations for organon and check SemVer >= min_version."""
    checked: list[dict[str, Any]] = []
    for cand in candidate_binary_paths(rt):
        if not cand.is_file():
            continue
        ver = probe_organon_version(cand, rt)
        satisfies = bool(ver and version_satisfies(ver, min_version))
        checked.append(
            {
                "path": str(cand),
                "version": ver,
                "satisfies_min_version": satisfies,
            }
        )
        if satisfies and ver is not None:
            return DetectedBinary(path=cand, version=ver), checked
    return None, checked


def _dir_in_path(directory: Path, path_env: str | None) -> bool:
    if not path_env:
        return False
    try:
        target = str(directory.expanduser().resolve())
    except OSError:
        target = str(directory.expanduser())
    for entry in path_env.split(os.pathsep):
        entry = entry.strip()
        if not entry:
            continue
        try:
            resolved = str(Path(entry).expanduser().resolve())
        except OSError:
            resolved = str(Path(entry).expanduser())
        if os.path.normcase(resolved) == os.path.normcase(target):
            return True
    return False


def _ensure_executable_mode(path: Path, sys_platform: str) -> None:
    if not sys_platform.lower().startswith("win"):
        os.chmod(path, 0o755)


def _link_or_copy_into_install_dir(src: Path, rt: Runtime) -> Path:
    install_dir = rt.resolved_install_dir()
    install_dir.mkdir(parents=True, exist_ok=True)
    dest = install_dir / binary_name(rt.sys_platform)
    try:
        if dest.resolve() == src.resolve():
            return dest
    except OSError:
        pass

    if dest.exists() or dest.is_symlink():
        dest.unlink()

    if rt.sys_platform.lower().startswith("win"):
        shutil.copy2(src, dest)
    else:
        try:
            os.symlink(src, dest)
        except OSError:
            shutil.copy2(src, dest)
            _ensure_executable_mode(dest, rt.sys_platform)
    return dest


def _go_env(rt: Runtime) -> dict[str, str]:
    env = dict(rt.env)
    env.setdefault("GOTOOLCHAIN", DEFAULT_GO_TOOLCHAIN)
    return env


def probe_go_toolchain(rt: Runtime) -> dict[str, Any]:
    """Check whether `go` is on PATH and meets MIN_GO_VERSION."""
    go_bin = rt.which("go", rt.env.get("PATH"))
    if not go_bin:
        return {
            "found": False,
            "path": None,
            "version": None,
            "satisfies_min_go": False,
        }
    res = rt.run_cmd([go_bin, "version"], _go_env(rt), None, 30.0)
    if res.returncode != 0:
        return {
            "found": True,
            "path": go_bin,
            "version": None,
            "satisfies_min_go": False,
            "error": res.stderr.strip() or res.stdout.strip(),
        }
    parsed = parse_go_version(res.stdout)
    satisfies = bool(parsed and (parsed[0], parsed[1]) >= MIN_GO_VERSION)
    ver_str = f"{parsed[0]}.{parsed[1]}.{parsed[2]}" if parsed else None
    return {
        "found": True,
        "path": go_bin,
        "version": ver_str,
        "satisfies_min_go": satisfies,
    }


def install_via_go(
    rt: Runtime,
    tag: str | None = None,
    min_version: str = MIN_VERSION,
) -> InstalledBinary:
    """Tier 1: Install organon via `go install github.com/exokomodo/organon/cmd/organon@<tag|latest>`."""
    go_info = probe_go_toolchain(rt)
    if not go_info["found"]:
        raise BootstrapError("Tier 1 (go install) skipped: `go` not found on PATH")
    if not go_info["satisfies_min_go"]:
        raise BootstrapError(
            f"Tier 1 (go install) skipped: found Go {go_info['version'] or 'unknown'}, "
            f"requires >= {MIN_GO_VERSION[0]}.{MIN_GO_VERSION[1]}"
        )

    go_bin = str(go_info["path"])
    env = _go_env(rt)
    ref = tag.strip() if tag and tag.strip() else "latest"
    target = f"{GO_MODULE_TARGET}@{ref}"

    install_res = rt.run_cmd([go_bin, "install", target], env, None, 300.0)
    if install_res.returncode != 0:
        detail = (install_res.stderr or install_res.stdout).strip()
        raise BootstrapError(f"Tier 1 (`go install {target}`) failed: {detail}")

    exe = binary_name(rt.sys_platform)
    bin_dirs: list[Path] = []
    gobin_res = rt.run_cmd([go_bin, "env", "GOBIN"], env, None, 15.0)
    if gobin_res.returncode == 0 and gobin_res.stdout.strip():
        bin_dirs.append(Path(gobin_res.stdout.strip()))
    elif rt.env.get("GOBIN", "").strip():
        bin_dirs.append(Path(rt.env["GOBIN"].strip()))

    gopath_res = rt.run_cmd([go_bin, "env", "GOPATH"], env, None, 15.0)
    gopath_val = gopath_res.stdout.strip() if gopath_res.returncode == 0 else rt.env.get("GOPATH", "").strip()
    if gopath_val:
        for entry in gopath_val.split(os.pathsep):
            entry = entry.strip()
            if entry:
                bin_dirs.append(Path(entry) / "bin")
    bin_dirs.append(rt.home / "go" / "bin")

    installed_path: Path | None = None
    for bdir in bin_dirs:
        cand = bdir.expanduser() / exe
        if cand.is_file():
            installed_path = cand
            break

    if installed_path is None:
        raise BootstrapError(
            f"Tier 1 (`go install {target}`) completed but {exe} was not found in: "
            + ", ".join(str(d) for d in bin_dirs)
        )

    final_path = installed_path
    if not _dir_in_path(installed_path.parent, rt.env.get("PATH")):
        final_path = _link_or_copy_into_install_dir(installed_path, rt)

    ver = probe_organon_version(final_path, rt)
    if not ver or not version_satisfies(ver, min_version):
        raise BootstrapError(
            f"Tier 1 installed {final_path}, but version {ver!r} does not satisfy >= {min_version}"
        )

    return InstalledBinary(path=final_path, version=ver, install_method="go_install")


def parse_checksums(text: str) -> dict[str, str]:
    """Parse a sha256sum-formatted `checksums.txt` into {filename: lowercase_hex_sha256}."""
    checksums: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        digest, filename = parts[0].strip(), parts[1].strip()
        if filename.startswith("*"):
            filename = filename[1:]
        if filename.startswith("./"):
            filename = filename[2:]
        if _SHA256_HEX_RE.match(digest) and filename:
            checksums[filename] = digest.lower()
    return checksums


def verify_sha256(payload: bytes, expected_hex: str, label: str = "artifact") -> str:
    """Strictly verify SHA-256 digest of payload; raise ChecksumError on mismatch."""
    expected = expected_hex.strip().lower()
    if not _SHA256_HEX_RE.match(expected):
        raise ChecksumError(f"invalid expected SHA-256 digest for {label}: {expected_hex!r}")
    actual = hashlib.sha256(payload).hexdigest().lower()
    if not hmac.compare_digest(actual, expected):
        raise ChecksumError(
            f"SHA-256 checksum mismatch for {label}: expected {expected}, got {actual}"
        )
    return actual


def select_release_asset(
    checksums: dict[str, str],
    tag: str,
    goos: str,
    goarch: str,
) -> tuple[str, str]:
    """Select the release archive filename and expected SHA-256 from parsed checksums.txt."""
    ext = ".zip" if goos == "windows" else ".tar.gz"
    ver_no_v = tag[1:] if tag.startswith(("v", "V")) else tag
    candidates = [
        f"organon_{ver_no_v}_{goos}_{goarch}{ext}",
        f"organon_{tag}_{goos}_{goarch}{ext}",
        f"organon_{goos}_{goarch}{ext}",
        f"organon-{ver_no_v}-{goos}-{goarch}{ext}",
        f"organon-{goos}-{goarch}{ext}",
    ]
    for name in candidates:
        if name in checksums:
            return name, checksums[name]

    # Fallback: match any archive containing both goos and goarch with the right extension.
    pattern = re.compile(rf"^organon[._-].*{re.escape(goos)}[._-]{re.escape(goarch)}{re.escape(ext)}$")
    for name, digest in sorted(checksums.items()):
        if pattern.match(name):
            return name, digest

    raise BootstrapError(
        f"no release archive for {goos}/{goarch} ({ext}) found in checksums.txt "
        f"(available: {', '.join(sorted(checksums)) or 'none'})"
    )


def _extract_binary_bytes(archive_bytes: bytes, asset_name: str, exe_name: str) -> bytes:
    """Safely extract the organon executable bytes from a .tar.gz or .zip archive."""
    if asset_name.endswith(".zip"):
        try:
            with zipfile.ZipFile(io.BytesIO(archive_bytes), "r") as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    if Path(info.filename).name == exe_name:
                        return zf.read(info)
        except zipfile.BadZipFile as exc:
            raise BootstrapError(f"corrupt zip archive {asset_name}: {exc}") from exc
        raise BootstrapError(f"executable {exe_name!r} not found inside {asset_name}")

    if asset_name.endswith((".tar.gz", ".tgz")):
        try:
            with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as tf:
                for member in tf.getmembers():
                    if not member.isfile():
                        continue
                    if Path(member.name).name == exe_name:
                        extracted = tf.extractfile(member)
                        if extracted is not None:
                            return extracted.read()
        except tarfile.TarError as exc:
            raise BootstrapError(f"corrupt tar.gz archive {asset_name}: {exc}") from exc
        raise BootstrapError(f"executable {exe_name!r} not found inside {asset_name}")

    raise BootstrapError(f"unsupported release archive format: {asset_name}")


def _write_binary_atomically(binary_bytes: bytes, dest: Path, sys_platform: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".organon-tmp-", dir=str(dest.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(binary_bytes)
        _ensure_executable_mode(tmp_path, sys_platform)
        os.replace(tmp_path, dest)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def resolve_release_tag(rt: Runtime, tag: str | None) -> str:
    """Resolve explicit tag or query GitHub Releases latest API."""
    if tag and tag.strip() and tag.strip().lower() != "latest":
        return tag.strip()
    raw = rt.fetch_bytes(GITHUB_LATEST_RELEASE_API)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BootstrapError(f"invalid JSON from {GITHUB_LATEST_RELEASE_API}: {exc}") from exc
    tag_name = payload.get("tag_name") if isinstance(payload, dict) else None
    if not isinstance(tag_name, str) or not tag_name.strip():
        raise BootstrapError(f"GitHub latest release response missing tag_name: {GITHUB_LATEST_RELEASE_API}")
    return tag_name.strip()


def install_via_github_release(
    rt: Runtime,
    tag: str | None = None,
    min_version: str = MIN_VERSION,
) -> InstalledBinary:
    """Tier 2: Download prebuilt GitHub Release archive, strictly verify SHA-256, and install."""
    goos, goarch = detect_target(rt.sys_platform, rt.machine)
    release_tag = resolve_release_tag(rt, tag)

    checksums_url = f"{GITHUB_RELEASES_BASE}/{release_tag}/checksums.txt"
    checksums_raw = rt.fetch_bytes(checksums_url).decode("utf-8", errors="replace")
    checksums = parse_checksums(checksums_raw)
    if not checksums:
        raise BootstrapError(f"no valid SHA-256 entries found in {checksums_url}")

    asset_name, expected_sha256 = select_release_asset(checksums, release_tag, goos, goarch)
    asset_url = f"{GITHUB_RELEASES_BASE}/{release_tag}/{asset_name}"
    archive_bytes = rt.fetch_bytes(asset_url)

    # Strictly verify SHA-256 BEFORE extracting or writing anything to disk.
    verify_sha256(archive_bytes, expected_sha256, label=asset_name)

    exe_name = binary_name(rt.sys_platform)
    binary_bytes = _extract_binary_bytes(archive_bytes, asset_name, exe_name)

    dest = rt.resolved_install_dir() / exe_name
    _write_binary_atomically(binary_bytes, dest, rt.sys_platform)

    ver = probe_organon_version(dest, rt)
    if not ver or not version_satisfies(ver, min_version):
        raise BootstrapError(
            f"Tier 2 installed {dest} from {asset_url}, but version {ver!r} does not satisfy >= {min_version}"
        )

    return InstalledBinary(path=dest, version=ver, install_method="github_release")


def discover_local_checkouts(rt: Runtime) -> list[Path]:
    """Search known ExoKomodo workspace and sibling paths for a local organon Go checkout."""
    raw_dirs: list[Path] = []

    ws_env = rt.env.get("EXOKOMODO_WORKSPACE", "").strip()
    if ws_env:
        ws_path = Path(ws_env).expanduser()
        raw_dirs.append(ws_path / "repos" / "organon")
        raw_dirs.append(ws_path.parent / "organon")

    cwd = rt.cwd.expanduser()
    raw_dirs.extend(
        [
            cwd,
            cwd / "repos" / "organon",
            cwd.parent / "organon",
            cwd.parent / "repos" / "organon",
        ]
    )

    # Check relative to this script (e.g., .../exokomodo/skills/skills/organon/scripts/bootstrap.py)
    script_root = Path(__file__).resolve()
    for ancestor in script_root.parents:
        if (ancestor / "organon" / "cmd" / "organon").is_dir():
            raw_dirs.append(ancestor / "organon")
        if (ancestor / "workspace" / "repos" / "organon" / "cmd" / "organon").is_dir():
            raw_dirs.append(ancestor / "workspace" / "repos" / "organon")

    raw_dirs.extend(
        [
            rt.home / "github.com" / "exokomodo" / "organon",
            rt.home / "github.com" / "exokomodo" / "workspace" / "repos" / "organon",
        ]
    )

    found: list[Path] = []
    seen: set[str] = set()
    for candidate in raw_dirs:
        if not ((candidate / "go.mod").is_file() and (candidate / "cmd" / "organon").is_dir()):
            continue
        try:
            key = str(candidate.resolve())
        except OSError:
            key = str(candidate)
        if key not in seen:
            seen.add(key)
            found.append(candidate)
    return found


def install_via_local_checkout(
    rt: Runtime,
    min_version: str = MIN_VERSION,
) -> InstalledBinary:
    """Tier 3: Build organon locally from a workspace/sibling checkout using `go build`."""
    checkouts = discover_local_checkouts(rt)
    if not checkouts:
        raise BootstrapError("Tier 3 (local checkout) skipped: no local organon checkout found")

    go_info = probe_go_toolchain(rt)
    if not go_info["found"]:
        raise BootstrapError("Tier 3 (local checkout) skipped: `go` not found on PATH")
    if not go_info["satisfies_min_go"]:
        raise BootstrapError(
            f"Tier 3 (local checkout) skipped: found Go {go_info['version'] or 'unknown'}, "
            f"requires >= {MIN_GO_VERSION[0]}.{MIN_GO_VERSION[1]}"
        )

    go_bin = str(go_info["path"])
    env = _go_env(rt)
    install_dir = rt.resolved_install_dir()
    install_dir.mkdir(parents=True, exist_ok=True)
    dest = install_dir / binary_name(rt.sys_platform)

    errors: list[str] = []
    for checkout in checkouts:
        res = rt.run_cmd(
            [go_bin, "build", "-o", str(dest), "./cmd/organon"],
            env,
            checkout,
            300.0,
        )
        if res.returncode != 0:
            detail = (res.stderr or res.stdout).strip()
            errors.append(f"{checkout}: {detail}")
            continue
        if dest.is_file():
            _ensure_executable_mode(dest, rt.sys_platform)
        ver = probe_organon_version(dest, rt)
        if ver and version_satisfies(ver, min_version):
            return InstalledBinary(path=dest, version=ver, install_method="local_checkout")
        errors.append(f"{checkout}: built binary version {ver!r} does not satisfy >= {min_version}")

    raise BootstrapError("Tier 3 (local checkout) failed: " + "; ".join(errors))


def resolve_or_install_organon(
    rt: Runtime,
    min_version: str = MIN_VERSION,
    tag: str | None = None,
) -> InstalledBinary:
    """Run the deterministic detection + 3-tier installation chain."""
    effective_min = min_version
    if tag and tag.strip().lower() != "latest":
        try:
            if compare_semver(parse_semver(tag), parse_semver(min_version)) > 0:
                effective_min = tag.strip()
        except ValueError:
            pass

    detected, _ = detect_organon(rt, min_version=effective_min)
    if detected is not None:
        return InstalledBinary(
            path=detected.path,
            version=detected.version,
            install_method="detected",
        )

    tier_errors: list[str] = []

    try:
        return install_via_go(rt, tag=tag, min_version=effective_min)
    except BootstrapError as exc:
        tier_errors.append(str(exc))

    try:
        return install_via_github_release(rt, tag=tag, min_version=effective_min)
    except ChecksumError:
        # Never silently fall past a SHA-256 tamper failure.
        raise
    except BootstrapError as exc:
        tier_errors.append(str(exc))

    try:
        return install_via_local_checkout(rt, min_version=effective_min)
    except BootstrapError as exc:
        tier_errors.append(str(exc))

    joined = "\n  - ".join(tier_errors)
    raise BootstrapError(
        "Unable to locate or install organon (all resolution tiers failed):\n"
        f"  - {joined}\n"
        "Remediation: install Go >= 1.24, ensure network access to GitHub Releases, "
        "or clone https://github.com/exokomodo/organon and set EXOKOMODO_WORKSPACE."
    )


def _run_organon_hub_ensure(
    binary_path: Path,
    rt: Runtime,
    db_path: str | None = None,
    allow_local_validators: bool = False,
) -> tuple[str | None, str | None]:
    argv = [str(binary_path), "hub", "ensure"]
    if db_path:
        argv.extend(["--db", db_path])
    if allow_local_validators:
        argv.append("--allow-local-validators")
    argv.append("--json")
    res = rt.run_cmd(argv, rt.env, rt.cwd, 30.0)
    if res.returncode != 0:
        detail = (res.stderr or res.stdout).strip()
        raise BootstrapError(f"`organon hub ensure` failed: {detail}")
    try:
        data = json.loads(res.stdout)
    except json.JSONDecodeError as exc:
        raise BootstrapError(f"`organon hub ensure --json` returned invalid JSON: {exc}") from exc
    resolved_db = data.get("db_path") if isinstance(data, dict) else None
    visualizer_url = data.get("visualizer_url") if isinstance(data, dict) else None
    return resolved_db or db_path, visualizer_url


def _run_organon_doctor(
    binary_path: Path,
    rt: Runtime,
    db_path: str | None = None,
) -> dict[str, Any] | None:
    argv = [str(binary_path), "doctor"]
    if db_path:
        argv.extend(["--db", db_path])
    argv.append("--json")
    res = rt.run_cmd(argv, rt.env, rt.cwd, 15.0)
    if res.returncode != 0 or not res.stdout.strip():
        return None
    try:
        data = json.loads(res.stdout)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        return None


def build_mcp_config(
    binary_path: Path,
    db_path: str | None,
    allow_local_validators: bool = False,
) -> dict[str, Any]:
    """Construct the ready-to-paste MCP server configuration object."""
    args = ["mcp"]
    if db_path:
        args.extend(["--db", db_path])
    args.append("--ui")
    if allow_local_validators:
        args.append("--allow-local-validators")
    return {
        "command": str(binary_path),
        "args": args,
    }


def build_cli_fallback_example(binary_path: Path, db_path: str | None, explicit_db: bool = False) -> str:
    """Construct an illustrative 1:1 CLI fallback invocation."""
    db_part = f" --db {db_path}" if (explicit_db and db_path) else ""
    return f'{binary_path} cli graph_status{db_part} --json \'{{"run_id": "<run_id>"}}\''


def ensure_organon(
    rt: Runtime | None = None,
    *,
    db_path: str | None = None,
    no_hub: bool = False,
    allow_local_validators: bool = False,
    min_version: str = MIN_VERSION,
    tag: str | None = None,
) -> dict[str, Any]:
    """Ensure organon is installed (and optionally launch the hub) and return structured metadata."""
    runtime = rt or Runtime()
    installed = resolve_or_install_organon(runtime, min_version=min_version, tag=tag)

    resolved_db: str | None = db_path
    visualizer_url: str | None = None

    if no_hub:
        doc = _run_organon_doctor(installed.path, runtime, db_path=db_path)
        if doc:
            paths_info = doc.get("paths")
            if isinstance(paths_info, dict) and isinstance(paths_info.get("db_path"), str):
                resolved_db = paths_info["db_path"]
            hub_info = doc.get("hub")
            if isinstance(hub_info, dict) and isinstance(hub_info.get("visualizer_url"), str):
                visualizer_url = hub_info["visualizer_url"]
    else:
        resolved_db, visualizer_url = _run_organon_hub_ensure(
            installed.path,
            runtime,
            db_path=db_path,
            allow_local_validators=allow_local_validators,
        )

    return {
        "binary_path": str(installed.path),
        "version": installed.version,
        "install_method": installed.install_method,
        "db_path": resolved_db,
        "visualizer_url": visualizer_url,
        "allow_local_validators": allow_local_validators,
        "mcp_config": build_mcp_config(
            installed.path,
            resolved_db,
            allow_local_validators=allow_local_validators,
        ),
        "cli_fallback_example": build_cli_fallback_example(
            installed.path,
            resolved_db,
            explicit_db=bool(db_path),
        ),
    }


def run_doctor(
    rt: Runtime | None = None,
    *,
    db_path: str | None = None,
    min_version: str = MIN_VERSION,
) -> tuple[int, dict[str, Any]]:
    """Inspect binary, Go toolchain, release target, local checkouts, and hub health without mutating state."""
    runtime = rt or Runtime()
    detected, checked = detect_organon(runtime, min_version=min_version)
    go_info = probe_go_toolchain(runtime)
    checkouts = [str(p) for p in discover_local_checkouts(runtime)]

    try:
        goos, goarch = detect_target(runtime.sys_platform, runtime.machine)
        platform_info: dict[str, Any] = {"os": goos, "arch": goarch, "supported": True}
    except BootstrapError as exc:
        platform_info = {
            "os": runtime.sys_platform,
            "arch": runtime.machine,
            "supported": False,
            "error": str(exc),
        }

    organon_doc: dict[str, Any] | None = None
    resolved_db = db_path
    visualizer_url: str | None = None

    if detected is not None:
        status = "ok"
        organon_doc = _run_organon_doctor(detected.path, runtime, db_path=db_path)
        if organon_doc:
            paths_info = organon_doc.get("paths")
            if isinstance(paths_info, dict) and isinstance(paths_info.get("db_path"), str):
                resolved_db = paths_info["db_path"]
            hub_info = organon_doc.get("hub")
            if isinstance(hub_info, dict) and isinstance(hub_info.get("visualizer_url"), str):
                visualizer_url = hub_info["visualizer_url"]
    elif checked:
        status = "outdated"
    else:
        status = "missing"

    report: dict[str, Any] = {
        "status": status,
        "min_version": min_version,
        "platform": platform_info,
        "binary": {
            "found": detected is not None,
            "path": str(detected.path) if detected else None,
            "version": detected.version if detected else None,
            "satisfies_min_version": detected is not None,
            "candidates_checked": checked,
        },
        "go": go_info,
        "local_checkouts": checkouts,
        "db_path": resolved_db,
        "visualizer_url": visualizer_url,
        "organon_doctor": organon_doc,
    }
    return (0 if status == "ok" else 1), report


def _format_ensure_human(result: dict[str, Any]) -> str:
    lines = [
        f"binary_path:          {result['binary_path']}",
        f"version:              {result['version']}",
        f"install_method:       {result['install_method']}",
        f"db_path:              {result.get('db_path') or 'n/a'}",
        f"visualizer_url:       {result.get('visualizer_url') or 'n/a'}",
        f"cli_fallback_example: {result['cli_fallback_example']}",
        "mcp_config:",
        json.dumps(result["mcp_config"], indent=2),
    ]
    return "\n".join(lines)


def _format_doctor_human(report: dict[str, Any]) -> str:
    binary = report["binary"]
    go_info = report["go"]
    plat = report["platform"]
    lines = [
        f"status:          {report['status']}",
        f"min_version:     {report['min_version']}",
        f"platform:        {plat.get('os')}/{plat.get('arch')} (supported={plat.get('supported')})",
    ]
    if binary["found"]:
        lines.append(f"[OK] organon:    {binary['path']} (version={binary['version']})")
    else:
        lines.append(
            f"[{report['status'].upper()}] organon: not found satisfying >= {report['min_version']}"
        )
    if go_info["found"]:
        tag = "OK" if go_info["satisfies_min_go"] else "WARN"
        lines.append(f"[{tag}] go:       {go_info['path']} (version={go_info['version']})")
    else:
        lines.append("[INFO] go:       not found on PATH (will use GitHub Release tier)")
    lines.append(f"local_checkouts: {', '.join(report['local_checkouts']) or 'none'}")
    if report.get("db_path"):
        lines.append(f"db_path:         {report['db_path']}")
    if report.get("visualizer_url"):
        lines.append(f"visualizer_url:  {report['visualizer_url']}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bootstrap.py",
        description="Detect, install, and verify the Organon CLI/MCP binary and local visualizer hub.",
    )
    sub = parser.add_subparsers(dest="command")

    p_ensure = sub.add_parser(
        "ensure",
        help="Ensure organon is installed (>= min-version) and optionally launch the local hub.",
    )
    p_ensure.add_argument("--print-json", action="store_true", help="Emit structured JSON output to stdout.")
    p_ensure.add_argument("--db", default=None, help="Override SQLite database path.")
    p_ensure.add_argument("--no-hub", action="store_true", help="Skip launching or attaching to the local hub daemon.")
    p_ensure.add_argument(
        "--allow-local-validators",
        action="store_true",
        help="Forward --allow-local-validators to `hub ensure` and emitted MCP config args.",
    )
    p_ensure.add_argument("--min-version", default=MIN_VERSION, help=f"Minimum SemVer required (default: {MIN_VERSION}).")
    p_ensure.add_argument("--tag", default=None, help="Pin Go module ref or GitHub Release tag (e.g., v0.1.0).")

    p_doctor = sub.add_parser(
        "doctor",
        help="Inspect organon binary, Go toolchain, release target, and local checkouts without installing.",
    )
    p_doctor.add_argument("--json", action="store_true", help="Emit diagnostics as JSON.")
    p_doctor.add_argument("--db", default=None, help="Override SQLite database path.")
    p_doctor.add_argument("--min-version", default=MIN_VERSION, help=f"Minimum SemVer required (default: {MIN_VERSION}).")

    return parser


def main(argv: list[str] | None = None, rt: Runtime | None = None) -> int:
    parser = build_parser()
    if argv is None:
        argv = sys.argv[1:]
    if not argv:
        parser.print_help()
        return 2

    args = parser.parse_args(argv)
    if args.command == "ensure":
        try:
            result = ensure_organon(
                rt,
                db_path=args.db,
                no_hub=args.no_hub,
                allow_local_validators=args.allow_local_validators,
                min_version=args.min_version,
                tag=args.tag,
            )
        except BootstrapError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        if args.print_json:
            print(json.dumps(result, indent=2))
        else:
            print(_format_ensure_human(result))
        return 0

    if args.command == "doctor":
        code, report = run_doctor(rt, db_path=args.db, min_version=args.min_version)
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            print(_format_doctor_human(report))
        return code

    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
