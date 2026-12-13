import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { booking, item, itinerary, TRIP_ID, trip } from "../test/fixtures";
import { eventStream, fakeApi, json, problem, renderAt } from "../test/server";
import { Assistant } from "./Assistant";
import { BookingsView } from "./Bookings";
import { ItineraryView } from "./Itinerary";
import { SearchView } from "./Search";

const base = `/api/trips/${TRIP_ID}`;

describe("booking (US-07)", () => {
  it("shows changed terms and books only after the user reviews and confirms them", async () => {
    const changed = { ...booking().accepted, price: { amount: "85.00", currency: "USD" }, revision: "r2" };
    const server = fakeApi({
      [`GET ${base}/bookings`]: () => json([]),
      [`GET ${base}/itinerary`]: () => json(itinerary([item()])),
      [`POST ${base}/items/i1/bookings`]: ({ body }) =>
        (body as { revision: string }).revision === "r1"
          ? problem(409, "terms_changed", "The terms changed. Nothing was requested.", { current: changed })
          : json(booking(), 202),
    });
    const user = userEvent.setup();
    renderAt(<BookingsView trip={trip()} />);

    await user.click(await screen.findByRole("button", { name: "Book…" }));
    await user.click(screen.getByRole("button", { name: "Confirm booking request" }));
    expect(await screen.findByText(/New terms: \$85\.00, revision r2/)).toBeInTheDocument();
    // Nothing is sent again until the user reviews the new terms and confirms them.
    expect(server.to("POST", `${base}/items/i1/bookings`)).toHaveLength(1);

    await user.click(screen.getByRole("button", { name: "Review these terms" }));
    await user.click(screen.getByRole("button", { name: "Confirm booking request" }));
    expect(await screen.findByText(/has not confirmed it yet/)).toBeInTheDocument();
    expect(server.to("POST", `${base}/items/i1/bookings`).map((request) => request.body)).toEqual([
      { revision: "r1", price: { amount: "70.00", currency: "USD" } },
      { revision: "r2", price: { amount: "85.00", currency: "USD" } },
    ]);
  });

  it("shows an unknown outcome as unknown, with what happens next, and lets viewers only read", async () => {
    fakeApi({
      [`GET ${base}/bookings`]: () => json([booking()]),
      [`GET ${base}/itinerary`]: () => json(itinerary([item({ held: true })])),
    });
    renderAt(<BookingsView trip={trip("viewer")} />);

    expect(await screen.findByText("unknown")).toBeInTheDocument();
    expect(screen.getByText("not confirmed")).toBeInTheDocument();
    expect(screen.getByText("We keep asking the provider.")).toBeInTheDocument();
    expect(screen.queryByText("Book an item")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Check with the provider/ })).not.toBeInTheDocument();
  });
});

describe("itinerary (US-04, US-06)", () => {
  it("sends the version it showed, and reloads instead of overwriting a newer change", async () => {
    let loads = 0;
    const server = fakeApi({
      [`GET ${base}/itinerary`]: () => {
        loads += 1;
        return json(itinerary([item({ id: "i1", version: 4 }), item({ id: "i2", title: "Fado night" })]));
      },
      [`GET ${base}/budget`]: () => json({}),
      [`PATCH ${base}/items/i2`]: () =>
        problem(412, "version_conflict", "Bruno moved this item after you loaded it."),
    });
    const user = userEvent.setup();
    renderAt(<ItineraryView trip={trip()} />);

    const [, moveSecondUp] = await screen.findAllByRole("button", { name: "Move up" });
    await user.click(moveSecondUp as HTMLElement);

    expect(await screen.findByText(/Your change was not saved/)).toBeInTheDocument();
    const [moved] = server.to("PATCH", `${base}/items/i2`);
    expect(moved?.headers.get("If-Match")).toBe('"1"');
    expect(moved?.body).toEqual({ after: null });
    await waitFor(() => expect(loads).toBeGreaterThan(1));
  });
});

