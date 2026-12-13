import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";

import { api, ApiError, ifMatch, type Role, type Trip, unwrap } from "../api/client";
import { keys } from "../live";
import { Badge, ErrorNotice, Loading, Notice } from "../ui";

export function Overview({ trip }: { trip: Trip }) {
  return (
    <>
      {trip.role === "organizer" ? <EditTrip trip={trip} /> : null}
      <Members trip={trip} />
    </>
  );
}

/** Changes go out with the version the organizer saw; a newer one is never overwritten (US-06). */
function EditTrip({ trip }: { trip: Trip }) {
  const queryClient = useQueryClient();
  const [form, setForm] = useState({
    name: trip.name,
    start_date: trip.start_date,
    end_date: trip.end_date,
    travelers: String(trip.travelers),
    budget: trip.budget.amount,
  });
  const [baseVersion, setBaseVersion] = useState(trip.version);
  const save = useMutation({
    mutationFn: () =>
      unwrap(
        api.PATCH("/api/trips/{trip_id}", {
          params: { path: { trip_id: trip.id } },
          headers: ifMatch(baseVersion),
          body: {
            name: form.name,
            start_date: form.start_date,
            end_date: form.end_date,
            travelers: Number(form.travelers),
            budget: { amount: form.budget, currency: "USD" },
          },
        }),
      ),
    onSuccess: (saved) => {
      setBaseVersion(saved.version);
      queryClient.setQueryData(keys.details(trip.id), saved);
      void queryClient.invalidateQueries({ queryKey: keys.trip(trip.id) });
    },
  });
  const conflict = save.error instanceof ApiError && save.error.code === "version_conflict";
  const current = conflict ? ((save.error as ApiError).problem.current as Trip) : undefined;
  const submit = (event: FormEvent) => {
    event.preventDefault();
    save.mutate();
  };
  const field = (name: keyof typeof form) => ({
    name,
    value: form[name],
    onChange: (event: { target: { value: string } }) =>
      setForm({ ...form, [name]: event.target.value }),
  });

  return (
    <form className="panel" onSubmit={submit}>
      <h2>Trip details</h2>
      <label>
        Name <input required {...field("name")} />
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
        Budget (USD) <input inputMode="decimal" required {...field("budget")} />
      </label>
      {current ? (
        <Notice kind="warning">
          {save.error?.message} Now: “{current.name}”, {current.start_date} to {current.end_date},{" "}
          {current.travelers} travelers, budget ${current.budget.amount}.{" "}
          <button
            type="button"
            onClick={() => {
              // Start again from the current version, keeping nothing of the stale edit.
              setForm({
                name: current.name,
                start_date: current.start_date,
                end_date: current.end_date,
                travelers: String(current.travelers),
                budget: current.budget.amount,
              });
              setBaseVersion(current.version);
              save.reset();
            }}
          >
            Load the current version
          </button>
        </Notice>
      ) : save.error ? (
        <ErrorNotice error={save.error} />
      ) : null}
      {save.isSuccess ? <Notice kind="success">Saved (version {save.data.version}).</Notice> : null}
      <button type="submit" disabled={save.isPending}>
        {save.isPending ? "Saving…" : "Save changes"}
      </button>
    </form>
  );
}

function Members({ trip }: { trip: Trip }) {
  const queryClient = useQueryClient();
  const members = useQuery({
    queryKey: keys.members(trip.id),
    queryFn: () =>
      unwrap(api.GET("/api/trips/{trip_id}/members", { params: { path: { trip_id: trip.id } } })),
  });
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<Exclude<Role, "organizer">>("viewer");
  const changed = () => void queryClient.invalidateQueries({ queryKey: keys.members(trip.id) });
  const share = useMutation({
    mutationFn: () =>
      unwrap(
        api.POST("/api/trips/{trip_id}/members", {
          params: { path: { trip_id: trip.id } },
          body: { email, role },
        }),
      ),
    onSuccess: () => {
      setEmail("");
      changed();
    },
  });
  const remove = useMutation({
    mutationFn: (userId: string) =>
      unwrap(
        api.DELETE("/api/trips/{trip_id}/members/{user_id}", {
          params: { path: { trip_id: trip.id, user_id: userId } },
        }),
      ),
    onSuccess: changed,
  });
  const organizer = trip.role === "organizer";

  return (
    <section className="panel">
      <h2>Participants</h2>
      {members.isPending ? <Loading what="participants" /> : null}
      {members.error ? <ErrorNotice error={members.error} /> : null}
      <ul className="plain">
        {members.data?.map((member) => (
          <li key={member.user.id}>
            {member.user.display_name} <small>{member.user.email}</small>{" "}
            <Badge status={member.role} />{" "}
            {organizer && member.role !== "organizer" ? (
              <button
                type="button"
                disabled={remove.isPending}
                onClick={() => remove.mutate(member.user.id)}
              >
                Remove
              </button>
            ) : null}
          </li>
        ))}
      </ul>
      {remove.error ? <ErrorNotice error={remove.error} /> : null}
      {organizer ? (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            share.mutate();
          }}
        >
          <label>
            Email <input type="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
          </label>
          <label>
            Access{" "}
            <select
              value={role}
              onChange={(e) => setRole(e.target.value as Exclude<Role, "organizer">)}
            >
              <option value="viewer">viewer</option>
              <option value="editor">editor</option>
            </select>
          </label>
          {share.error ? <ErrorNotice error={share.error} /> : null}
          <button type="submit" disabled={share.isPending}>
            Share
          </button>
        </form>
      ) : null}
    </section>
  );
}
