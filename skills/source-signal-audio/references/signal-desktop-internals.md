# Signal Desktop & `signal-cli` Technical Reference

Implementation details for extracting Signal Desktop history safely and working around common gotchas.

## Signal Desktop database decryption (macOS)

- Data directory: `~/Library/Application Support/Signal`
- Config file: `config.json` contains either `key` (legacy plaintext hex) or `encryptedKey` (Electron `safeStorage`, prefixed with ASCII `v10`).
- Key derivation for `v10` on macOS:
  1. Read the password from macOS Keychain: `security find-generic-password -ws "Signal Safe Storage"`.
  2. Derive a 16-byte AES-128 key via `PBKDF2-HMAC-SHA1(password, salt=b"saltysalt", iterations=1003, dklen=16)`.
  3. Decrypt `encrypted_bytes[3:]` with AES-128-CBC and IV `b" " * 16`, then PKCS#7 unpad to obtain the 64-character hex SQLCipher key.
- Opening `sql/db.sqlite`:
  - Always pass `-readonly` to `sqlcipher` and feed `PRAGMA key = "x'<key>'";` over stdin (never on argv) so the key never appears in process listings and the live Signal Desktop database is never modified.
  - Use `PRAGMA cipher_compatibility = 4;`.

## Modern `message_attachments` schema

Recent Signal Desktop versions store attachment metadata in the `message_attachments` table rather than inline inside `messages.json`.

- Filter rows with `editHistoryIndex = -1 AND attachmentType = 'attachment'` to avoid duplicate edit-history rows or quote thumbnails.
- Identify voice/audio attachments via `contentType LIKE 'audio/%'` or `(flags & 1) != 0` (voice note flag).
- Empty-body messages with zero rows in `message_attachments` are typically deleted messages (`json_extract(json, '$.deletedForEveryone') = 1`).

## Attachment decryption and padding

Files under `attachments.noindex/<path>` are encrypted on disk when `localKey` is present:

1. Decode `localKey` from base64 (64 bytes): `aes_key = localKey[:32]`, `mac_key = localKey[32:64]`.
2. Layout on disk: `[16-byte IV][AES-256-CBC ciphertext][32-byte HMAC-SHA256 over IV || ciphertext]`.
3. Verify the HMAC-SHA256 before decrypting.
4. Decrypt AES-256-CBC and PKCS#7 unpad.
5. **Trim exponential padding:** Signal pads attachments to bucketed sizes before encrypting. Slice `plaintext[:size]` using the `size` column from `message_attachments`.
6. Verify `sha256(plaintext[:size]).hexdigest()` (or base64) against `plaintextHash`.

## `signal-cli` notes

- Upstream `signal-cli` (`0.14.x`) requires **JDK 25** (`JavaLanguageVersion.of(25)`). If Homebrew keeps JDK 21 linked as default, pass `-Dorg.gradle.java.home=...` to `./gradlew` and set `JAVA_HOME=/opt/homebrew/opt/openjdk@25/libexec/openjdk.jdk/Contents/Home` when invoking `signal-cli`.
- `ProvisioningManagerImpl` calls `new ProvisioningSocket.Mode.Link(false)`, disabling Signal's Link-and-Sync history transfer.
- `signal-cli link` rejects `-a <phone>` (it reads the account number from the primary phone's provisioning message).
- Signal enforces a 100 MB maximum attachment size. Encoding voice documentaries at `64k` mono AAC (`.m4a`) keeps ~90 minutes of audio around ~43 MB.
