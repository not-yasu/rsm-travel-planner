"""HTTP surface of trip documents: request, follow, retry and download (US-09, US-10)."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Request, Response
from pydantic import AwareDatetime, BaseModel

from travel_planner.access import CurrentUser
from travel_planner.documents.service import Documents, DocumentView, FileUnavailableError, Status
from travel_planner.problems import Problem
from travel_planner.trips import UserRef

router = APIRouter(tags=["documents"])

_EXPLAINED: dict[str, tuple[str, list[str]]] = {
    "waiting": (
        "The document is waiting for the worker. The trip information it shows is already fixed.",
        ["Wait: this page shows when it is ready."],
    ),
    "in_progress": (
        "The document is being generated.",
        ["Wait: this page shows when it is ready."],
    ),
    "ready": ("The document is ready to download.", ["Download it."]),
    "failed": (
        "The document could not be generated. No file is offered for it.",
        ["Retry it: it is generated again from the same trip information."],
    ),
}


class DocumentOut(BaseModel):
    id: uuid.UUID
    trip_id: uuid.UUID
    status: Status
    explanation: str
    next_steps: list[str]
    # The moment of the trip information it shows, and the trip's version then.
    snapshot_at: AwareDatetime
    trip_version: int
    # SHA-256 of that information: documents that show the same thing share it.
    fingerprint: str
    requested_by: UserRef
    download_url: str | None
    # Of the stored file; set only when it is ready.
    sha256: str | None
    size_bytes: int | None
    failure: str | None
    # Why the latest attempt did not finish, while it is still being tried.
    last_error: str | None
    # Times its stored file was found missing or damaged and generated again.
    repairs: int
    created_at: AwareDatetime
    updated_at: AwareDatetime
    ready_at: AwareDatetime | None

    @classmethod
    def of(cls, view: DocumentView) -> DocumentOut:
        explanation, next_steps = _EXPLAINED[view.status]
        if view.status == "in_progress" and view.repairs and view.sha256 is not None:
            explanation = (
                "The stored file was missing or damaged; the document is being generated "
                "again from the same trip information."
            )
        ready = view.status == "ready"
        return cls(
            id=view.id,
            trip_id=view.trip_id,
            status=view.status,
            explanation=explanation,
            next_steps=next_steps,
            snapshot_at=view.snapshot_at,
            trip_version=view.trip_version,
            fingerprint=view.fingerprint,
            requested_by=UserRef.model_validate(view.requested_by),
            download_url=f"/api/trips/{view.trip_id}/documents/{view.id}/file" if ready else None,
            sha256=view.sha256 if ready else None,
            size_bytes=view.size_bytes if ready else None,
            failure=view.failure,
            last_error=view.last_error,
            repairs=view.repairs,
            created_at=view.created_at,
            updated_at=view.updated_at,
            ready_at=view.ready_at if ready else None,
        )


type _Responses = dict[int | str, dict[str, Any]]
_read_errors: _Responses = {
    401: {"description": "No valid session."},
    404: {"description": "No such trip or document, or you are not a participant."},
}
_edit_errors: _Responses = {
    **_read_errors,
    403: {"description": "Viewers cannot generate documents."},
}


def _documents(request: Request) -> Documents:
    documents: Documents = request.app.state.documents
    return documents


@router.post(
    "/trips/{trip_id}/documents",
    status_code=202,
    responses={**_edit_errors, 200: {"description": "The same document is already in progress."}},
)
async def request_document(
    trip_id: uuid.UUID, user: CurrentUser, request: Request, response: Response
) -> DocumentOut:
    """Ask for a PDF summary of the trip as it is now: itinerary, costs and booking statuses.

    The trip information is fixed now; the file is generated in the background. Asking
    again while the same document is in progress returns it (200).
    """
    view, created = await _documents(request).request(user, trip_id)
    response.status_code = 202 if created else 200
    response.headers["Location"] = f"/api/trips/{trip_id}/documents/{view.id}"
    return DocumentOut.of(view)


@router.get("/trips/{trip_id}/documents", responses=_read_errors)
async def list_documents(
    trip_id: uuid.UUID, user: CurrentUser, request: Request
) -> list[DocumentOut]:
    """Every document of the trip, newest first."""
    return [DocumentOut.of(view) for view in await _documents(request).list_for_trip(user, trip_id)]


@router.get("/trips/{trip_id}/documents/{document_id}", responses=_read_errors)
async def get_document(
    trip_id: uuid.UUID, document_id: uuid.UUID, user: CurrentUser, request: Request
) -> DocumentOut:
    return DocumentOut.of(await _documents(request).get(user, trip_id, document_id))


@router.post(
    "/trips/{trip_id}/documents/{document_id}/retry",
    status_code=202,
    responses={**_edit_errors, 409: {"description": "The document has not failed."}},
)
async def retry_document(
    trip_id: uuid.UUID, document_id: uuid.UUID, user: CurrentUser, request: Request
) -> DocumentOut:
    """Generate a failed document again, from the same trip information."""
    return DocumentOut.of(await _documents(request).retry(user, trip_id, document_id))


@router.get(
    "/trips/{trip_id}/documents/{document_id}/file",
    response_class=Response,
    responses={
        **_read_errors,
        200: {"content": {"application/pdf": {}}, "description": "The PDF."},
        409: {"description": "The document is not ready."},
        503: {"description": "The stored file was missing or damaged; it is being regenerated."},
    },
)
async def download_document(
    trip_id: uuid.UUID, document_id: uuid.UUID, user: CurrentUser, request: Request
) -> Response:
    """The PDF, only if it is ready and its file matches the checksum recorded for it."""
    try:
        view, data = await _documents(request).download(user, trip_id, document_id)
    except FileUnavailableError:
        raise Problem(
            503,
            "The document's file was missing or damaged. It is being generated again from the "
            "same trip information; try again shortly.",
            code="document_unavailable",
            headers={"Retry-After": "5"},
        ) from None
    return Response(
        content=data,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="trip-document-{view.id}.pdf"',
            "ETag": f'"{view.sha256}"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
