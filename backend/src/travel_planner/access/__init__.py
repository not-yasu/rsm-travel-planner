"""Identity and sessions (ADR-0016).

Other modules use only what this package exports: the ``User`` value, the ``CurrentUser``
dependency and the service functions. Tables and ORM models stay private to it (ADR-0002).
"""

from travel_planner.access.api import CurrentUser, require_csrf_header, router
from travel_planner.access.service import User, seed_test_users

__all__ = ["CurrentUser", "User", "require_csrf_header", "router", "seed_test_users"]
