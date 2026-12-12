"""Fixture catalogue and deterministic offer generation.

The catalogue defines logical suppliers, places and products: stays, routes and activities.
Offers are generated from a product, its dates and the party size, so any future date can be
searched without a pre-generated inventory. An offer id encodes everything needed to rebuild
the offer:

    <product code>_<YYYYMMDD>[_<YYYYMMDD>]_p<travelers>

Stays carry check-in and check-out dates; routes and activities carry the local date of
departure or start. Prices are totals for the whole party and the whole stay, segment or
activity, as the contract requires.
"""

from __future__ import annotations

from collections.abc import Collection, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo

Category = Literal["transport", "accommodation", "activity"]

EARLIEST_DATE = date(2000, 1, 1)
LATEST_DATE = date(2100, 12, 31)
ALL_WEEKDAYS = frozenset(range(7))


@dataclass(frozen=True)
class Supplier:
    id: str
    name: str
    categories: frozenset[Category]


@dataclass(frozen=True)
class Place:
    name: str
    timezone: ZoneInfo


@dataclass(frozen=True)
class Stay:
    code: str
    supplier_id: str
    place: Place
    title: str
    description: str
    nightly_rate: Decimal
    max_travelers: int
    check_in: time = time(15, 0)
    check_out: time = time(11, 0)
    min_nights: int = 1
    restrictions: tuple[str, ...] = ("Non-refundable simulated booking",)


@dataclass(frozen=True)
class Route:
    code: str
    supplier_id: str
    origin: Place
    destination: Place
    mode: Literal["Flight", "Train"]
    description: str
    departs: time
    duration: timedelta
    fare_per_traveler: Decimal
    max_travelers: int = 9
    restrictions: tuple[str, ...] = ()


@dataclass(frozen=True)
class Activity:
    code: str
    supplier_id: str
    place: Place
    title: str
    description: str
    starts: time
    duration: timedelta
    price_per_traveler: Decimal
    max_travelers: int
    weekdays: frozenset[int] = ALL_WEEKDAYS
    restrictions: tuple[str, ...] = ()


@dataclass(frozen=True)
class OfferTerms:
    """Catalogue terms of one offer. The quote adds the revision, validity and overrides."""

    id: str
    provider_id: str
    category: Category
    title: str
    description: str
    destination: str
    origin: str | None
    starts_at: datetime
    ends_at: datetime
    travelers: int
    list_price: Decimal
    restrictions: tuple[str, ...]


def _categories(*categories: Category) -> frozenset[Category]:
    return frozenset(categories)


SUPPLIERS: dict[str, Supplier] = {
    supplier.id: supplier
    for supplier in (
        Supplier("supplier-a", "Atlas Travel", _categories("accommodation", "transport")),
        Supplier("supplier-b", "Beacon Stays", _categories("accommodation", "activity")),
        Supplier("supplier-c", "Compass Journeys", _categories("transport", "activity")),
    )
}

LISBON = Place("Lisbon", ZoneInfo("Europe/Lisbon"))
BARCELONA = Place("Barcelona", ZoneInfo("Europe/Madrid"))
ROME = Place("Rome", ZoneInfo("Europe/Rome"))
LONDON = Place("London", ZoneInfo("Europe/London"))
MADRID = Place("Madrid", ZoneInfo("Europe/Madrid"))

# fmt: off
STAYS: tuple[Stay, ...] = (
    Stay("hotel-lis-alfama", "supplier-a", LISBON, "Alfama Riverside Hotel", "Double room with river view, breakfast included.", Decimal("140.00"), 2, ),
    Stay("hotel-lis-baixa", "supplier-a", LISBON, "Baixa Family Suites", "Two-bedroom suite with kitchenette.", Decimal("215.00"), 5, restrictions=("Non-refundable simulated booking", "Quiet hours from 22:00"), ),
    Stay("hotel-lis-belem", "supplier-b", LISBON, "Belem Garden Guesthouse", "Guesthouse room with garden access, no breakfast.", Decimal("89.50"), 3, restrictions=("Non-refundable simulated booking", "No elevator"), ),
    Stay("hotel-bcn-eixample", "supplier-a", BARCELONA, "Eixample Central Hotel", "Double room near Passeig de Gracia, breakfast included.", Decimal("165.00"), 2, ),
    Stay("hotel-bcn-gracia", "supplier-b", BARCELONA, "Gracia Apartment", "Three-bedroom apartment with balcony.", Decimal("198.00"), 6, min_nights=2, restrictions=("Non-refundable simulated booking", "Minimum stay of 2 nights"), ),
    Stay("hotel-rom-trastevere", "supplier-a", ROME, "Trastevere Inn", "Double room in a restored townhouse.", Decimal("132.00"), 2, ),
    Stay("hotel-rom-monti", "supplier-b", ROME, "Monti Residence", "Family room for up to four travelers, breakfast included.", Decimal("176.25"), 4, restrictions=("Non-refundable simulated booking", "City tax payable at the property"), ),
)

