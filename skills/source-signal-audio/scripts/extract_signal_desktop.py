#!/usr/bin/env python3
"""Read-only Signal Desktop audio extractor emitting the av-ai manifest.json contract."""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import shutil
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_SIGNAL_DIR = Path.home() / "Library" / "Application Support" / "Signal"
SQLCIPHER_CANDIDATES = (
    shutil.which("sqlcipher"),
    "/opt/homebrew/opt/sqlcipher/bin/sqlcipher",
    "/usr/local/opt/sqlcipher/bin/sqlcipher",
)


def find_sqlcipher() -> str | None:
    for candidate in SQLCIPHER_CANDIDATES:
        if candidate and Path(candidate).exists():
            return candidate
    return None


def _import_crypto():
    try:
        from cryptography.hazmat.primitives import padding
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except ImportError as exc:
        raise RuntimeError(
            "Python 'cryptography' package is required. Run this script with:\n"
            "  uv run --with cryptography python3 " + Path(__file__).name + " ..."
        ) from exc
    return padding, Cipher, algorithms, modes


def get_sqlcipher_key(signal_dir: Path) -> str:
    config_path = signal_dir / "config.json"
    if not config_path.exists():
        raise FileNotFoundError(
            f"Signal Desktop config not found at {config_path}. "
            "Open Signal Desktop once or pass --signal-dir <path>."
        )
    config = json.loads(config_path.read_text())
    if config.get("key"):
        return str(config["key"])
    enc_hex = config.get("encryptedKey")
    if not enc_hex:
        raise RuntimeError(f"Neither 'key' nor 'encryptedKey' found in {config_path}.")

    enc = bytes.fromhex(enc_hex)
    if not enc.startswith(b"v10"):
        raise RuntimeError(
            f"Unsupported encryptedKey prefix {enc[:3]!r}. "
            "This extractor supports macOS Electron safeStorage ('v10') or plaintext 'key'."
        )

    try:
        pw = subprocess.check_output(
            ["security", "find-generic-password", "-ws", "Signal Safe Storage"],
            text=True,
            stderr=subprocess.PIPE,
        ).strip()
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(
            "Failed to read 'Signal Safe Storage' from macOS Keychain. "
            "Ensure you are logged into the desktop session and allow Keychain access when prompted."
        ) from exc

    padding, Cipher, algorithms, modes = _import_crypto()
    derived = hashlib.pbkdf2_hmac("sha1", pw.encode("utf-8"), b"saltysalt", 1003, dklen=16)
    decryptor = Cipher(algorithms.AES(derived), modes.CBC(b" " * 16)).decryptor()
    padded = decryptor.update(enc[3:]) + decryptor.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    raw = unpadder.update(padded) + unpadder.finalize()
    return raw.decode("ascii")


def query_sqlcipher(sqlcipher_bin: str, db_path: Path, key_hex: str, sql: str) -> list[dict]:
    script = (
        f"PRAGMA key = \"x'{key_hex}'\";\n"
        "PRAGMA cipher_compatibility = 4;\n"
        ".mode json\n"
        f"{sql};\n"
    )
    proc = subprocess.run(
        [sqlcipher_bin, "-readonly", str(db_path)],
        input=script,
        text=True,
        capture_output=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"sqlcipher query failed (rc={proc.returncode}): {proc.stderr.strip()}")
    out = proc.stdout.strip()
    idx = out.find("[")
    if idx == -1:
        return []
    return json.loads(out[idx:])


