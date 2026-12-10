# ADR-0015: Trip documents rendered as PDF from immutable snapshots

- Status: Accepted
- Date: 2026-12-10

## Context

US-09 requires a downloadable trip summary with the itinerary, costs and booking statuses, generated without blocking the user; visible waiting, in-progress, complete and failed states that survive reloads; no missing or incomplete file presented as ready; and a way to retry. US-10 requires that a document identifies the information and point in time it represents, is not altered by later edits, is downloadable only by participants, and that mismatches between files and their references are detected or recovered.

## Decision

- Format: PDF rendered with fpdf2, a pure-Python library with no native dependencies.
- Requesting a document records, in one transaction, a `document` row (`waiting`, the trip version, a JSON snapshot of the data to render, the requester) and its job (ADR-0006). A repeated request for the same trip version while one is in progress returns the existing document.
- The worker sets `in_progress`, renders from the snapshot, writes `{id}.pdf.part`, fsyncs, atomically renames it to `{id}.pdf`, computes its SHA-256 and size, and only then marks the row `ready` with the checksum.
- Rendering failures set `failed` with the cause; the user can retry.
- Files are stored behind a `Storage` interface: a local volume in development, object storage (for example S3) in production.
- Downloads check trip membership (ADR-0017) and verify that the file exists and matches its checksum; a mismatch is reported and the document is regenerated from its snapshot.
- A sweeper removes orphaned files (no `ready` row) after a grace period.
- Each document prints the trip version and generation time.

## Alternatives considered

- **Object storage (MinIO) from the start.** Closer to production, but another container and credentials; consistency between the row and the object is the same problem either way, and the interface keeps the switch small.
- **HTML download.** Easy to render and test, but renders differently across browsers and prints less reliably.
- **WeasyPrint (HTML to PDF).** Nicer templating, but it needs native libraries that complicate Windows development and CI.

## Consequences

- Later itinerary edits never alter an existing document.
- A crash between the rename and the database update leaves the row `in_progress`; the job is retried after its lease expires and deterministic rendering produces the same file.
- In production, downloads are served through short-lived signed URLs issued after the permission check.