_CABIN_ONLY = ("Cabin baggage only",)
_NO_CHECKED_BAG = ("Checked baggage not included",)

ROUTES: tuple[Route, ...] = (
    Route("flight-a-lon-lis-0710", "supplier-a", LONDON, LISBON, "Flight", "Atlas Air AT 210, economy.", time(7, 10), timedelta(hours=2, minutes=45), Decimal("129.00"), restrictions=_CABIN_ONLY),
    Route("flight-c-lon-lis-1335", "supplier-c", LONDON, LISBON, "Flight", "Compass Air CJ 482, economy.", time(13, 35), timedelta(hours=2, minutes=40), Decimal("112.40"), restrictions=_NO_CHECKED_BAG),
    Route("flight-a-lis-lon-1820", "supplier-a", LISBON, LONDON, "Flight", "Atlas Air AT 211, economy.", time(18, 20), timedelta(hours=2, minutes=40), Decimal("134.00"), restrictions=_CABIN_ONLY),
    Route("flight-c-lis-lon-1005", "supplier-c", LISBON, LONDON, "Flight", "Compass Air CJ 483, economy.", time(10, 5), timedelta(hours=2, minutes=45), Decimal("108.90"), restrictions=_NO_CHECKED_BAG),
    Route("flight-c-mad-lis-0915", "supplier-c", MADRID, LISBON, "Flight", "Compass Air CJ 120, economy.", time(9, 15), timedelta(hours=1, minutes=20), Decimal("74.00")),
    Route("flight-a-mad-lis-1940", "supplier-a", MADRID, LISBON, "Flight", "Atlas Air AT 530, economy.", time(19, 40), timedelta(hours=1, minutes=25), Decimal("79.50")),
    Route("flight-c-lis-mad-1200", "supplier-c", LISBON, MADRID, "Flight", "Compass Air CJ 121, economy.", time(12, 0), timedelta(hours=1, minutes=15), Decimal("71.00")),
    Route("flight-a-lon-bcn-0830", "supplier-a", LONDON, BARCELONA, "Flight", "Atlas Air AT 340, economy.", time(8, 30), timedelta(hours=2, minutes=5), Decimal("98.00"), restrictions=_CABIN_ONLY),
    Route("flight-c-lon-bcn-1610", "supplier-c", LONDON, BARCELONA, "Flight", "Compass Air CJ 650, economy.", time(16, 10), timedelta(hours=2, minutes=5), Decimal("91.25")),
    Route("flight-a-bcn-lon-1915", "supplier-a", BARCELONA, LONDON, "Flight", "Atlas Air AT 341, economy.", time(19, 15), timedelta(hours=2, minutes=10), Decimal("102.00")),
    Route("train-c-mad-bcn-0800", "supplier-c", MADRID, BARCELONA, "Train", "High-speed train, standard class.", time(8, 0), timedelta(hours=2, minutes=30), Decimal("65.00"), restrictions=("Seat assigned at booking",)),
    Route("train-a-mad-bcn-1730", "supplier-a", MADRID, BARCELONA, "Train", "Intercity train, standard class.", time(17, 30), timedelta(hours=2, minutes=45), Decimal("58.90")),
    Route("train-c-bcn-mad-1800", "supplier-c", BARCELONA, MADRID, "Train", "High-speed train, standard class.", time(18, 0), timedelta(hours=2, minutes=30), Decimal("65.00"), restrictions=("Seat assigned at booking",)),
    Route("flight-a-lon-rom-0655", "supplier-a", LONDON, ROME, "Flight", "Atlas Air AT 760, economy.", time(6, 55), timedelta(hours=2, minutes=35), Decimal("141.00"), restrictions=_CABIN_ONLY),
    Route("flight-c-lon-rom-1420", "supplier-c", LONDON, ROME, "Flight", "Compass Air CJ 910, economy.", time(14, 20), timedelta(hours=2, minutes=30), Decimal("127.30")),
    Route("flight-a-rom-lon-1745", "supplier-a", ROME, LONDON, "Flight", "Atlas Air AT 761, economy.", time(17, 45), timedelta(hours=2, minutes=50), Decimal("139.00")),
    Route("flight-a-lis-bcn-1125", "supplier-a", LISBON, BARCELONA, "Flight", "Atlas Air AT 580, economy.", time(11, 25), timedelta(hours=1, minutes=55), Decimal("88.00")),
    Route("flight-c-bcn-rom-1040", "supplier-c", BARCELONA, ROME, "Flight", "Compass Air CJ 702, economy.", time(10, 40), timedelta(hours=1, minutes=45), Decimal("84.60")),
    Route("flight-c-rom-lis-1530", "supplier-c", ROME, LISBON, "Flight", "Compass Air CJ 715, economy.", time(15, 30), timedelta(hours=3), Decimal("118.00")),
)

