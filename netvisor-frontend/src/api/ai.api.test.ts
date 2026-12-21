import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { analyzeNode, analyzeSession, analyzeStream } from "@/api/ai.api";

function jsonResponse(body: unknown): Response {
  return {
    ok: true,
    json: async () => body,
  } as Response;
}

describe("analyze API chat_id body (#99)", () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    fetchMock.mockReset();
    fetchMock.mockResolvedValue(
      jsonResponse({
        answer_md: "briefing",
        insights: null,
        usage: { prompt_tokens: 1, completion_tokens: 1 },
        rate_limit: null,
        chat_id: "c1",
      }),
    );
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("posts {chat_id: null} when no chat is selected and returns the chat_id", async () => {
    const result = await analyzeSession("s1");

    expect(result.chat_id).toBe("c1");
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/sessions/s1/analyze");
    expect(init).toMatchObject({
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chat_id: null }),
    });
  });

  it("posts the current chat_id for stream and node analyses", async () => {
    await analyzeStream("s1", 7, { chatId: "chat-9" });
    let [, init] = fetchMock.mock.calls[0];
    expect(init.body).toBe(JSON.stringify({ chat_id: "chat-9" }));

    await analyzeNode("s1", "10.0.0.5", { chatId: "chat-9" });
    const [url, nodeInit] = fetchMock.mock.calls[1];
    expect(url).toBe("/api/sessions/s1/nodes/10.0.0.5/analyze");
    expect(nodeInit.body).toBe(JSON.stringify({ chat_id: "chat-9" }));
  });
});
