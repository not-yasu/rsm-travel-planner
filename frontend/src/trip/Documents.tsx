import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, formatInstant, type Trip, type TripDocument, unwrap } from "../api/client";
import { keys } from "../live";
import { Badge, ErrorNotice, Loading, Notice } from "../ui";

/** Documents are generated in the background; status comes from live updates (US-09, US-10). */
export function Documents({ trip }: { trip: Trip }) {
  const queryClient = useQueryClient();
  const documents = useQuery({
    queryKey: keys.documents(trip.id),
    queryFn: () =>
      unwrap(api.GET("/api/trips/{trip_id}/documents", { params: { path: { trip_id: trip.id } } })),
  });
  const changed = () => void queryClient.invalidateQueries({ queryKey: keys.documents(trip.id) });
  const generate = useMutation({
    mutationFn: () =>
      unwrap(api.POST("/api/trips/{trip_id}/documents", { params: { path: { trip_id: trip.id } } })),
    onSuccess: changed,
  });
  const editor = trip.role !== "viewer";

  return (
    <section>
      {editor ? (
        <p>
          <button type="button" disabled={generate.isPending} onClick={() => generate.mutate()}>
            {generate.isPending ? "Requesting…" : "Generate a document of the trip as it is now"}
          </button>
        </p>
      ) : null}
      {generate.error ? <ErrorNotice error={generate.error} /> : null}
      {documents.isPending ? <Loading what="documents" /> : null}
      {documents.error ? (
        <ErrorNotice error={documents.error} retry={() => void documents.refetch()} />
      ) : null}
      {documents.data?.length === 0 ? <Notice kind="info">No documents yet.</Notice> : null}
      <ol className="items">
        {documents.data?.map((document) => (
          <DocumentRow key={document.id} trip={trip} document={document} editor={editor} onChange={changed} />
        ))}
      </ol>
    </section>
  );
}

function DocumentRow({
  trip,
  document,
  editor,
  onChange,
}: {
  trip: Trip;
  document: TripDocument;
  editor: boolean;
  onChange: () => void;
}) {
  const retry = useMutation({
    mutationFn: () =>
      unwrap(
        api.POST("/api/trips/{trip_id}/documents/{document_id}/retry", {
          params: { path: { trip_id: trip.id, document_id: document.id } },
        }),
      ),
    onSettled: onChange,
  });

  return (
    <li>
      <div>
        Trip as of {formatInstant(document.snapshot_at)} (version {document.trip_version}){" "}
        <Badge status={document.status} />
      </div>
      <div>{document.explanation}</div>
      {document.failure ? <Notice kind="warning">{document.failure}</Notice> : null}
      <small>
        Requested by {document.requested_by.display_name} · fingerprint {document.fingerprint.slice(0, 12)}
      </small>
      <div className="actions">
        {document.status === "ready" && document.download_url ? (
          <a href={document.download_url} download>
            Download PDF
          </a>
        ) : null}
        {document.status === "failed" && editor ? (
          <button type="button" disabled={retry.isPending} onClick={() => retry.mutate()}>
            Try again
          </button>
        ) : null}
        {retry.error ? <ErrorNotice error={retry.error} /> : null}
      </div>
    </li>
  );
}
