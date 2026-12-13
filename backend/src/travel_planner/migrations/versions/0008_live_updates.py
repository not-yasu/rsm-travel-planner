"""Change notices for live updates (ADR-0008, ADR-0035).

Every insert, update and delete of a trip, an item, a membership, a booking or a document
sends a notice on the ``trip_events`` channel. ``pg_notify`` runs inside the writing
transaction, so PostgreSQL delivers the notice only if that transaction commits, and every
writer (the API, the worker, a repair, a manual fix) sends it without having to remember.

A notice names the trip, the kind of record, its id, its version when it has one, and
whether it was deleted: never the record's data. Clients refetch through the API, which
checks permissions.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-12
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Table, the event its changes send, and the column that holds the trip's id.
_TABLES = [
    ("trips", "trip.changed", "id"),
    ("itinerary_items", "item.changed", "trip_id"),
    ("trip_members", "member.changed", "trip_id"),
    ("bookings", "booking.changed", "trip_id"),
    ("documents", "document.changed", "trip_id"),
]

_FUNCTION = """
CREATE FUNCTION notify_trip_change() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    changed jsonb := to_jsonb(CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END);
BEGIN
    PERFORM pg_notify('trip_events', jsonb_strip_nulls(jsonb_build_object(
        'trip', changed ->> TG_ARGV[1],
        'type', TG_ARGV[0],
        -- A membership has no id of its own: it is identified by its user.
        'id', coalesce(changed ->> 'id', changed ->> 'user_id'),
        'version', changed -> 'version',
        'deleted', CASE WHEN TG_OP = 'DELETE' THEN true END
    ))::text);
    RETURN NULL;
END;
$$
"""


def upgrade() -> None:
    op.execute(_FUNCTION)
    for table, event, trip_column in _TABLES:
        op.execute(
            f"CREATE TRIGGER notify_trip_change AFTER INSERT OR UPDATE OR DELETE ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION notify_trip_change('{event}', '{trip_column}')"
        )


def downgrade() -> None:
    for table, _, _ in _TABLES:
        op.execute(f"DROP TRIGGER notify_trip_change ON {table}")
    op.execute("DROP FUNCTION notify_trip_change()")
