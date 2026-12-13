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

- **Implementation.** Claude Code wrote most of the code, tests and documentation, one pull request per feature, under the rules in `AGENTS.md`: requirements first, assignment files untouched, the provider reached only through its contract, money as `Decimal`, a test with every behavior change.
- **Design decisions.** Before each feature, the agent laid out the open decisions with their options, pros and cons; the developer chose, and each choice was recorded as an ADR or an assumption. The agent did not settle ambiguous requirements on its own: they are in `docs/assumptions.md`.
- **Repository bootstrap.** Conventions, tooling and CI configuration, reviewed before committing.
- **The assistant feature itself** uses Claude through the Claude API; that is product behavior, covered in ADR-0019, ADR-0020 and ADR-0034.

## How output was verified

- Every change passes the pre-commit hooks and CI before merging: lint, strict types, import-layer contracts, the assignment files' checksums, and the test suites.
- **Tests against real infrastructure.** Backend tests run on PostgreSQL and a running provider mock with injected faults (timeouts, lost responses, outages, rate limits, killed workers, simultaneous requests), so AI-written code is checked against the failures that matter, not against mocks the same agent wrote.
- **Tests that fail without the change.** For the key guarantees, the code was broken on purpose (for example a missing `If-Match`, ignored changed terms, a failed assistant answer kept in the conversation) to confirm a test catches each one.
- **The contract.** The provider mock is checked against the unchanged OpenAPI contract with Schemathesis, and the frontend's client is generated from the backend's OpenAPI document, with CI failing on drift.
- **Running it.** Before release the whole stack was run and every step of `docs/demo.md` done by hand. That found three frontend defects the component tests had missed (signing in or out did not update the page, section tabs led to wrong URLs from inside a section, booked items were labelled as estimates); each was fixed with a test that fails without the fix.
- **Documentation checked against the code.** Statements in the READMEs and ADRs were compared with the implementation; where an ADR describes something not built yet, the architecture overview lists it as a limitation.
- **The assistant** is evaluated deterministically in CI (scripted model, real tools and permissions) and with the real model on demand, graded by code (see the README's Evaluations section).
- Every merge was approved by the developer after CI passed.
