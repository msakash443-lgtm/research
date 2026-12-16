import test from "node:test";
import assert from "node:assert/strict";
import { assistantApi, createAssistantClient } from "../assistantClient.js";

const projectId = "project/one";
const conversationId = "conversation-1";

test("a missing conversation never silently redirects a draft to the most recent conversation", async () => {
  const request = makeRequest((path) => path.endsWith("/conversations") ? [{ id: "unrelated" }] : []);
  await assert.rejects(createAssistantClient(request).load(projectId, conversationId), /no longer available/);
  assert.ok(!request.calls.some(({ path }) => path.endsWith("/unrelated")));
});

function makeRequest(handler) {
  const calls = [];
  const request = async (path, options) => {
    calls.push({ path, options });
    return handler(path, options);
  };
  request.calls = calls;
  return request;
}

test("assistant client loads authoritative context, creates a project conversation, and limits note choices", async () => {
  const request = makeRequest(async (path, options) => {
    if (path.endsWith("/context")) return { stage: "protocol", blockers: [], suggested_questions: ["Next?"] };
    if (path === "/api/notes?limit=100") return [
      { id: "n1", project_id: projectId, ai_locked: false },
      { id: "n2", project_id: "other", ai_locked: false },
      { id: "n3", project_id: projectId, ai_locked: true },
    ];
    if (path.endsWith("/conversations") && !options) return [];
    if (path.endsWith("/conversations") && options?.method === "POST") return { id: conversationId, title: "Research Assistant" };
    if (path.endsWith(`/conversations/${conversationId}`)) return { messages: [{ id: "m1", role: "assistant", content: "Answer" }] };
    throw new Error(`Unexpected request: ${path}`);
  });
  const client = createAssistantClient(request);

  const session = await client.load(projectId);

  assert.deepEqual(session.notes.map((note) => note.id), ["n1"]);
  assert.equal(session.context.stage, "protocol");
  assert.deepEqual(session.messages.map((message) => message.id), ["m1"]);
  assert.equal(session.conversation.id, conversationId);
  assert.equal(request.calls[0].path, assistantApi(projectId, "/context"));
  assert.deepEqual(JSON.parse(request.calls[3].options.body), { title: "Research Assistant" });
});

test("assistant client reopens a selected persistent conversation without creating another", async () => {
  const request = makeRequest(async (path) => {
    if (path.endsWith("/context")) return {};
    if (path === "/api/notes?limit=100") return [];
    if (path.endsWith("/conversations")) return [{ id: conversationId, title: "Saved" }];
    if (path.endsWith(`/conversations/${conversationId}`)) return { messages: [] };
    throw new Error(`Unexpected request: ${path}`);
  });
  const client = createAssistantClient(request);

  const session = await client.load(projectId, conversationId);

  assert.equal(session.conversation.title, "Saved");
  assert.equal(request.calls.some((call) => call.options?.method === "POST"), false);
});

test("assistant client sends note context and supports explicit idea, refinement, and destination-note captures", async () => {
  const request = makeRequest(async () => ({ id: "saved" }));
  const client = createAssistantClient(request);
  await client.send(projectId, conversationId, "Question", ["note-1"]);
  await client.refine(projectId, { content: "Draft", conversation_id: conversationId, message_id: "message-1", stage: "protocol" });
  await client.captureIdea(projectId, { content: "Idea", conversation_id: conversationId, message_id: "message-1", stage: "protocol", text_origin: "ai" });
  await client.captureNote(projectId, { content: "Note", conversation_id: conversationId, stage: "protocol", text_origin: "human", destination_project_id: "project-2" });

  assert.deepEqual(request.calls.map(({ path }) => path), [
    assistantApi(projectId, `/conversations/${conversationId}/messages`),
    assistantApi(projectId, "/ideas/refine"),
    assistantApi(projectId, "/capture/idea"),
    assistantApi(projectId, "/capture/note"),
  ]);
  assert.deepEqual(request.calls.map(({ options }) => JSON.parse(options.body)), [
    { content: "Question", note_ids: ["note-1"] },
    { content: "Draft", conversation_id: conversationId, message_id: "message-1", stage: "protocol" },
    { content: "Idea", conversation_id: conversationId, message_id: "message-1", stage: "protocol", text_origin: "ai" },
    { content: "Note", conversation_id: conversationId, stage: "protocol", text_origin: "human", destination_project_id: "project-2" },
  ]);
});
