import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router";

import {
  api,
  ApiError,
  formatInstant,
  formatMoney,
  ifMatch,
  type Item,
  type Trip,
  unwrap,
} from "../api/client";
import { keys } from "../live";
import { Badge, ErrorNotice, Loading, Notice } from "../ui";
import { latestBookings, useBookings } from "./Bookings";

export function ItineraryView({ trip }: { trip: Trip }) {
  const queryClient = useQueryClient();
  const itinerary = useQuery({
    queryKey: keys.itinerary(trip.id),
    queryFn: () =>
      unwrap(api.GET("/api/trips/{trip_id}/itinerary", { params: { path: { trip_id: trip.id } } })),
  });
  // The itinerary does not know about bookings (ADR-0032); each item's booking comes from the
  // bookings list. Until that loads, or if it fails, every price is shown as an estimate.
  const bookings = useBookings(trip.id);
  const refetch = () => void queryClient.invalidateQueries({ queryKey: keys.trip(trip.id) });
  const path = (item: Item) => ({ path: { trip_id: trip.id, item_id: item.id } });

  // Each change is sent with the item's version as loaded: a change someone else made in
  // the meantime is never overwritten (412), and the list is reloaded to show it.
  const move = useMutation({
    mutationFn: ({ item, after }: { item: Item; after: string | null }) =>
      unwrap(
        api.PATCH("/api/trips/{trip_id}/items/{item_id}", {
          params: path(item),
          headers: ifMatch(item.version),
          body: { after },
        }),
      ),
    onSettled: refetch,
  });
  const remove = useMutation({
    mutationFn: (item: Item) =>
      unwrap(
        api.DELETE("/api/trips/{trip_id}/items/{item_id}", {
          params: path(item),
          headers: ifMatch(item.version),
        }),
      ),
    onSettled: refetch,
  });
  const requote = useMutation({
    mutationFn: (item: Item) =>
      unwrap(api.POST("/api/trips/{trip_id}/items/{item_id}/quote", { params: path(item) })),
    onSettled: refetch,
  });

  if (itinerary.isPending) return <Loading what="the itinerary" />;
  if (itinerary.error) {
    return <ErrorNotice error={itinerary.error} retry={() => void itinerary.refetch()} />;
  }
  const { items, warnings, costs, as_of } = itinerary.data;
  const booked = latestBookings(bookings.data);
  const editor = trip.role !== "viewer";
  const changeError = move.error ?? remove.error ?? requote.error;

  return (
    <section>
      <p>
        Total {formatMoney(costs.estimated_total)} of {formatMoney(costs.budget)}
        {costs.over_budget_by ? (
          <strong className="over"> · over budget by {formatMoney(costs.over_budget_by)}</strong>
        ) : (
          <> · {formatMoney(costs.remaining)} left</>
        )}{" "}
        <small>
          (as of {formatInstant(as_of)}; the <Link to="../budget">budget</Link> separates confirmed
          prices from estimates)
        </small>
      </p>
      {changeError ? <ChangeError error={changeError} /> : null}
      {requote.data ? (
        <Notice kind={requote.data.changed ? "warning" : "success"}>
          {requote.data.changed
            ? `The provider's terms for ${requote.data.item.title} changed: now ${formatMoney(requote.data.item.price)}.`
            : `The terms for ${requote.data.item.title} are unchanged.`}
        </Notice>
      ) : null}
      {warnings.length > 0 ? (
        <ul className="warnings">
          {warnings.map((warning, index) => (
            <li key={`${warning.code}-${index}`}>
              <Badge status="warning" /> {warning.message}
            </li>
          ))}
        </ul>
      ) : null}
      {items.length === 0 ? (
        <Notice kind="info">
          Nothing planned yet. <Link to="../search">Search for options</Link> to add them.
        </Notice>
      ) : null}
      <ol className="items">
        {items.map((item, index) => {
          const booking = booked.get(item.id);
          const confirmed = booking?.status === "confirmed";
          return (
            <li key={item.id}>
              <div>
                <strong>{item.title}</strong> <Badge status={item.category} />{" "}
                {booking ? (
                  <Link to="../bookings">
                    booking <Badge status={booking.status} />
                  </Link>
                ) : item.held ? (
                  <Badge status="booking" />
                ) : null}
                {!item.available ? <Badge status="unavailable" /> : null}
              </div>
              <div>
                {formatInstant(item.starts_at)} – {formatInstant(item.ends_at)} · {item.destination} ·{" "}
                {formatMoney(item.price)}{" "}
                {confirmed ? (
                  <Badge status="confirmed" />
                ) : (
                  <>
                    <Badge status="estimate" /> quoted {formatInstant(item.quoted_at)}, valid until{" "}
                    {formatInstant(item.valid_until)}
                  </>
                )}
              </div>
              {item.restrictions.length > 0 ? <small>{item.restrictions.join(" · ")}</small> : null}
              {editor ? (
                <div className="actions">
                  <button
                    type="button"
                    disabled={index === 0 || move.isPending}
                    onClick={() =>
                      move.mutate({ item, after: index >= 2 ? (items[index - 2]?.id ?? null) : null })
                    }
                  >
                    Move up
                  </button>
                  <button
                    type="button"
                    disabled={index === items.length - 1 || move.isPending}
                    onClick={() => move.mutate({ item, after: items[index + 1]?.id ?? null })}
                  >
                    Move down
                  </button>
                  <button
                    type="button"
                    disabled={requote.isPending || item.held}
                    onClick={() => requote.mutate(item)}
                  >
                    Check current price
                  </button>
                  <button
                    type="button"
                    disabled={remove.isPending || item.held}
                    onClick={() => remove.mutate(item)}
                  >
                    Remove
                  </button>
                </div>
              ) : null}
            </li>
          );
        })}
      </ol>
    </section>
  );
}

function ChangeError({ error }: { error: Error }) {
  if (error instanceof ApiError && error.code === "version_conflict") {
    return (
      <Notice kind="warning">
        Someone changed this item after you loaded it. Your change was not saved; the itinerary
        now shows the current version.
      </Notice>
    );
  }
  return <ErrorNotice error={error} />;
}
