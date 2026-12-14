# Cut Specification Schema (`cut_spec.json`)

`audio_doc.py build` reads a JSON cut specification that can produce one or more documentary cuts from the same `manifest.json` in a single pass.

## Top-level fields

| Field | Type | Required | Description |
|---|---|---|---|
| `album` | string | no | Album tag embedded in `.m4a` metadata. |
| `artist` | string | no | Artist tag embedded in `.m4a` metadata (e.g., chat name). |
| `speaker_labels` | object | no | Map of raw manifest speaker names to display labels (`{"W": "W (Greg)"}`). |
| `asr_fixes` | array | no | List of `["regex", "replacement"]` pairs for clear phonetic ASR homophone fixes. |
| `cuts` | array | yes | One or more cut definitions. |

## Cut object (`cuts[]`)

| Field | Type | Required | Description |
|---|---|---|---|
| `id` | string | yes | Short filename prefix (e.g., `"full"`, `"targeted"`). Produces `<id>-audio.m4a`, `<id>-bookmarks.md`, `<id>-transcript.md`. |
| `title` | string | yes | Title used in headers and M4A metadata. |
| `subtitle` | string | no | Comment tag embedded in M4A metadata. |
| `scope_note` | string | no | Explanation of what is included/excluded and any editorial rules applied. |
| `excluded_summary` | string | no | Optional line shown under the Edits & Redactions section of the bookmark log. |
| `chapters` | array | yes | Ordered list of topic chapters. Clip order across chapters defines the playback order (allowing arbitrary reordering). |
| `edits` | object | no | Map of string clip index (`"15"`) to edit object: `keep_ranges` (list of `[start_sec, end_sec_or_null]`), `note` (redaction note), and optional `transcript` (verified post-splice text override). |

## Example

```json
{
  "artist": "California Theology Bros",
  "album": "California Theology Bros (Dec 11-12, 2026)",
  "speaker_labels": {
    "W": "W (Greg)"
  },
  "asr_fixes": [
    ["\\bsubtuagent\\b", "Septuagint"],
    ["\\bquote from poll\\b", "quote from Paul"]
  ],
  "cuts": [
    {
      "id": "targeted",
      "title": "Focused Rebuttal (Edited Cut)",
      "subtitle": "Reordered logically by topic with personal attacks removed",
      "scope_note": "Reordered logically by argument; personal attacks removed.",
      "excluded_summary": "Excluded unrelated tangents and driving logistics.",
      "chapters": [
        {
          "title": "The Objections Read Aloud",
          "summary": "Josh F. reads the point-by-point objections.",
          "clips": [64]
        },
        {
          "title": "Historical Burden of Proof",
          "summary": "W (Greg) covers manuscript survival rates in antiquity.",
          "clips": [46, 47, 48]
        }
      ],
      "edits": {
        "48": {
          "keep_ranges": [[0.0, 37.05], [44.85, 71.05], [72.25, 76.45]],
          "note": "Removed off-topic aside and profanity tag."
        }
      }
    }
  ]
}
```