def decrypt_attachment(
    src_path: Path,
    local_key_b64: str | None,
    expected_size: int | None,
    expected_hash: str | None,
) -> bytes:
    data = src_path.read_bytes()
    if local_key_b64:
        padding, Cipher, algorithms, modes = _import_crypto()
        local_key = base64.b64decode(local_key_b64)
        if len(local_key) != 64:
            raise ValueError(f"Expected 64-byte localKey for {src_path.name}, got {len(local_key)} bytes")
        aes_key = local_key[:32]
        mac_key = local_key[32:64]
        if len(data) < 48:
            raise ValueError(f"Encrypted attachment too short ({len(data)} bytes): {src_path}")
        iv = data[:16]
        mac = data[-32:]
        ciphertext = data[16:-32]

        expected_mac = hmac.new(mac_key, iv + ciphertext, hashlib.sha256).digest()
        if not hmac.compare_digest(mac, expected_mac):
            raise ValueError(f"HMAC mismatch decrypting {src_path}")

        decryptor = Cipher(algorithms.AES(aes_key), modes.CBC(iv)).decryptor()
        padded = decryptor.update(ciphertext) + decryptor.finalize()
        unpadder = padding.PKCS7(128).unpadder()
        plaintext = unpadder.update(padded) + unpadder.finalize()
    else:
        plaintext = data

    # Signal applies exponential bucket padding before encryption; slice to exact size.
    if expected_size is not None and len(plaintext) >= expected_size:
        plaintext = plaintext[:expected_size]

    if expected_hash:
        digest = hashlib.sha256(plaintext).digest()
        actual_hex = digest.hex()
        actual_b64 = base64.b64encode(digest).decode("ascii")
        if expected_hash not in (actual_hex, actual_b64):
            print(
                f"Warning: SHA-256 mismatch for {src_path.name}: got {actual_hex}, expected {expected_hash}",
                file=sys.stderr,
            )
    return plaintext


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


def extension_for_content_type(content_type: str) -> str:
    ct = content_type.lower()
    if "mp4" in ct or "m4a" in ct:
        return ".m4a"
    if "ogg" in ct or "opus" in ct:
        return ".ogg"
    if "mpeg" in ct or "mp3" in ct:
        return ".mp3"
    if "wav" in ct:
        return ".wav"
    return ".aac"


def parse_speaker_map(pairs: list[str] | None) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for item in pairs or []:
        if "=" not in item:
            raise ValueError(f"Invalid --speaker-map value {item!r}; expected 'RawName=DisplayName'")
        k, v = item.split("=", 1)
        mapping[k.strip()] = v.strip()
    return mapping


def cmd_doctor(args: argparse.Namespace) -> int:
    ok = True
    signal_dir = Path(args.signal_dir).expanduser()

    sqlcipher_bin = find_sqlcipher()
    if sqlcipher_bin:
        print(f"[OK] sqlcipher: {sqlcipher_bin}")
    else:
        print("[MISSING] sqlcipher -> fix: brew install sqlcipher")
        ok = False

    ffprobe_bin = shutil.which("ffprobe")
    if ffprobe_bin:
        print(f"[OK] ffprobe: {ffprobe_bin}")
    else:
        print("[MISSING] ffprobe -> fix: brew install ffmpeg")
        ok = False

    try:
        _import_crypto()
        print("[OK] python cryptography package available")
    except RuntimeError as exc:
        print(f"[MISSING] {exc}")
        ok = False

    db_path = signal_dir / "sql" / "db.sqlite"
    if db_path.exists():
        print(f"[OK] Signal Desktop DB: {db_path}")
    else:
        print(f"[MISSING] Signal Desktop DB not found at {db_path} -> open Signal Desktop or pass --signal-dir")
        ok = False

    if ok and args.check_keychain:
        try:
            key = get_sqlcipher_key(signal_dir)
            rows = query_sqlcipher(sqlcipher_bin, db_path, key, "SELECT count(*) AS n FROM conversations")
            print(f"[OK] Keychain + SQLCipher read succeeded ({rows[0]['n']} conversations)")
        except Exception as exc:
            print(f"[FAIL] Could not open Signal Desktop DB: {exc}")
            ok = False

    return 0 if ok else 1


