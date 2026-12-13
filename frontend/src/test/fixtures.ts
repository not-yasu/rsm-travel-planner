import type { Booking, Item, Itinerary, Trip } from "../api/client";

export const TRIP_ID = "11111111-1111-4111-8111-111111111111";
const alice = { id: "a1", display_name: "Alice" };

export function trip(role: Trip["role"] = "editor"): Trip {
  return {
    id: TRIP_ID,
    name: "Lisbon week",
    destinations: ["Lisbon"],
    start_date: "2027-04-10",
    end_date: "2027-04-17",
    travelers: 2,
    budget: { amount: "2500.00", currency: "USD" },
    role,
    version: 3,
    created_at: "2026-12-01T10:00:00Z",
    updated_at: "2026-12-01T10:00:00Z",
    updated_by: alice,
  };
}

export function item(overrides: Partial<Item> = {}): Item {
  return {
    id: "i1",
    offer_id: "tour-lis-alfama_20270411_p2",
    provider_id: "supplier-a",
    category: "activity",
    title: "Alfama walking tour",
    description: "",
    origin: null,
    destination: "Lisbon",
    starts_at: "2027-04-11T10:00:00+01:00",
    ends_at: "2027-04-11T12:00:00+01:00",
    travelers: 2,
    price: { amount: "70.00", currency: "USD" },
    price_status: "estimate",
    revision: "r1",
    quoted_at: "2026-12-01T10:00:00Z",
    valid_until: "2026-12-31T10:00:00Z",
    restrictions: [],
    available: true,
    held: false,
    version: 1,
    updated_at: "2026-12-01T10:00:00Z",
    updated_by: alice,
    ...overrides,
  };
}

export function itinerary(items: Item[]): Itinerary {
  return {
    trip_id: TRIP_ID,
    as_of: "2026-12-12T10:00:00Z",
    items,
    warnings: [],
    rules: [],
    costs: {
      budget: { amount: "2500.00", currency: "USD" },
      estimated_total: { amount: "70.00", currency: "USD" },
      remaining: { amount: "2430.00", currency: "USD" },
      over_budget_by: null,
    },
  };
}

export function booking(overrides: Partial<Booking> = {}): Booking {
  return {
    id: "b1",
    trip_id: TRIP_ID,
    item_id: "i1",
    status: "unknown",
    price_status: "not_confirmed",
    booked: false,
    attempt: 1,
    client_reference: "trip-x-item-i1-attempt-1",
    provider_booking_id: null,
    explanation: "The provider did not answer; the outcome is not known yet.",
    next_steps: ["We keep asking the provider."],
    needs_review: false,
    failure: null,
    history: [],
    accepted: {
      offer_id: "tour-lis-alfama_20270411_p2",
      provider_id: "supplier-a",
      category: "activity",
      title: "Alfama walking tour",
      starts_at: "2027-04-11T10:00:00+01:00",
      ends_at: "2027-04-11T12:00:00+01:00",
      travelers: 2,
      price: { amount: "70.00", currency: "USD" },
      revision: "r1",
      restrictions: [],
    },
    requested_by: alice,
    created_at: "2026-12-12T10:00:00Z",
    updated_at: "2026-12-12T10:00:00Z",
    resolved_at: null,
    ...overrides,
  };
}
