"""Identity, sessions, trip membership and authorization (ADR-0016, ADR-0017).

Other modules use only what this package exports. Tables and ORM models stay private to
it (ADR-0002); import-linter enforces that.
"""

from travel_planner.access.api import CurrentUser, require_csrf_header, router, still_allowed
from travel_planner.access.policy import Action, Role
from travel_planner.access.service import (
    User,
    add_organizer,
    authorize,
    seed_test_users,
    trip_roles,
    users_by_id,
)

__all__ = [
    "Action",
    "CurrentUser",
    "Role",
    "User",
    "add_organizer",
    "authorize",
    "require_csrf_header",
    "router",
    "seed_test_users",
    "still_allowed",
    "trip_roles",
    "users_by_id",
]
