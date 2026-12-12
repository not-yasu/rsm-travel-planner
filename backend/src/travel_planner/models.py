"""Registry of ORM models.

Import every module that defines models here, so Alembic's autogenerate and the
schema drift test see the complete metadata.
"""

from travel_planner.access import models as access_models
from travel_planner.search import models as search_models
from travel_planner.trips import models as trips_models

__all__ = ["access_models", "search_models", "trips_models"]
