/**
 * Live updates for one trip (ADR-0008, ADR-0035).
 *
 * Events are hints, never state: each one invalidates the queries it names, and `ready`
 * (after every connect and reconnect) and `resync` invalidate the whole trip. So the view
 * converges on what the server has even when notices are lost; TanStack Query also refetches
 * on window focus and when the network comes back.
 */
import { type QueryClient, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";

export const keys = {
  me: ["me"] as const,
  trips: ["trips"] as const,
  trip: (tripId: string) => ["trip", tripId] as const,
  details: (tripId: string) => ["trip", tripId, "details"] as const,
  itinerary: (tripId: string) => ["trip", tripId, "itinerary"] as const,
  budget: (tripId: string) => ["trip", tripId, "budget"] as const,
  bookings: (tripId: string) => ["trip", tripId, "bookings"] as const,
  documents: (tripId: string) => ["trip", tripId, "documents"] as const,
  members: (tripId: string) => ["trip", tripId, "members"] as const,
};

/** What each event makes stale. A booking holds its item and changes the budget. */
const AFFECTS: Record<string, ((tripId: string) => readonly unknown[])[]> = {
  "trip.changed": [keys.details, keys.itinerary, keys.budget],
  "item.changed": [keys.itinerary, keys.budget],
  "booking.changed": [keys.bookings, keys.itinerary, keys.budget],
  "document.changed": [keys.documents],
  "member.changed": [keys.members],
};

export type LiveStatus = "connecting" | "live" | "reconnecting" | "closed";

/**
 * Starts over after signing in or out: drops everything cached for the previous user and asks the
 * API who is signed in now. Clearing the whole cache would also drop the query the shell observes,
 * which then never learns about the new session.
 */
export function newSession(queryClient: QueryClient): Promise<void> {
  queryClient.removeQueries({ predicate: (query) => query.queryKey[0] !== keys.me[0] });
  return queryClient.resetQueries({ queryKey: keys.me });
}

export function applyEvent(queryClient: QueryClient, tripId: string, name: string): void {
  if (name === "ready" || name === "resync") {
    void queryClient.invalidateQueries({ queryKey: keys.trip(tripId) });
    void queryClient.invalidateQueries({ queryKey: keys.trips });
    return;
  }
  if (name === "member.changed" || name === "trip.changed") {
    void queryClient.invalidateQueries({ queryKey: keys.trips });
  }
  for (const key of AFFECTS[name] ?? []) {
    void queryClient.invalidateQueries({ queryKey: key(tripId) });
  }
}

const EVENTS = ["ready", "resync", "access_lost", ...Object.keys(AFFECTS)];

/** Subscribe to a trip's events while mounted; returns the connection's status. */
export function useTripEvents(tripId: string): LiveStatus {
  const queryClient = useQueryClient();
  const [status, setStatus] = useState<LiveStatus>("connecting");

  useEffect(() => {
    const source = new EventSource(`/api/trips/${tripId}/events`);
    const listeners = EVENTS.map((name) => {
      const listener = () => {
        if (name === "ready") setStatus("live");
        if (name === "access_lost") {
          // The session ended or access was taken away: refetching shows which.
          source.close();
          setStatus("closed");
          applyEvent(queryClient, tripId, "resync");
          return;
        }
        applyEvent(queryClient, tripId, name);
      };
      source.addEventListener(name, listener);
      return [name, listener] as const;
    });
    // EventSource reconnects by itself; `ready` on the new connection triggers a refetch.
    source.onerror = () => {
      setStatus(source.readyState === EventSource.CLOSED ? "closed" : "reconnecting");
    };
    return () => {
      for (const [name, listener] of listeners) source.removeEventListener(name, listener);
      source.close();
    };
  }, [queryClient, tripId]);

  return status;
}
