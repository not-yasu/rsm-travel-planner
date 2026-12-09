# AI usage

The candidate guide asks for the committed development harness and a short note on how AI was used and how its output was verified. This file is that note, kept current during development.

## Harness

| File | Purpose |
| --- | --- |
| [`AGENTS.md`](../AGENTS.md) | Project rules and workflow for any coding agent |
| [`CLAUDE.md`](../CLAUDE.md) | Claude Code entry point; imports `AGENTS.md` |
| [`.pre-commit-config.yaml`](../.pre-commit-config.yaml), [`.github/workflows/`](../.github/workflows/) | Automated checks applied equally to human- and AI-written code |

Tools and models: [Claude Code](https://claude.com/claude-code) with Claude Opus 5.5.

How to use it: open the repository in Claude Code; `CLAUDE.md` loads the project rules automatically. Other agents that read `AGENTS.md` pick up the same rules.

## How AI was used

- Repository bootstrap: conventions, tooling and CI configuration, reviewed before committing.
- _TBD as work progresses._

## How output was verified

- Every change passes the pre-commit hooks and CI before merging.
- _TBD as work progresses._
