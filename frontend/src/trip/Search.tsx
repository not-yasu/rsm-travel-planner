import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";

import {
  api,
  formatInstant,
  formatMoney,
  type Schemas,
  type Search,
  type SearchResult,
  type Trip,
  unwrap,
} from "../api/client";
import { keys } from "../live";
import { Badge, ErrorNotice, Notice } from "../ui";

type Category = Schemas["SearchIn"]["category"];

export function SearchView({ trip }: { trip: Trip }) {
  const [form, setForm] = useState({
    category: "accommodation" as Category,
    destination: trip.destinations[0] ?? "",
    origin: "",
    starts_on: trip.start_date,
    ends_on: trip.end_date,
    travelers: String(trip.travelers),
  });
  const search = useMutation({
    mutationFn: () =>
      unwrap(
        api.POST("/api/trips/{trip_id}/searches", {
          params: { path: { trip_id: trip.id } },
          body: {
            category: form.category,
            destination: form.destination || null,
            origin: form.origin || null,
            starts_on: form.starts_on || null,
            ends_on: form.ends_on || null,
            travelers: form.travelers ? Number(form.travelers) : null,
          },
        }),
      ),
  });
  const field = (name: keyof typeof form) => ({
    name,
    value: form[name],
    onChange: (event: { target: { value: string } }) =>
      setForm({ ...form, [name]: event.target.value }),
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    search.mutate();
  };

  return (
    <section>
      <form className="panel inline" onSubmit={submit}>
        <label>
          What{" "}
          <select {...field("category")}>
            <option value="accommodation">Stays</option>
            <option value="transport">Transport</option>
            <option value="activity">Activities</option>
          </select>
        </label>
        <label>
          Where <input {...field("destination")} />
        </label>
        {form.category === "transport" ? (
          <label>
            From <input required {...field("origin")} />
          </label>
        ) : null}
        <label>
          From date <input type="date" {...field("starts_on")} />
        </label>
        <label>
          To date <input type="date" {...field("ends_on")} />
        </label>
        <label>
          Travelers <input type="number" min={1} max={20} {...field("travelers")} />
        </label>
        <button type="submit" disabled={search.isPending}>
          {search.isPending ? "Searching…" : "Search"}
        </button>
      </form>
      {search.error ? <ErrorNotice error={search.error} retry={() => search.mutate()} /> : null}
      {search.data ? <Results trip={trip} search={search.data} /> : null}
    </section>
  );
}

function Results({ trip, search }: { trip: Trip; search: Search }) {
  return (
    <>
      <Notice kind={search.outcome === "complete" ? "info" : "warning"}>
        {search.message} Prices are estimates from the provider, as of{" "}
        {formatInstant(search.as_of)} ({search.age_seconds} s ago
        {search.reused ? ", reused from a recent identical search" : ""}).
        {search.unavailable_count > 0
          ? ` ${search.unavailable_count} unavailable option(s) left out.`
          : ""}
      </Notice>
      {search.suppliers_failed.length > 0 ? (
        <ul className="warnings">
          {search.suppliers_failed.map((failure) => (
            <li key={failure.provider_id}>
              <Badge status="partial" /> {failure.provider_id}: {failure.message}
            </li>
          ))}
        </ul>
      ) : null}
      <ol className="items">
        {search.results.map((result) => (
          <ResultRow key={result.offer_id} trip={trip} result={result} />
        ))}
      </ol>
    </>
  );
}

function ResultRow({ trip, result }: { trip: Trip; result: SearchResult }) {
  const queryClient = useQueryClient();
  const add = useMutation({
    mutationFn: () =>
      unwrap(
        api.POST("/api/trips/{trip_id}/items", {
          params: { path: { trip_id: trip.id } },
          body: { offer_id: result.offer_id },
        }),
      ),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: keys.trip(trip.id) }),
  });
  const added = result.in_itinerary || add.isSuccess;

  return (
    <li>
      <div>
        <strong>{result.title}</strong> {formatMoney(result.price)} <Badge status="estimate" />{" "}
        {result.fits_budget ? <Badge status="fits_budget" /> : <Badge status="over_budget" />}
        {result.conflicts_with.length > 0 ? <Badge status="conflict" /> : null}
        {result.expired ? <Badge status="expired" /> : null}
      </div>
      <div>
        {formatInstant(result.starts_at)} – {formatInstant(result.ends_at)} ·{" "}
        {result.origin ? `${result.origin} → ` : ""}
        {result.destination} · {result.provider_id} · valid until {formatInstant(result.valid_until)}
      </div>
      <small>{[...result.reasons, ...result.restrictions].join(" · ")}</small>
      {trip.role !== "viewer" ? (
        <div className="actions">
          <button type="button" disabled={added || add.isPending} onClick={() => add.mutate()}>
            {added ? "In the itinerary" : add.isPending ? "Adding…" : "Add to itinerary"}
          </button>
          {add.error ? <ErrorNotice error={add.error} /> : null}
        </div>
      ) : null}
    </li>
  );
}
