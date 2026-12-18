# ExoKomodo Skills (`exokomodo-skills`)

Reusable AI agent skills, plugins, and novelties for ExoKomodo.

This repository consolidates agent skills from `exokomodo/skill-cuj-design`, `jamesaorson/av-ai`, `exokomodo/im-gonna-ralph`, `exokomodo/organon`, and `exokomodo/lysis` into a single installable skills collection and plugin bundle (`plugin.json` and `.claude-plugin/plugin.json`).

## Skill Catalog

| Skill | Path | Source Origin | Description |
| --- | --- | --- | --- |
| [`cuj-design`](./skills/cuj-design/SKILL.md) | `skills/cuj-design/` | `exokomodo/skill-cuj-design` | Design product features from Critical User Journeys (CUJs), generate CUJ-nested OpenSpec specs, track stacked PR order, and enforce approval gates. |
| [`source-signal-audio`](./skills/source-signal-audio/SKILL.md) | `skills/source-signal-audio/` | `jamesaorson/av-ai` | Extract decrypted voice messages, sender metadata, and interleaved chat context from Signal Desktop into the shared [manifest.json](./docs/av-ai/manifest-schema.md) contract, or deliver packages via `signal-cli`. |
| [`audio-documentary`](./skills/audio-documentary/SKILL.md) | `skills/audio-documentary/` | `jamesaorson/av-ai` | Assemble voice messages or audio clips into chaptered `.m4a` audio documentaries with timestamped transcripts, bookmark logs, optional surgical cuts, and `.zip` packaging. |
| [`ralph`](./skills/ralph/SKILL.md) | `skills/ralph/` | `exokomodo/im-gonna-ralph` | *(Early-2026 Novelty)* "Wait, what? A bash loop around Copilot CLI?" Preserved autonomous retry-loop runner (`ralph.bash`) with short-term iteration logs and `.ralph/DONE` sentinel. |
| [`organon`](./skills/organon/SKILL.md) | `skills/organon/` | `exokomodo/organon` | Submit, track, and verify multi-step AI agent work using a persistent directed cyclic work graph with bounded verification loops, typed state reducers, MCP tools, 1:1 CLI fallback, and a live web visualizer (auto-installs `organon` on the spot). |
| [`lysis`](./skills/lysis/SKILL.md) | `skills/lysis/` | `exokomodo/lysis` | Orchestrate clean-room reverse-engineering, behavioral specification extraction, Organon work-graph execution, ExoKomodo target scaffolding (`cuj-design`-compatible for UI/web), and differential re-implementation via a Black-Box Oracle Proxy (auto-installs `lysis` and composes with `organon`). |

## Installation

### Via `npx skills` (Recommended)

List available skills without installing:

```bash
npx skills add https://github.com/exokomodo/skills --list
```

Install an individual skill globally:

```bash
npx skills add https://github.com/exokomodo/skills -s cuj-design -g
npx skills add https://github.com/exokomodo/skills -s source-signal-audio -g
npx skills add https://github.com/exokomodo/skills -s audio-documentary -g
npx skills add https://github.com/exokomodo/skills -s ralph -g
npx skills add https://github.com/exokomodo/skills -s organon -g
npx skills add https://github.com/exokomodo/skills -s lysis -g
```

Install all skills globally:

```bash
npx skills add https://github.com/exokomodo/skills -s '*' -g
```

### As an Agent Plugin

#### Antigravity

This repository ships a root [`plugin.json`](./plugin.json) registering all six skills under `skills/*`:

```bash
agy plugin install https://github.com/exokomodo/skills
```

#### Claude Code

This repository also includes [`.claude-plugin/plugin.json`](./.claude-plugin/plugin.json):

```bash
claude --plugin-dir /path/to/skills
```

Or via marketplace:

```text
/plugin install exokomodo-skills --marketplace exokomodo/skills
```

## Shared Documentation & Tests

- [`docs/av-ai/manifest-schema.md`](./docs/av-ai/manifest-schema.md): Shared `manifest.json` schema connecting `source-*-audio` skills and `audio-documentary`.
- [`tests/av-ai/test_av_ai.py`](./tests/av-ai/test_av_ai.py): End-to-end tests for plugin manifests, the `audio_doc.py` build/verify pipeline, and Signal attachment decryption.
- [`tests/organon/test_skill_bootstrap.py`](./tests/organon/test_skill_bootstrap.py): Unit tests for Organon manifest registration, `SKILL.md` frontmatter/playbook, SemVer checks, 3-tier bootstrapper resolution, SHA-256 checksum verification, and CLI/MCP config output.
- [`tests/lysis/test_skill_bootstrap.py`](./tests/lysis/test_skill_bootstrap.py): Unit tests for Lysis manifest registration, `SKILL.md` frontmatter/clean-room hygiene/composition, SemVer checks, 3-tier bootstrapper resolution, SHA-256 checksum verification, and Organon + adapter composition output.

Run the AV-AI, Organon, and Lysis test suites:

```bash
python3 -m unittest discover -s tests/av-ai -v
python3 -m unittest discover -s tests/organon -v
python3 -m unittest discover -s tests/lysis -v
```

## License

All code and scripts in this repository are licensed under [MIT No Attribution (MIT-0)](./LICENSE) (`Copyright 2026 ExoKomodo`). Non-code documentation and material are dedicated to the public domain under `CC0-1.0`.
