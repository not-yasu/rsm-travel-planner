/** Small shared pieces: every view says what state it is in (ADR-0023). */
import type { ReactNode } from "react";

import { ApiError } from "./api/client";

export function Loading({ what }: { what: string }) {
  return <p className="state loading" role="status">Loading {what}…</p>;
}

export function ErrorNotice({ error, retry }: { error: unknown; retry?: () => void }) {
  const message = error instanceof Error ? error.message : "Something went wrong.";
  const code = error instanceof ApiError ? error.code : undefined;
  return (
    <div className="state failed" role="alert">
      <strong>{message}</strong>
      {code ? <small> ({code})</small> : null}
      {retry ? (
        <button type="button" onClick={retry}>
          Try again
        </button>
      ) : null}
    </div>
  );
}

export function Notice({ kind, children }: { kind: "info" | "warning" | "success"; children: ReactNode }) {
  return (
    <div className={`state ${kind}`} role={kind === "warning" ? "alert" : "status"}>
      {children}
    </div>
  );
}

/** A status word with its color: estimates and unknowns never look like confirmations. */
export function Badge({ status }: { status: string }) {
  return <span className={`badge badge-${status}`}>{status.replaceAll("_", " ")}</span>;
}