ACTIVITIES: tuple[Activity, ...] = (
    Activity("tour-lis-alfama", "supplier-b", LISBON, "Alfama and tram 28 walking tour", "Guided walk through Alfama with a historic tram ride.", time(10, 0), timedelta(hours=3), Decimal("35.00"), 12, ),
    Activity("show-lis-fado", "supplier-b", LISBON, "Fado dinner show", "Traditional dinner with a live fado performance.", time(20, 30), timedelta(hours=2, minutes=30), Decimal("65.00"), 10, weekdays=frozenset({2, 3, 4, 5, 6}), restrictions=("Minimum age 12",), ),
    Activity("trip-lis-sintra", "supplier-c", LISBON, "Sintra day trip", "Guided day trip to the Sintra palaces, transport included.", time(9, 0), timedelta(hours=8), Decimal("79.00"), 8, ),
    Activity("tour-bcn-sagrada", "supplier-b", BARCELONA, "Sagrada Familia guided visit", "Skip-the-line guided visit of the basilica.", time(11, 0), timedelta(hours=2), Decimal("49.50"), 15, ),
    Activity("walk-bcn-tapas", "supplier-c", BARCELONA, "Gothic Quarter tapas walk", "Evening walk with tastings in four tapas bars.", time(19, 0), timedelta(hours=3), Decimal("72.00"), 10, restrictions=("Minimum age 18",), ),
    Activity("tour-rom-colosseum", "supplier-b", ROME, "Colosseum and Roman Forum tour", "Guided tour of the Colosseum, the Roman Forum and the Palatine Hill.", time(9, 30), timedelta(hours=3), Decimal("58.00"), 20, ),
    Activity("tour-rom-vatican", "supplier-c", ROME, "Vatican Museums early entry", "Early-entry guided visit of the Vatican Museums and the Sistine Chapel.", time(8, 0), timedelta(hours=3, minutes=30), Decimal("69.90"), 15, weekdays=frozenset({0, 1, 2, 3, 4, 5}), restrictions=("Shoulders and knees covered",), ),
)
# fmt: on

Product = Stay | Route | Activity


def _index(products: tuple[Product, ...]) -> dict[str, Product]:
    index: dict[str, Product] = {}
    for product in products:
        if "_" in product.code or product.code in index:
            raise RuntimeError(f"Invalid or duplicate product code: {product.code}")
        if product.supplier_id not in SUPPLIERS:
            raise RuntimeError(f"Unknown supplier for {product.code}: {product.supplier_id}")
        index[product.code] = product
    return index


PRODUCTS = _index((*STAYS, *ROUTES, *ACTIVITIES))


