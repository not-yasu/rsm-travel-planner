# ADR-0033: Document requests, rendering and repair

- Status: Accepted
- Date: 2026-12-12

## Context

ADR-0015 chose PDF documents rendered by the worker from immutable snapshots, files written atomically behind a `Storage` interface, checksums verified on download, and a sweeper for orphaned files. Building it left decisions open:

- **Repeated requests.** ADR-0015 deduplicates "for the same trip version", but the trip's version covers only its own details. Items, prices and bookings change without it.
- **Retry.** What a retry generates.
- **Damaged files.** What happens when a download finds a damaged file.
- **Storage failures.** How they end.
- **Sweeper.** What runs it.

## Decision

**Requesting**

- `POST /api/trips/{id}/documents` (editors) reads the trip, its items, costs (ADR-0032) and booking attempts in one `REPEATABLE READ` transaction. It stores that snapshot as JSON with the document. A second transaction records the document (`waiting`) and its job.
- The snapshot's **fingerprint** is the SHA-256 of its canonical JSON without the moment it was taken. Deduplication uses it, not the trip version.
- While a requested document is `waiting` or `in_progress`, its `request_key` holds its fingerprint. A unique index on `(trip_id, request_key)` makes an identical request return that document (200).
- The key is cleared when the document is ready or failed. Asking again after that creates a new document of a new moment.

**Rendering** (`document.render`, safe to run any number of times)

- The worker marks the document `in_progress` and renders the snapshot with fpdf2.
- The PDF's creation date is the snapshot's moment, so the same snapshot always gives the same bytes.
- The file is written as `{id}.pdf.part`, flushed with `fsync` and renamed to `{id}.pdf`; on POSIX the directory is synced too.
- Only after that is the document marked `ready`, with the file's SHA-256 and size. A check constraint refuses `ready` without them.
- A rendering error fails the document at once: the same snapshot would fail again.
- A storage error is retried with growing waits (5 seconds doubling to 5 minutes), showing the last error. After `DOCUMENT_MAX_TRIES` the document is `failed` with the cause.

**Retry**

- `POST .../documents/{id}/retry` (editors) puts a failed document back to `waiting`.
- It keeps the same snapshot: a retry never changes what a document represents. A document of the trip as it is now is a new request.

**Download and repair**

- `GET .../documents/{id}/file` (participants) serves the file only if the document is ready and the bytes match the recorded SHA-256.
- A missing or damaged file is refused with 503 `document_unavailable` and `Retry-After`. The first reader to notice moves the document back to `in_progress` (a conditional update), counts a repair and enqueues its render.
- Deterministic rendering then writes the original file again, byte for byte. A difference is logged and the new checksum is recorded.

**Sweeping**

- A worker chore, not a job, deletes partial files and files without a live document once they are older than an hour, and repeats hourly.
- Chores run only in the long-running worker loop, between jobs. They are safe in several workers at once.

## Alternatives considered

- **Deduplicating by trip version (ADR-0015).** Misses every item, price and booking change.
- **Returning a ready document with the same content.** No repeated work, but it would carry an earlier moment than the one asked for.
- **Retry as a new request.** One endpoint fewer, but the failed document would stay failed and the new one would represent another moment.
- **Marking a damaged document failed.** Simpler, but a storage problem would read as a generation failure, and the snapshot is already there to regenerate it.
- **PDF bytes in PostgreSQL.** The row and the file could never disagree, but the database grows with every document, and it sidesteps the storage that production would use.
- **Sweeping as a self-rescheduling job.** No change to the worker, but a job that is always queued adds to every count of the queue and runs whenever tests make jobs due.

## Consequences

- A download fails once while a lost file is regenerated, then serves the same bytes.
- Two ready documents can have the same content at different moments; they share a fingerprint.
- Upgrading fpdf2 can change the bytes of a regenerated document; the repair then logs the difference and records the new checksum.
- In production, `Storage` becomes object storage. The write is a single `PUT`, already atomic, and downloads go through short-lived signed URLs issued after the permission check (ADR-0015).
