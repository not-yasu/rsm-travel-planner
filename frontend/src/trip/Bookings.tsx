import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import {
  api,
  ApiError,
  type Booking,
  formatInstant,
  formatMoney,
  type Item,
  type Terms,
  type Trip,
  unwrap,
} from "../api/client";
import { keys } from "../live";
import { Badge, ErrorNotice, Loading, Notice } from "../ui";

/** Unresolved outcomes are shown as such: never as booked, never as failed (US-08). */
const SETTLED = new Set(["confirmed", "failed", "rejected"]);

export function useBookings(tripId: string) {
  return useQuery({
    queryKey: keys.bookings(tripId),
    queryFn: () =>
      unwrap(api.GET("/api/trips/{trip_id}/bookings", { params: { path: { trip_id: tripId } } })),
  });
}

/** Each item's latest booking attempt, by item id. */
export function latestBookings(bookings: Booking[] | undefined): Map<string, Booking> {
  const latest = new Map<string, Booking>();
  for (const booking of bookings ?? []) {
    const seen = latest.get(booking.item_id);
    if (!seen || booking.attempt > seen.attempt) latest.set(booking.item_id, booking);
  }
  return latest;
}

export function BookingsView({ trip }: { trip: Trip }) {
  const bookings = useBookings(trip.id);
  const itinerary = useQuery({
    queryKey: keys.itinerary(trip.id),
    queryFn: () =>
      unwrap(api.GET("/api/trips/{trip_id}/itinerary", { params: { path: { trip_id: trip.id } } })),
  });

  return (
    <section>
      {trip.role !== "viewer" ? (
        <section className="panel">
          <h2>Book an item</h2>
          {itinerary.isPending ? <Loading what="the itinerary" /> : null}
          {itinerary.error ? <ErrorNotice error={itinerary.error} /> : null}
          {itinerary.data?.items.filter((item) => !item.held).length === 0 ? (
            <Notice kind="info">Every item is booked or being booked.</Notice>
          ) : null}
          <ul className="plain">
            {itinerary.data?.items
              .filter((item) => !item.held)
              .map((item) => <BookItem key={item.id} trip={trip} item={item} />)}
          </ul>
        </section>
      ) : null}
      <h2>Bookings</h2>
      {bookings.isPending ? <Loading what="bookings" /> : null}
      {bookings.error ? <ErrorNotice error={bookings.error} retry={() => void bookings.refetch()} /> : null}
      {bookings.data?.length === 0 ? <Notice kind="info">Nothing booked yet.</Notice> : null}
      <ol className="items">
        {bookings.data?.map((booking) => <BookingRow key={booking.id} trip={trip} booking={booking} />)}
      </ol>
    </section>
  );
}

/**
 * The request carries the revision and price the user is looking at. If the provider's
 * terms changed, nothing is requested and the new terms are shown for an explicit choice.
 */
function BookItem({ trip, item }: { trip: Trip; item: Item }) {
  const queryClient = useQueryClient();
  const [terms, setTerms] = useState({ revision: item.revision, price: item.price });
  const [confirming, setConfirming] = useState(false);
  const book = useMutation({
    mutationFn: () =>
      unwrap(
        api.POST("/api/trips/{trip_id}/items/{item_id}/bookings", {
          params: { path: { trip_id: trip.id, item_id: item.id } },
          body: terms,
        }),
      ),
    onSuccess: () => {
      setConfirming(false);
      void queryClient.invalidateQueries({ queryKey: keys.trip(trip.id) });
    },
  });
  const changed =
    book.error instanceof ApiError && book.error.code === "terms_changed"
      ? (book.error.problem.current as Terms)
      : undefined;

  return (
    <li>
      <strong>{item.title}</strong> at {formatMoney(terms.price)}{" "}
      <small>(terms revision {terms.revision})</small>{" "}
      {!confirming && !changed ? (
        <button type="button" onClick={() => setConfirming(true)}>
          Book…
        </button>
      ) : null}
      {confirming && !changed ? (
        <span>
          Book {item.title} for {formatMoney(terms.price)}?{" "}
          <button type="button" disabled={book.isPending} onClick={() => book.mutate()}>
            {book.isPending ? "Checking current terms…" : "Confirm booking request"}
          </button>{" "}
          <button type="button" onClick={() => setConfirming(false)}>
            Cancel
          </button>
        </span>
      ) : null}
      {changed ? (
        <Notice kind="warning">
          {book.error?.message} New terms: {formatMoney(changed.price)}, revision {changed.revision},{" "}
          {formatInstant(changed.starts_at)} – {formatInstant(changed.ends_at)}.{" "}
          {changed.restrictions.join(" · ")}{" "}
          <button
            type="button"
            onClick={() => {
              setTerms({ revision: changed.revision, price: changed.price });
              book.reset();
              setConfirming(true);
            }}
          >
            Review these terms
          </button>{" "}
          <button type="button" onClick={() => book.reset()}>
            Do not book
          </button>
        </Notice>
      ) : book.error ? (
        <ErrorNotice error={book.error} />
      ) : null}
      {book.isSuccess ? (
        <Notice kind="info">
          Request recorded: the provider has not confirmed it yet. Its status is below.
        </Notice>
      ) : null}
    </li>
  );
}

function BookingRow({ trip, booking }: { trip: Trip; booking: Booking }) {
  const queryClient = useQueryClient();
  const check = useMutation({
    mutationFn: () =>
      unwrap(
        api.POST("/api/trips/{trip_id}/bookings/{booking_id}/check", {
          params: { path: { trip_id: trip.id, booking_id: booking.id } },
        }),
      ),
    onSettled: () => void queryClient.invalidateQueries({ queryKey: keys.bookings(trip.id) }),
  });

  return (
    <li>
      <div>
        <strong>{booking.accepted.title}</strong> {formatMoney(booking.accepted.price)}{" "}
        <Badge status={booking.status} />{" "}
        {booking.price_status !== booking.status ? <Badge status={booking.price_status} /> : null}
        {booking.needs_review ? <Badge status="needs_review" /> : null}
      </div>
      <div>{booking.explanation}</div>
      {booking.next_steps.length > 0 ? (
        <ul>
          {booking.next_steps.map((step) => (
            <li key={step}>{step}</li>
          ))}
        </ul>
      ) : null}
      <small>
        Attempt {booking.attempt} · reference {booking.client_reference}
        {booking.provider_booking_id ? ` · provider booking ${booking.provider_booking_id}` : ""} ·
        requested by {booking.requested_by.display_name} on {formatInstant(booking.created_at)}
      </small>
      <details>
        <summary>History</summary>
        <ol>
          {booking.history.map((event) => (
            <li key={`${event.at}-${event.to_status}`}>
              {formatInstant(event.at)}: {event.from_status ?? "—"} → {event.to_status}
              {event.cause ? ` (${event.cause})` : ""}
            </li>
          ))}
        </ol>
      </details>
      {trip.role !== "viewer" && !SETTLED.has(booking.status) ? (
        <div className="actions">
          <button type="button" disabled={check.isPending} onClick={() => check.mutate()}>
            {check.isPending ? "Asking…" : "Check with the provider now"}
          </button>
          {check.error ? <ErrorNotice error={check.error} /> : null}
        </div>
      ) : null}
    </li>
  );
}