def _count(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _local(day: date, at: time, place: Place) -> datetime:
    return datetime.combine(day, at, tzinfo=place.timezone)


def _after(start: datetime, duration: timedelta, place: Place) -> datetime:
    """Add an absolute duration (correct across DST changes) and express it in local time."""
    return (start.astimezone(UTC) + duration).astimezone(place.timezone)


def stay_offer(stay: Stay, check_in: date, check_out: date, travelers: int) -> OfferTerms | None:
    nights = (check_out - check_in).days
    if nights < stay.min_nights or not 1 <= travelers <= stay.max_travelers:
        return None
    return OfferTerms(
        id=f"{stay.code}_{check_in:%Y%m%d}_{check_out:%Y%m%d}_p{travelers}",
        provider_id=stay.supplier_id,
        category="accommodation",
        title=f"{stay.title}, {_count(nights, 'night')}",
        description=(
            f"{stay.description} Total for {_count(travelers, 'traveler')} "
            f"and {_count(nights, 'night')}."
        ),
        destination=stay.place.name,
        origin=None,
        starts_at=_local(check_in, stay.check_in, stay.place),
        ends_at=_local(check_out, stay.check_out, stay.place),
        travelers=travelers,
        list_price=stay.nightly_rate * nights,
        restrictions=stay.restrictions,
    )


def route_offer(route: Route, day: date, travelers: int) -> OfferTerms | None:
    if not 1 <= travelers <= route.max_travelers:
        return None
    departs = _local(day, route.departs, route.origin)
    return OfferTerms(
        id=f"{route.code}_{day:%Y%m%d}_p{travelers}",
        provider_id=route.supplier_id,
        category="transport",
        title=f"{route.mode} {route.origin.name} to {route.destination.name}",
        description=f"{route.description} Total for {_count(travelers, 'traveler')}.",
        destination=route.destination.name,
        origin=route.origin.name,
        starts_at=departs,
        ends_at=_after(departs, route.duration, route.destination),
        travelers=travelers,
        list_price=route.fare_per_traveler * travelers,
        restrictions=route.restrictions,
    )


def activity_offer(activity: Activity, day: date, travelers: int) -> OfferTerms | None:
    if day.weekday() not in activity.weekdays or not 1 <= travelers <= activity.max_travelers:
        return None
    starts = _local(day, activity.starts, activity.place)
    return OfferTerms(
        id=f"{activity.code}_{day:%Y%m%d}_p{travelers}",
        provider_id=activity.supplier_id,
        category="activity",
        title=activity.title,
        description=f"{activity.description} Total for {_count(travelers, 'traveler')}.",
        destination=activity.place.name,
        origin=None,
        starts_at=starts,
        ends_at=_after(starts, activity.duration, activity.place),
        travelers=travelers,
        list_price=activity.price_per_traveler * travelers,
        restrictions=activity.restrictions,
    )


def _parse_day(text: str) -> date | None:
    if len(text) != 8 or not (text.isascii() and text.isdigit()):
        return None
    try:
        day = date(int(text[:4]), int(text[4:6]), int(text[6:]))
    except ValueError:
        return None
    return day if EARLIEST_DATE <= day <= LATEST_DATE else None


def _parse_travelers(text: str) -> int | None:
    digits = text.removeprefix("p")
    if digits == text or not (digits.isascii() and digits.isdigit()):
        return None
    return int(digits)


def offer_terms(offer_id: str) -> OfferTerms | None:
    """Rebuild an offer from its id, or return None if the id names no valid offer."""
    code, *middle = offer_id.split("_")
    if not middle:
        return None
    product = PRODUCTS.get(code)
    travelers = _parse_travelers(middle[-1])
    days = [_parse_day(text) for text in middle[:-1]]
    if product is None or travelers is None:
        return None
    terms: OfferTerms | None
    match product, days:
        case Stay(), [date() as check_in, date() as check_out]:
            terms = stay_offer(product, check_in, check_out, travelers)
        case Route(), [date() as day]:
            terms = route_offer(product, day, travelers)
        case Activity(), [date() as day]:
            terms = activity_offer(product, day, travelers)
        case _:
            terms = None
    # Only the canonical spelling of an id is valid ("p02" is not "p2").
    return terms if terms is not None and terms.id == offer_id else None


def _days(first: date, last: date) -> Iterator[date]:
    day = first
    while day <= last:
        yield day
        day += timedelta(days=1)


def _within(offer: OfferTerms, starts_on: date, ends_on: date, place: Place) -> bool:
    """Whether the offer fits the inclusive window of destination-local calendar dates."""
    starts = offer.starts_at.astimezone(place.timezone).date()
    ends = offer.ends_at.astimezone(place.timezone).date()
    return starts_on <= starts and ends <= ends_on


def search(
    category: Category,
    destination: str,
    origin: str | None,
    starts_on: date,
    ends_on: date,
    travelers: int,
    supplier_ids: Collection[str],
) -> list[OfferTerms]:
    """Catalogue offers that fit the party and the date window, in a stable order."""
    where = destination.casefold()
    found: list[OfferTerms] = []
    if category == "accommodation":
        for stay in STAYS:
            if stay.supplier_id in supplier_ids and stay.place.name.casefold() == where:
                offer = stay_offer(stay, starts_on, ends_on, travelers)
                if offer is not None and _within(offer, starts_on, ends_on, stay.place):
                    found.append(offer)
    elif category == "activity":
        for activity in ACTIVITIES:
            if activity.supplier_id in supplier_ids and activity.place.name.casefold() == where:
                for day in _days(starts_on, ends_on):
                    offer = activity_offer(activity, day, travelers)
                    if offer is not None and _within(offer, starts_on, ends_on, activity.place):
                        found.append(offer)
    else:
        start_from = (origin or "").casefold()
        for route in ROUTES:
            if (
                route.supplier_id in supplier_ids
                and route.origin.name.casefold() == start_from
                and route.destination.name.casefold() == where
            ):
                # The departure date is local to the origin; it can differ by one day from
                # the destination-local window, so look one day beyond each end.
                for day in _days(starts_on - timedelta(days=1), ends_on + timedelta(days=1)):
                    offer = route_offer(route, day, travelers)
                    if offer is not None and _within(offer, starts_on, ends_on, route.destination):
                        found.append(offer)
    return sorted(found, key=lambda offer: (offer.starts_at, offer.list_price, offer.id))