def cmd_list_chats(args: argparse.Namespace) -> int:
    sqlcipher_bin = find_sqlcipher()
    if not sqlcipher_bin:
        print("Error: sqlcipher not found. Install with: brew install sqlcipher", file=sys.stderr)
        return 1
    signal_dir = Path(args.signal_dir).expanduser()
    key_hex = get_sqlcipher_key(signal_dir)
    db_path = signal_dir / "sql" / "db.sqlite"

    where = ""
    if args.filter:
        safe = args.filter.replace("'", "''")
        where = (
            f"WHERE name LIKE '%{safe}%' OR profileName LIKE '%{safe}%' "
            f"OR profileFullName LIKE '%{safe}%'"
        )
    rows = query_sqlcipher(
        sqlcipher_bin,
        db_path,
        key_hex,
        f"SELECT id, type, COALESCE(name, profileFullName, profileName, e164, id) AS display_name, active_at "
        f"FROM conversations {where} ORDER BY active_at DESC LIMIT {int(args.limit)}",
    )
    for r in rows:
        active_ms = r.get("active_at")
        ts = (
            datetime.fromtimestamp(active_ms / 1000).strftime("%Y-%m-%d %H:%M")
            if active_ms
            else "never"
        )
        print(f"{r.get('type', '?'):7s} | {ts:16s} | {r.get('display_name')} | id={r.get('id')}")
    return 0


