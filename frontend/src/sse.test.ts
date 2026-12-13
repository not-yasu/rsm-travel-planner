import { describe, expect, it } from "vitest";

import { readEvents } from "./sse";

function chunked(...chunks: string[]): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder();
  return new ReadableStream({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      controller.close();
    },
  });
}

describe("readEvents", () => {
  it("parses events split anywhere across chunks", async () => {
    const stream = chunked('event: te', 'xt\ndata: {"text":"Hel', 'lo"}\n', '\nevent: done\ndata: {}\n\n');
    const seen = [];
    for await (const event of readEvents(stream)) seen.push(event);
    expect(seen).toEqual([
      { name: "text", data: { text: "Hello" } },
      { name: "done", data: {} },
    ]);
  });
});