describe("itinerary prices (US-05, US-08)", () => {
  it("shows a price as confirmed only when the item's latest booking is confirmed", async () => {
    fakeApi({
      [`GET ${base}/itinerary`]: () =>
        json(
          itinerary([
            item({ id: "i1", title: "Alfama hotel", held: true }),
            item({ id: "i2", title: "Fado night", held: true }),
            item({ id: "i3", title: "Sintra trip" }),
          ]),
        ),
      [`GET ${base}/bookings`]: () =>
        json([
          booking({ id: "b1", item_id: "i1", attempt: 1, status: "failed" }),
          booking({ id: "b2", item_id: "i1", attempt: 2, status: "confirmed", price_status: "confirmed" }),
          booking({ id: "b3", item_id: "i2", status: "unknown" }),
        ]),
    });
    renderAt(<ItineraryView trip={trip()} />);

    const hotel = (await screen.findByText("Alfama hotel")).closest("li") as HTMLElement;
    await waitFor(() => expect(within(hotel).getAllByText("confirmed")).toHaveLength(2));
    expect(within(hotel).queryByText("estimate")).not.toBeInTheDocument();
    const fado = screen.getByText("Fado night").closest("li") as HTMLElement;
    expect(within(fado).getByText("unknown")).toBeInTheDocument();
    expect(within(fado).getByText("estimate")).toBeInTheDocument();
    expect(within(fado).queryByText("confirmed")).not.toBeInTheDocument();
    const sintra = screen.getByText("Sintra trip").closest("li") as HTMLElement;
    expect(within(sintra).getByText("estimate")).toBeInTheDocument();
  });
});

describe("search (US-03)", () => {
  it("keeps partial results useful and says which supplier failed and that prices are estimates", async () => {
    fakeApi({
      [`POST ${base}/searches`]: () =>
        json({
          id: "s1",
          trip_id: TRIP_ID,
          outcome: "partial",
          message: "Some suppliers did not answer; these results are incomplete.",
          query: { category: "accommodation", destination: "Lisbon", origin: null, starts_on: "2027-04-10", ends_on: "2027-04-17", travelers: 2 },
          results: [
            {
              offer_id: "hotel-1", provider_id: "supplier-a", category: "accommodation", title: "Belem Hotel",
              description: "", origin: null, destination: "Lisbon", starts_at: "2027-04-10T15:00:00+01:00",
              ends_at: "2027-04-17T11:00:00+01:00", travelers: 2, price: { amount: "626.50", currency: "USD" },
              price_status: "estimate", revision: "r1", valid_until: "2026-12-12T11:00:00Z", restrictions: [],
              available: true, expired: false, fits_budget: true, conflicts_with: [], in_itinerary: false,
              reasons: ["Fits the remaining budget"],
            },
          ],
          suppliers_failed: [{ provider_id: "supplier-b", code: "unavailable", message: "Did not answer in time." }],
          unavailable_count: 0, remaining_budget: null, reused: false, age_seconds: 0,
          as_of: "2026-12-12T10:00:00Z", searched_at: "2026-12-12T10:00:00Z",
          fetched_at: "2026-12-12T10:00:00Z", fresh_until: "2026-12-12T10:01:00Z",
        }),
    });
    const user = userEvent.setup();
    renderAt(<SearchView trip={trip("viewer")} />);
    await user.click(screen.getByRole("button", { name: "Search" }));

    expect(await screen.findByText("Belem Hotel")).toBeInTheDocument();
    expect(screen.getByText(/supplier-b: Did not answer in time/)).toBeInTheDocument();
    expect(screen.getByText("estimate")).toBeInTheDocument();
    // Viewers search but do not change the itinerary.
    expect(screen.queryByRole("button", { name: "Add to itinerary" })).not.toBeInTheDocument();
  });
});

describe("assistant (US-11)", () => {
  it("streams the answer and its tool calls, and leaves an incomplete answer out of the history", async () => {
    const answers = [
      eventStream(
        ["tool_call", { id: "c1", name: "get_trip", input: {} }],
        ["tool_result", { id: "c1", name: "get_trip", ok: true, error: null }],
        ["text", { text: "Your trip has " }],
        ["text", { text: "one item." }],
        ["done", { tool_calls: 1 }],
      ),
      eventStream(["text", { text: "Partial" }], ["error", { code: "timeout", message: "It took too long." }]),
      eventStream(["text", { text: "Ok." }], ["done", {}]),
    ];
    const server = fakeApi({ [`POST ${base}/assistant/messages`]: () => answers.shift() as Response });
    const user = userEvent.setup();
    renderAt(<Assistant trip={trip("viewer")} />);
    const ask = async (text: string) => {
      await user.type(screen.getByRole("textbox"), text);
      await user.click(screen.getByRole("button", { name: "Ask" }));
    };

    await ask("What is planned?");
    expect(await screen.findByText("Your trip has one item.")).toBeInTheDocument();
    expect(screen.getByText("get_trip")).toBeInTheDocument();
    await ask("Anything cheaper?");
    expect(await screen.findByText(/Incomplete answer: It took too long/)).toBeInTheDocument();
    await ask("Thanks");
    await screen.findByText("Ok.");

    const sent = server.to("POST", `${base}/assistant/messages`).map((request) => request.body);
    expect(sent[2]).toEqual({
      message: "Thanks",
      history: [
        { role: "user", text: "What is planned?" },
        { role: "assistant", text: "Your trip has one item." },
      ],
    });
  });
});
