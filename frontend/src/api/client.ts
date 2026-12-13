/**
 * The typed API client, generated from the backend's OpenAPI document (ADR-0023).
 *
 * Every request carries the session cookie (same origin) and the custom header the API
 * requires on state-changing requests (CSRF, ADR-0016). Errors arrive as RFC 9457 problem
 * details and are thrown as `ApiError`, which views branch on by `code`, never by wording.
 */
import createClient from "openapi-fetch";

import type { components, paths } from "./schema";

export type Schemas = components["schemas"];
export type Trip = Schemas["TripOut"];
export type Item = Schemas["ItemOut"];
export type Itinerary = Schemas["ItineraryOut"];
export type SearchResult = Schemas["ResultOut"];
export type Search = Schemas["SearchOut"];
export type Booking = Schemas["BookingOut"];
export type Terms = Schemas["TermsOut"];
export type TripDocument = Schemas["DocumentOut"];
export type Budget = Schemas["BudgetOut"];
export type Member = Schemas["MemberOut"];
export type User = Schemas["UserOut"];
export type Money = Schemas["Money"];
export type Role = Schemas["Role"];

export const CSRF_HEADER = "X-Requested-With";

export const api = createClient<paths>({
  // The page's own origin: the API is served beside it (ADR-0023).
  baseUrl: globalThis.location.origin,
  credentials: "same-origin",
  headers: { [CSRF_HEADER]: "travel-planner-web" },
  // Looked up on each call, so tests can replace fetch.
  fetch: (request) => globalThis.fetch(request),
});

export interface Problem {
  type?: string;
  title: string;
  status: number;
  detail?: string;
  code?: string;
  [extra: string]: unknown;
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string | undefined;
  readonly problem: Problem;

  constructor(problem: Problem) {
    super(problem.detail ?? problem.title);
    this.name = "ApiError";
    this.status = problem.status;
    this.code = problem.code;
    this.problem = problem;
  }
}

function asProblem(error: unknown, response: Response): Problem {
  if (error && typeof error === "object" && "status" in error && "title" in error) {
    return error as Problem;
  }
  // Not problem details: a proxy error page, or no body at all.
  return { title: response.statusText || "Request failed", status: response.status };
}

/** The response's data, or an `ApiError` with the problem the API returned. */
export async function unwrap<T>(
  request: Promise<{ data?: T; error?: unknown; response: Response }>,
): Promise<T> {
  let result: { data?: T; error?: unknown; response: Response };
  try {
    result = await request;
  } catch {
    // fetch itself failed: offline, the API down, or the connection reset.
    throw new ApiError({
      title: "The server could not be reached",
      status: 0,
      code: "network_error",
      detail: "Check your connection; nothing was confirmed by the server.",
    });
  }
  if (result.error !== undefined || !result.response.ok) {
    throw new ApiError(asProblem(result.error, result.response));
  }
  return result.data as T;
}

/** `If-Match` for a record at the version the user saw (ADR-0009). */
export function ifMatch(version: number): { "If-Match": string } {
  return { "If-Match": `"${version}"` };
}

export function formatMoney(money: Money | null | undefined): string {
  if (!money) return "—";
  // Amounts are decimal strings: shown as sent, never through floating point.
  const [whole = "0", cents = "00"] = money.amount.replace("-", "").split(".");
  const grouped = whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return `${money.amount.startsWith("-") ? "-" : ""}$${grouped}.${cents.padEnd(2, "0")}`;
}

export function formatInstant(iso: string | null | undefined): string {
  if (!iso) return "—";
  // Instants carry the local offset of the place (Q-019): show that local time.
  const match = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})/.exec(iso);
  return match ? `${match[1]} ${match[2]}` : iso;
}
