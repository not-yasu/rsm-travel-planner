import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { Link, useNavigate } from "react-router";

import { api, formatMoney, unwrap } from "../api/client";
import { keys } from "../live";
import { Badge, ErrorNotice, Loading, Notice } from "../ui";

export function Trips() {
  const trips = useQuery({ queryKey: keys.trips, queryFn: () => unwrap(api.GET("/api/trips")) });

  return (
    <section>
      <h1>Your trips</h1>
      {trips.isPending ? <Loading what="your trips" /> : null}
      {trips.error ? <ErrorNotice error={trips.error} retry={() => void trips.refetch()} /> : null}
      {trips.data?.length === 0 ? <Notice kind="info">No trips yet: create one below.</Notice> : null}
      <ul className="cards">
        {trips.data?.map((trip) => (
          <li key={trip.id}>
            <Link to={`/trips/${trip.id}`}>{trip.name}</Link> <Badge status={trip.role} />
            <div>
              {trip.destinations.join(", ")} · {trip.start_date} to {trip.end_date} ·{" "}
              {trip.travelers} travelers · budget {formatMoney(trip.budget)}
            </div>
          </li>
        ))}
      </ul>
      <CreateTrip />
    </section>
  );
}

function CreateTrip() {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const [form, setForm] = useState({
    name: "",
    destinations: "",
    start_date: "",
    end_date: "",
    travelers: "2",
    budget: "",
  });
  const create = useMutation({
    mutationFn: () =>
      unwrap(
        api.POST("/api/trips", {
          body: {
            name: form.name,
            destinations: form.destinations
              .split(",")
              .map((destination) => destination.trim())
              .filter(Boolean),
            start_date: form.start_date,
            end_date: form.end_date,
            travelers: Number(form.travelers),
            budget: { amount: form.budget, currency: "USD" },
          },
        }),
      ),
    onSuccess: (trip) => {
      void queryClient.invalidateQueries({ queryKey: keys.trips });
      void navigate(`/trips/${trip.id}`);
    },
  });
  const field = (name: keyof typeof form) => ({
    name,
    value: form[name],
    onChange: (event: { target: { value: string } }) =>
      setForm({ ...form, [name]: event.target.value }),
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    create.mutate();
  };

  return (
    <form className="panel" onSubmit={submit}>
      <h2>New trip</h2>
      <label>
        Name <input required {...field("name")} />
      </label>
      <label>
        Destinations (comma-separated) <input required {...field("destinations")} />
      </label>
      <label>
        Start <input type="date" required {...field("start_date")} />
      </label>
      <label>
        End <input type="date" required {...field("end_date")} />
      </label>
      <label>
        Travelers <input type="number" min={1} max={20} required {...field("travelers")} />
      </label>
      <label>
        Budget (USD){" "}
        <input inputMode="decimal" pattern="\d+(\.\d{1,2})?" required {...field("budget")} />
      </label>
      {create.error ? <ErrorNotice error={create.error} /> : null}
      <button type="submit" disabled={create.isPending}>
        {create.isPending ? "Creating…" : "Create trip"}
      </button>
    </form>
  );
}
