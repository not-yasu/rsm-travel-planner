import { screen } from "@testing-library/react";
import { Route, Routes } from "react-router";

import { itinerary, TRIP_ID, trip } from "../test/fixtures";
import { fakeApi, json, renderAt } from "../test/server";
import { TripPage } from "./TripPage";

test("the section tabs lead to the trip's sections from any section, and mark the current one", async () => {
  fakeApi({
    [`GET /api/trips/${TRIP_ID}`]: () => json(trip()),
    [`GET /api/trips/${TRIP_ID}/itinerary`]: () => json(itinerary([])),
    [`GET /api/trips/${TRIP_ID}/bookings`]: () => json([]),
  });
  renderAt(
    <Routes>
      <Route path="/trips/:tripId/*" element={<TripPage />} />
    </Routes>,
    `/trips/${TRIP_ID}/itinerary`,
  );

  const overview = await screen.findByRole("link", { name: "Overview" });
  expect(overview).toHaveAttribute("href", `/trips/${TRIP_ID}`);
  expect(overview).not.toHaveAttribute("aria-current");
  expect(screen.getByRole("link", { name: "Search" })).toHaveAttribute("href", `/trips/${TRIP_ID}/search`);
  expect(screen.getByRole("link", { name: "Itinerary" })).toHaveAttribute("aria-current", "page");
});