def cmd_extract(args: argparse.Namespace) -> int:
    sqlcipher_bin = find_sqlcipher()
    if not sqlcipher_bin:
        print("Error: sqlcipher not found. Install with: brew install sqlcipher", file=sys.stderr)
        return 1

    signal_dir = Path(args.signal_dir).expanduser()
    out_dir = Path(args.out_dir).expanduser()
    clips_dir = out_dir / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)

    since_dt = datetime.fromisoformat(args.since)
    since_ms = int(since_dt.timestamp() * 1000)
    until_clause = ""
    until_att_clause = ""
    if args.until:
        until_dt = datetime.fromisoformat(args.until)
        until_ms = int(until_dt.timestamp() * 1000)
        until_clause = f" AND sent_at <= {until_ms}"
        until_att_clause = f" AND sentAt <= {until_ms}"

    speaker_map = parse_speaker_map(args.speaker_map)
    key_hex = get_sqlcipher_key(signal_dir)
    db_path = signal_dir / "sql" / "db.sqlite"

    safe_chat = args.chat.replace("'", "''")
    convs = query_sqlcipher(
        sqlcipher_bin,
        db_path,
        key_hex,
        f"SELECT id, type, name, profileName, profileFullName, e164, serviceId, active_at "
        f"FROM conversations WHERE name LIKE '%{safe_chat}%' OR profileName LIKE '%{safe_chat}%' "
        f"OR profileFullName LIKE '%{safe_chat}%' ORDER BY active_at DESC",
    )
    if not convs:
        print(
            f"Error: no conversation matched {args.chat!r}. "
            "Run `list-chats` to see available conversation names.",
            file=sys.stderr,
        )
        return 1

    conv = convs[0]
    conv_id = conv["id"]
    safe_conv_id = conv_id.replace("'", "''")

    all_convs = query_sqlcipher(
        sqlcipher_bin,
        db_path,
        key_hex,
        "SELECT id, e164, serviceId, name, profileName, profileFamilyName, profileFullName FROM conversations",
    )
    by_key: dict[str, dict] = {}
    for c in all_convs:
        for field in ("id", "serviceId", "e164"):
            v = c.get(field)
            if v:
                by_key[v] = c

    def resolve_person(identifier: str | None) -> str:
        if not identifier:
            return "Unknown"
        c = by_key.get(identifier)
        if c:
            raw = (
                c.get("name")
                or c.get("profileFullName")
                or " ".join(p for p in (c.get("profileName"), c.get("profileFamilyName")) if p).strip()
                or c.get("e164")
                or identifier
            )
            return speaker_map.get(raw, raw)
        return speaker_map.get(identifier, identifier)

    def resolve_sender(msg_row: dict, msg_json: dict) -> str:
        if msg_row.get("type") == "outgoing":
            if args.self_name:
                return speaker_map.get(args.self_name, args.self_name)
            if args.self_number and args.self_number in by_key:
                return resolve_person(args.self_number)
            return "You"
        for cand in (
            msg_row.get("sourceServiceId"),
            msg_json.get("sourceServiceId"),
            msg_row.get("source"),
            msg_json.get("source"),
            msg_json.get("sourceUuid"),
        ):
            if cand and cand in by_key:
                return resolve_person(cand)
        raw = msg_row.get("source") or msg_row.get("sourceServiceId") or "Unknown"
        return speaker_map.get(raw, raw)

    msgs = query_sqlcipher(
        sqlcipher_bin,
        db_path,
        key_hex,
        f"SELECT id, sent_at, received_at, type, source, sourceServiceId, body, hasAttachments, json "
        f"FROM messages WHERE conversationId = '{safe_conv_id}' AND sent_at >= {since_ms}{until_clause} "
        f"ORDER BY sent_at ASC",
    )
    atts = query_sqlcipher(
        sqlcipher_bin,
        db_path,
        key_hex,
        f"SELECT messageId, orderInMessage, sentAt, size, contentType, path, plaintextHash, localKey, "
        f"caption, fileName, version, flags, duration "
        f"FROM message_attachments "
        f"WHERE conversationId = '{safe_conv_id}' AND sentAt >= {since_ms}{until_att_clause} "
        f"AND editHistoryIndex = -1 AND attachmentType = 'attachment' "
        f"ORDER BY sentAt ASC, orderInMessage ASC",
    )

    atts_by_msg: dict[str, list[dict]] = defaultdict(list)
    for a in atts:
        atts_by_msg[a["messageId"]].append(a)

    attachments_root = signal_dir / "attachments.noindex"
    clips: list[dict] = []
    messages_out: list[dict] = []
    readable_lines: list[str] = []
    clip_index = 0

    for m in msgs:
        mj = json.loads(m["json"]) if m.get("json") else {}
        if mj.get("deletedForEveryone"):
            continue
        sender = resolve_sender(m, mj)
        sent_ms = m["sent_at"]
        sent_dt = datetime.fromtimestamp(sent_ms / 1000, tz=since_dt.tzinfo)

        reply_to = None
        if mj.get("quote"):
            q = mj["quote"]
            reply_to = {
                "speaker": resolve_person(q.get("authorAci") or q.get("author")),
                "text": q.get("text") or "",
            }

        msg_entry = {
            "id": m["id"],
            "sent_at_iso": sent_dt.isoformat(),
            "speaker": sender,
            "body": m.get("body") or mj.get("body") or "",
            "reply_to": reply_to,
            "clip_indices": [],
            "other_attachments": [],
        }

        for att in atts_by_msg.get(m["id"], []):
            ct = att.get("contentType") or ""
            flags = att.get("flags") or 0
            is_audio = ct.startswith("audio/") or bool(flags & 1)
            rel_path = att.get("path")
            if is_audio and rel_path:
                src_file = attachments_root / rel_path
                if not src_file.exists():
                    print(f"Warning: attachment missing on disk: {src_file}", file=sys.stderr)
                    continue
                clip_index += 1
                ext = extension_for_content_type(ct)
                safe_sender = "".join(ch if ch.isalnum() else "_" for ch in sender).strip("_")[:30] or "speaker"
                rel_out = Path("clips") / f"{clip_index:03d}_{sent_dt.strftime('%Y%m%d_%H%M%S')}_{safe_sender}{ext}"
                abs_out = out_dir / rel_out

                raw_bytes = decrypt_attachment(
                    src_file,
                    att.get("localKey"),
                    att.get("size"),
                    att.get("plaintextHash"),
                )
                abs_out.write_bytes(raw_bytes)
                dur = probe_duration(abs_out)

                clips.append(
                    {
                        "clip_index": clip_index,
                        "id": m["id"],
                        "sent_at_iso": sent_dt.isoformat(),
                        "speaker": sender,
                        "file": str(rel_out),
                        "duration_sec": dur,
                        "content_type": ct,
                        "reply_to": reply_to,
                    }
                )
                msg_entry["clip_indices"].append(clip_index)
            elif not is_audio:
                msg_entry["other_attachments"].append(
                    {"content_type": ct, "file_name": att.get("fileName")}
                )

        messages_out.append(msg_entry)

        ts_str = sent_dt.strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{ts_str}] {sender}"
        if reply_to and reply_to["text"]:
            qsnip = reply_to["text"].replace("\n", " ")[:100]
            line += f' (replying to {reply_to["speaker"]}: "{qsnip}")'
        line += ":"
        if msg_entry["body"]:
            line += " " + msg_entry["body"].replace("\n", " | ")
        for ci in msg_entry["clip_indices"]:
            dur = clips[ci - 1]["duration_sec"]
            dur_s = f"{dur:.1f}s" if dur is not None else "unknown"
            line += f" [CLIP #{ci:02d}: {dur_s}]"
        for oa in msg_entry["other_attachments"]:
            line += f" [MEDIA: {oa['content_type']}]"
        readable_lines.append(line)

    manifest = {
        "schema_version": 1,
        "source": "signal-desktop",
        "conversation": {
            "id": conv_id,
            "name": conv.get("name") or conv.get("profileFullName") or conv.get("profileName") or args.chat,
            "type": conv.get("type"),
        },
        "window": {
            "since": args.since,
            "until": args.until,
        },
        "extracted_at": datetime.now(timezone.utc).isoformat(),
        "clips": clips,
        "messages": messages_out,
    }

    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
    readable_path = out_dir / "timeline_readable.txt"
    readable_path.write_text("\n".join(readable_lines) + "\n")

    total_min = sum((c["duration_sec"] or 0.0) for c in clips) / 60.0
    print(
        f"Extracted {len(clips)} audio clips ({total_min:.1f} min) and {len(messages_out)} messages "
        f"from {manifest['conversation']['name']!r} -> {manifest_path}"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="extract_signal_desktop.py",
        description="Read-only Signal Desktop audio extractor emitting the av-ai manifest.json contract.",
    )
    parser.add_argument(
        "--signal-dir",
        default=str(DEFAULT_SIGNAL_DIR),
        help="Path to Signal Desktop data directory (default: %(default)s)",
    )
    sub = parser.add_subparsers(dest="command")

    p_doc = sub.add_parser("doctor", help="Verify sqlcipher, ffprobe, Signal DB, and Keychain access.")
    p_doc.add_argument(
        "--check-keychain",
        action="store_true",
        help="Also test unlocking the SQLCipher database via macOS Keychain.",
    )

    p_list = sub.add_parser("list-chats", help="List recent Signal Desktop conversations.")
    p_list.add_argument("--filter", default=None, help="Case-insensitive substring filter.")
    p_list.add_argument("--limit", type=int, default=30, help="Maximum conversations to print.")

    p_ext = sub.add_parser("extract", help="Extract audio clips and timeline for a chat window.")
    p_ext.add_argument("--chat", required=True, help="Substring matching conversation name.")
    p_ext.add_argument("--since", required=True, help="Start ISO-8601 timestamp with offset, e.g. 2026-12-11T14:00:00-08:00.")
    p_ext.add_argument("--until", default=None, help="Optional end ISO-8601 timestamp with offset.")
    p_ext.add_argument("--out-dir", required=True, help="Output directory for manifest.json and clips/.")
    p_ext.add_argument("--self-number", default=None, help="Own E.164 phone number for resolving outgoing sender.")
    p_ext.add_argument("--self-name", default=None, help="Display name for outgoing messages.")
    p_ext.add_argument(
        "--speaker-map",
        action="append",
        default=[],
        help="Repeatable 'RawName=DisplayName' speaker alias override.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 2
    if args.command == "doctor":
        return cmd_doctor(args)
    if args.command == "list-chats":
        return cmd_list_chats(args)
    if args.command == "extract":
        return cmd_extract(args)
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
