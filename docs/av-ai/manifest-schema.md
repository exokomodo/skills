# Shared Audio Clip Manifest Schema (`manifest.json`)

All `source-*-audio` skills in `av-ai` produce a directory containing:

```text
<export-dir>/
├── manifest.json          # Structured clip metadata + optional full chat timeline
├── timeline_readable.txt  # Optional human-readable text + clip overview
└── clips/                 # Decrypted, playable audio files
    ├── 001_...aac
    └── 002_...m4a
```

Production skills such as `audio-documentary` consume `manifest.json` directly.

## Top-level fields

| Field | Type | Required | Description |
|---|---|---|---|
| `schema_version` | integer | yes | Currently `1`. |
| `source` | string | yes | Origin identifier (e.g., `"signal-desktop"`, `"signal-cli"`, `"local-dir"`). |
| `conversation` | object | no | Metadata about the source chat/channel (`id`, `name`, `type`). |
| `window` | object | no | Time filter applied (`since`, `until` as ISO-8601 strings or `null`). |
| `extracted_at` | string | yes | UTC ISO-8601 extraction timestamp. |
| `clips` | array | yes | Ordered list of audio clip entries. |
| `messages` | array | no | Full interleaved text/media messages for editorial context when deciding topic boundaries or curated cuts. |

## Clip object (`clips[]`)

| Field | Type | Required | Description |
|---|---|---|---|
| `clip_index` | integer | yes | 1-based sequential integer identifying the clip. |
| `id` | string | no | Source message or attachment ID. |
| `sent_at_iso` | string | no | ISO-8601 timestamp with timezone offset when the clip was sent/recorded. |
| `speaker` | string | yes | Human-readable speaker label (e.g., `"W (Greg)"`, `"James O"`). |
| `file` | string | yes | Path to the decrypted audio file, relative to the manifest directory or absolute. |
| `duration_sec` | number | no | Probed duration in seconds (`ffprobe`). |
| `content_type` | string | no | MIME type (e.g., `"audio/aac"`, `"audio/mpeg"`, `"audio/ogg"`). |
| `reply_to` | object or null | no | Optional `{ "speaker": "...", "text": "..." }` context when the clip replies to an earlier message. |

## Example

```json
{
  "schema_version": 1,
  "source": "signal-desktop",
  "conversation": {
    "id": "fa57c1ab-89e4-487f-8016-78963f43fc07",
    "name": "California Theology Bros",
    "type": "group"
  },
  "window": {
    "since": "2026-12-11T14:00:00-08:00",
    "until": null
  },
  "extracted_at": "2026-12-12T17:49:15Z",
  "clips": [
    {
      "clip_index": 1,
      "id": "01a248b3-7522-7f4f-9e5a-179707c3200e",
      "sent_at_iso": "2026-12-11T15:23:56.093000-08:00",
      "speaker": "W (Greg)",
      "file": "clips/001_20261211_152356_W.aac",
      "duration_sec": 52.0,
      "content_type": "audio/aac",
      "reply_to": {
        "speaker": "Josh F.",
        "text": "Hardly see anything get you fired up like this."
      }
    }
  ]
}
```
