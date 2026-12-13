import { useQuery } from "@tanstack/react-query";
import { NavLink, Route, Routes, useParams } from "react-router";

import { api, ApiError, formatMoney, type Trip, unwrap } from "../api/client";
import { keys, type LiveStatus, useTripEvents } from "../live";
import { Assistant } from "../trip/Assistant";
import { BookingsView } from "../trip/Bookings";
import { BudgetView } from "../trip/Budget";
import { Documents } from "../trip/Documents";
import { ItineraryView } from "../trip/Itinerary";
import { Overview } from "../trip/Overview";
import { SearchView } from "../trip/Search";
import { Badge, ErrorNotice, Loading, Notice } from "../ui";

const LIVE_LABELS: Record<LiveStatus, string> = {
  connecting: "Connecting to live updates…",
  live: "Live",
  reconnecting: "Reconnecting: showing what was last loaded",
  closed: "Live updates stopped",
};

export function TripPage() {
  const { tripId = "" } = useParams();
  const live = useTripEvents(tripId);
  const trip = useQuery({
    queryKey: keys.details(tripId),
    queryFn: () => unwrap(api.GET("/api/trips/{trip_id}", { params: { path: { trip_id: tripId } } })),
  });

  if (trip.isPending) return <Loading what="the trip" />;
  if (trip.error) {
    if (trip.error instanceof ApiError && trip.error.status === 404) {
      return <Notice kind="warning">This trip does not exist, or you do not have access to it.</Notice>;
    }
    return <ErrorNotice error={trip.error} retry={() => void trip.refetch()} />;
  }
  return <TripLayout trip={trip.data} live={live} />;
}

function TripLayout({ trip, live }: { trip: Trip; live: LiveStatus }) {
  const tabs = [
    ["", "Overview"],
    ["itinerary", "Itinerary"],
    ["search", "Search"],
    ["budget", "Budget"],
    ["bookings", "Bookings"],
    ["documents", "Documents"],
    ["assistant", "Assistant"],
  ] as const;
  return (
    <section>
      <h1>
        {trip.name} <Badge status={trip.role} />
      </h1>
      <p>
        {trip.destinations.join(", ")} · {trip.start_date} to {trip.end_date} · {trip.travelers}{" "}
        travelers · budget {formatMoney(trip.budget)}{" "}
        <span className={`live live-${live}`} role="status">
          {LIVE_LABELS[live]}
        </span>
      </p>
      <nav className="tabs">
        {tabs.map(([path, label]) => (
          // Absolute: inside the `/trips/:tripId/*` route a relative link would resolve against
          // the current section (`.../itinerary/search`).
          <NavLink key={path} to={path ? `/trips/${trip.id}/${path}` : `/trips/${trip.id}`} end>
            {label}
          </NavLink>
        ))}
      </nav>
      <Routes>
        <Route index element={<Overview trip={trip} />} />
        <Route path="itinerary" element={<ItineraryView trip={trip} />} />
        <Route path="search" element={<SearchView trip={trip} />} />
        <Route path="budget" element={<BudgetView trip={trip} />} />
        <Route path="bookings" element={<BookingsView trip={trip} />} />
        <Route path="documents" element={<Documents trip={trip} />} />
        <Route path="assistant" element={<Assistant trip={trip} />} />
      </Routes>
    </section>
  );
}
