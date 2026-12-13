import { type FormEvent, useRef, useState } from "react";

import { ApiError, CSRF_HEADER, type Problem, type Schemas, type Trip } from "../api/client";
import { readEvents } from "../sse";
import { Badge, ErrorNotice, Notice } from "../ui";

type Turn = Schemas["TurnIn"];

interface ToolCall {
  id: string;
  name: string;
  ok?: boolean;
  error?: string | null;
}

interface Exchange {
  question: string;
  answer: string;
  tools: ToolCall[];
  state: "answering" | "done" | "failed";
  failure?: string;
}

// The API accepts at most 40 earlier turns (ADR-0034).
const MAX_HISTORY = 40;

/**
 * The read-only assistant (US-11). The conversation lives here, not on the server: earlier
 * completed exchanges are sent back as history. An answer that ends with an error is
 * marked incomplete and left out of the history.
 */
export function Assistant({ trip }: { trip: Trip }) {
  const [exchanges, setExchanges] = useState<Exchange[]>([]);
  const [message, setMessage] = useState("");
  const [error, setError] = useState<unknown>(null);
  const abort = useRef<AbortController | null>(null);
  const busy = exchanges.at(-1)?.state === "answering";

  const update = (change: (exchange: Exchange) => Exchange) =>
    setExchanges((all) => [...all.slice(0, -1), change(all.at(-1) as Exchange)]);

  const ask = async (event: FormEvent) => {
    event.preventDefault();
    const question = message.trim();
    if (!question) return;
    const history: Turn[] = exchanges
      .filter((exchange) => exchange.state === "done")
      .flatMap((exchange): Turn[] => [
        { role: "user", text: exchange.question },
        { role: "assistant", text: exchange.answer || "(no text)" },
      ])
      .slice(-MAX_HISTORY);
    setMessage("");
    setError(null);
    setExchanges((all) => [...all, { question, answer: "", tools: [], state: "answering" }]);
    abort.current = new AbortController();
    try {
      const response = await fetch(`/api/trips/${trip.id}/assistant/messages`, {
        method: "POST",
        headers: { "Content-Type": "application/json", [CSRF_HEADER]: "travel-planner-web" },
        body: JSON.stringify({ message: question, history }),
        signal: abort.current.signal,
      });
      if (!response.ok || !response.body) {
        throw new ApiError((await response.json().catch(() => ({}))) as Problem);
      }
      let ended = false;
      for await (const { name, data } of readEvents(response.body)) {
        const payload = data as Record<string, unknown>;
        if (name === "text") {
          update((ex) => ({ ...ex, answer: ex.answer + String(payload.text) }));
        } else if (name === "tool_call") {
          update((ex) => ({
            ...ex,
            tools: [...ex.tools, { id: String(payload.id), name: String(payload.name) }],
          }));
        } else if (name === "tool_result") {
          update((ex) => ({
            ...ex,
            tools: ex.tools.map((tool) =>
              tool.id === payload.id
                ? { ...tool, ok: Boolean(payload.ok), error: payload.error as string | null }
                : tool,
            ),
          }));
        } else if (name === "done") {
          ended = true;
          update((ex) => ({ ...ex, state: "done" }));
        } else if (name === "error") {
          ended = true;
          update((ex) => ({ ...ex, state: "failed", failure: String(payload.message) }));
        }
      }
      if (!ended) {
        update((ex) => ({ ...ex, state: "failed", failure: "The answer was cut off." }));
      }
    } catch (caught) {
      const stopped = caught instanceof DOMException && caught.name === "AbortError";
      update((ex) => ({ ...ex, state: "failed", failure: stopped ? "Stopped." : "No answer." }));
      if (!stopped) setError(caught);
    }
  };

  return (
    <section>
      <Notice kind="info">
        The assistant can read this trip and search options. It cannot change the itinerary or
        book anything: prices it mentions are estimates until you book.
      </Notice>
      {exchanges.map((exchange, index) => (
        <article key={index} className="exchange">
          <p className="question">{exchange.question}</p>
          {exchange.tools.length > 0 ? (
            <p>
              {exchange.tools.map((tool) => (
                <span key={tool.id} title={tool.error ?? undefined}>
                  <Badge
                    status={tool.ok === undefined ? "running" : tool.ok ? "ok" : "failed"}
                  />{" "}
                  {tool.name}{" "}
                </span>
              ))}
            </p>
          ) : null}
          <div className="answer">{exchange.answer}</div>
          {exchange.state === "answering" ? <p role="status">Answering…</p> : null}
          {exchange.state === "failed" ? (
            <Notice kind="warning">
              Incomplete answer: {exchange.failure} It is not part of the conversation.
            </Notice>
          ) : null}
        </article>
      ))}
      {error ? <ErrorNotice error={error} /> : null}
      <form onSubmit={(event) => void ask(event)}>
        <label>
          Ask about this trip{" "}
          <textarea
            value={message}
            maxLength={4000}
            onChange={(event) => setMessage(event.target.value)}
          />
        </label>
        <button type="submit" disabled={busy || !message.trim()}>
          Ask
        </button>
        {busy ? (
          <button type="button" onClick={() => abort.current?.abort()}>
            Stop
          </button>
        ) : null}
      </form>
    </section>
  );
}
