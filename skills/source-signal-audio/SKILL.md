---
name: source-signal-audio
description: >-
  Extract voice messages, sender metadata, and interleaved chat context from a Signal
  conversation over a time window into the av-ai manifest.json format, and optionally
  build, link, or send finished audio packages back to a Signal chat via signal-cli.
  Use when sourcing audio clips from Signal or delivering AV artifacts to a Signal chat.
---

# Source Signal Audio

Extracts decrypted voice messages and conversation context from Signal into the shared [manifest.json](../../docs/av-ai/manifest-schema.md) format consumed by `audio-documentary` and other `av-ai` skills.

## Choosing the right Signal source

- **Past messages / recent time window:** Extract from **Signal Desktop**'s local encrypted database using [extract_signal_desktop.py](./scripts/extract_signal_desktop.py). Upstream `signal-cli` explicitly disables Link-and-Sync history transfer (`ProvisioningSocket.Mode.Link(false)`) and does not store message history, so linking a fresh `signal-cli` instance only captures messages arriving *after* linking.
- **Sending outputs back to a chat or capturing future messages:** Use `signal-cli`.

For database schema, Keychain decryption, attachment padding, and `signal-cli` build details, read [references/signal-desktop-internals.md](./references/signal-desktop-internals.md).

## Required tooling

- Signal Desktop extraction (macOS): `sqlcipher`, `ffprobe` (from `ffmpeg`), `uv`, and Python `cryptography` (auto-installed via `uv run --with cryptography`).
  ```bash
  brew install sqlcipher ffmpeg uv
  ```
- Optional `signal-cli` build/send: `openjdk@25` (required by modern `signal-cli` Gradle builds) plus `signal-cli` binary or source checkout.
  ```bash
  brew install openjdk@25
  ```

## Workflow: Extract past audio from Signal Desktop

### 1. Check prerequisites

```bash
uv run --with cryptography python3 scripts/extract_signal_desktop.py doctor
```

If macOS prompts for Keychain access to `Signal Safe Storage`, click Allow so the script can decrypt the local SQLCipher database key in memory.

### 2. Locate the target chat (optional)

```bash
uv run --with cryptography python3 scripts/extract_signal_desktop.py list-chats --filter "Theology"
```

### 3. Extract clips and context for a time window

Start slightly earlier than the user's approximate window (for example, 1 hour before "3pm or so") so you do not clip the opening of the thread.

```bash
uv run --with cryptography python3 scripts/extract_signal_desktop.py extract \
  --chat "California Theology Bros" \
  --since "2026-12-11T14:00:00-08:00" \
  --out-dir ./work/chat_export
```

Optional flags:
- `--until "<ISO-8601>"`: upper bound timestamp.
- `--self-number "+1..."` / `--self-name "Name"`: label for outgoing messages.
- `--speaker-map "W=W (Greg)"`: repeatable display-name alias mapping.

### 4. Verify extraction output

Confirm `<out-dir>` contains:
- `manifest.json` (standardized `schema_version: 1` manifest with `clips[]` and full interleaved `messages[]`)
- `timeline_readable.txt` (chronological text + clip index for quick editorial scanning)
- `clips/` (decrypted audio files, trimmed to exact expected byte size and verified against each attachment's SHA-256 `plaintextHash` with zero warnings)

Pass `<out-dir>/manifest.json` directly into the `audio-documentary` skill.

## Workflow: Build, link, and send via `signal-cli`

### Build from source (if needed)

```bash
./gradlew installDist -Dorg.gradle.java.home=/opt/homebrew/opt/openjdk@25/libexec/openjdk.jdk/Contents/Home
```

### Link a device

Do not pass `-a <phone>` to `link`; Signal binds the account from the primary phone automatically.

```bash
JAVA_HOME=/opt/homebrew/opt/openjdk@25/libexec/openjdk.jdk/Contents/Home \
  signal-cli link -n signal-cli
```

Show the rendered terminal QR code (and raw `sgnl://linkdevice?...` URI) to the user immediately; provisioning times out after 120 seconds. Verify afterward with `signal-cli listAccounts`.

### Send a finished `.m4a` or `.zip` back to the chat

Check that the attachment is under Signal's 100 MB limit, look up the base64 group ID, and send:

```bash
JAVA_HOME=/opt/homebrew/opt/openjdk@25/libexec/openjdk.jdk/Contents/Home \
  signal-cli -a +12176200199 listGroups

JAVA_HOME=/opt/homebrew/opt/openjdk@25/libexec/openjdk.jdk/Contents/Home \
  signal-cli -a +12176200199 send \
  -g '<GROUP_ID>' \
  -a '/path/to/export.zip' \
  -m "Summary of what is inside the archive."
```
