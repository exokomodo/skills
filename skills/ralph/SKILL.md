---
name: ralph
description: >-
  Wait, what? A bash loop around Copilot CLI? A nostalgic early-2026 novelty artifact
  preserved from exokomodo/im-gonna-ralph that drives GitHub Copilot CLI in an
  autonomous retry loop until a .ralph/DONE sentinel appears. Use when exploring or
  running the legacy Ralph autonomous bash loop or inspecting its spec-driven
  development (SDD) wrapper.
---

# Ralph (The Early-2026 Copilot CLI Bash Loop)

> **Wait, what? A bash loop around Copilot CLI?**
>
> Yes. Before native agent runtimes, structured subagents, and background task queues were everywhere, there was `im-gonna-ralph`: a lovingly engineered ~2026 Bash script that strapped a `while` loop, short-term iteration logs, a `.ralph/DONE` sentinel file, Bats property tests, and even a Python fuzzer onto `copilot` CLI. Preserved here as a working historical novelty.

## What's Inside

- [src/ralph.bash](./src/ralph.bash) — The main Bash loop runner (`ralph`), supporting stdin/task-file prompts, iteration history memory, `--model`, `--backend`, and Spec-Driven Development (`--specs`) mode.
- [README.md](./README.md) — Original usage guide, SDD workflow, and examples.
- [TESTING.md](./TESTING.md) & [FUZZING.md](./FUZZING.md) — Notes on the Bats test suite and argument-parser fuzzing from the original repo.
- [LICENSE](./LICENSE) — CC0-1.0 Universal (from `exokomodo/im-gonna-ralph`).

## Quick Nostalgia Tour

```bash
# Inspect options (no Copilot CLI required for --help)
./src/ralph.bash --help

# Initialize a .ralph workspace in the current directory
./src/ralph.bash init

# Feed a task in via stdin and let the bash loop cook
echo "Fix all TODO comments in the codebase" | ./src/ralph.bash --iterations 5 --verbose
```

## How It Worked (In Case You Forgot)

1. Reads a task from `--file`, `.ralph/tasks`, or stdin (or iterates through `.ralph/specs/*.md` in SDD mode).
2. Builds a prompt containing the task plus summaries/logs from prior iterations.
3. Invokes `copilot` (or another `--backend` CLI) repeatedly until `.ralph/DONE` (or `<spec>.done`) is created or `--iterations` is exhausted.

Use modern agent workflows for real production work — keep `ralph` around for the vibes, or when you genuinely want a bare-metal bash loop!
