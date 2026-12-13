import { act, screen } from "@testing-library/react";
import { QueryClient } from "@tanstack/react-query";
import { describe, expect, it, vi } from "vitest";

import { applyEvent, keys, useTripEvents } from "./live";
import { FakeEventSource, renderAt } from "./test/server";

const TRIP = "t1";

function invalidated(name: string): string[] {
  const queryClient = new QueryClient();
  const spy = vi.spyOn(queryClient, "invalidateQueries");
  applyEvent(queryClient, TRIP, name);
  return spy.mock.calls.map(([filters]) => JSON.stringify(filters?.queryKey));
}

describe("applyEvent", () => {
  it("refetches the whole trip on ready and resync, since notices may have been lost", () => {
    for (const name of ["ready", "resync"]) {
      expect(invalidated(name)).toEqual([
        JSON.stringify(keys.trip(TRIP)),
        JSON.stringify(keys.trips),
      ]);
    }
  });

  it("refetches only what an event names", () => {
    expect(invalidated("item.changed")).toEqual([
      JSON.stringify(keys.itinerary(TRIP)),
      JSON.stringify(keys.budget(TRIP)),
    ]);
    expect(invalidated("document.changed")).toEqual([JSON.stringify(keys.documents(TRIP))]);
    expect(invalidated("booking.changed")).toContain(JSON.stringify(keys.itinerary(TRIP)));
  });
});

function Status() {
  return <p>{useTripEvents(TRIP)}</p>;
}

describe("useTripEvents", () => {
  it("is live after ready, says when it reconnects, and stops when access is lost", () => {
    FakeEventSource.instances = [];
    const { queryClient } = renderAt(<Status />);
    const spy = vi.spyOn(queryClient, "invalidateQueries");
    const source = FakeEventSource.instances[0];
    expect(source?.url).toBe(`/api/trips/${TRIP}/events`);
    expect(screen.getByText("connecting")).toBeInTheDocument();

    act(() => source?.emit("ready"));
    expect(screen.getByText("live")).toBeInTheDocument();
    expect(spy).toHaveBeenCalledWith({ queryKey: keys.trip(TRIP) });

    act(() => source?.fail());
    expect(screen.getByText("reconnecting")).toBeInTheDocument();

    act(() => source?.emit("access_lost"));
    expect(screen.getByText("closed")).toBeInTheDocument();
    expect(source?.readyState).toBe(FakeEventSource.CLOSED);
  });
});
