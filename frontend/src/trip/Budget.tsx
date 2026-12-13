import { useQuery } from "@tanstack/react-query";

import { api, formatInstant, formatMoney, type Trip, unwrap } from "../api/client";
import { keys } from "../live";
import { Badge, ErrorNotice, Loading, Notice } from "../ui";

/** Confirmed, in-progress and estimated amounts are told apart, never merged (US-05). */
export function BudgetView({ trip }: { trip: Trip }) {
  const budget = useQuery({
    queryKey: keys.budget(trip.id),
    queryFn: () =>
      unwrap(api.GET("/api/trips/{trip_id}/budget", { params: { path: { trip_id: trip.id } } })),
  });
  if (budget.isPending) return <Loading what="the budget" />;
  if (budget.error) return <ErrorNotice error={budget.error} retry={() => void budget.refetch()} />;
  const view = budget.data;

  return (
    <section>
      <table className="totals">
        <tbody>
          <tr>
            <th>Confirmed by the provider</th>
            <td>{formatMoney(view.totals.confirmed)}</td>
          </tr>
          <tr>
            <th>Booking in progress (not confirmed)</th>
            <td>{formatMoney(view.totals.in_progress)}</td>
          </tr>
          <tr>
            <th>Estimated (not booked)</th>
            <td>{formatMoney(view.totals.estimated)}</td>
          </tr>
          <tr>
            <th>Total</th>
            <td>
              <strong>{formatMoney(view.totals.total)}</strong> of {formatMoney(view.budget)} (
              {view.used_percent}%)
            </td>
          </tr>
          <tr>
            <th>Per traveler ({view.travelers})</th>
            <td>{view.per_traveler.map((share) => formatMoney(share)).join(" + ")}</td>
          </tr>
        </tbody>
      </table>
      {view.over_budget_by ? (
        <Notice kind="warning">Over budget by {formatMoney(view.over_budget_by)}.</Notice>
      ) : (
        <Notice kind="info">{formatMoney(view.remaining)} remaining.</Notice>
      )}
      {view.lines.length === 0 ? <Notice kind="info">No costs yet.</Notice> : null}
      <table>
        <thead>
          <tr>
            <th>Item</th>
            <th>Amount</th>
            <th>Status</th>
          </tr>
        </thead>
        <tbody>
          {view.lines.map((line) => (
            <tr key={line.item_id}>
              <td>
                {line.title} <small>{formatInstant(line.starts_at)}</small>
              </td>
              <td>{formatMoney(line.amount)}</td>
              <td>
                <Badge status={line.status} />{" "}
                {line.booking_status && line.booking_status !== line.status ? (
                  <>
                    booking <Badge status={line.booking_status} />{" "}
                  </>
                ) : null}
                {line.quote_expired ? <Badge status="quote_expired" /> : null}
                {line.needs_review ? <Badge status="needs_review" /> : null}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <details>
        <summary>How amounts are computed (as of {formatInstant(view.as_of)})</summary>
        <ul>
          {view.rules.map((rule) => (
            <li key={rule}>{rule}</li>
          ))}
        </ul>
      </details>
    </section>
  );
}
