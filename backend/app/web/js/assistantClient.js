export function assistantApi(projectId, suffix = "") {
  return `/api/projects/${encodeURIComponent(projectId)}/assistant${suffix}`;
}

export function createAssistantClient(request) {
  async function load(projectId, conversationId = null) {
    const [context, notes, conversations] = await Promise.all([
      request(assistantApi(projectId, "/context")),
      request("/api/notes?limit=100"),
      request(assistantApi(projectId, "/conversations")),
    ]);
    let conversation = conversationId ? conversations.find((item) => item.id === conversationId) : conversations[0];
    if (conversationId && !conversation) throw new Error("The selected conversation is no longer available.");
    if (!conversation) {
      conversation = await request(assistantApi(projectId, "/conversations"), {
        method: "POST",
        body: JSON.stringify({ title: "Research Assistant" }),
      });
      conversations.unshift(conversation);
    }
    const detail = await request(assistantApi(projectId, `/conversations/${encodeURIComponent(conversation.id)}`));
    return {
      context,
      notes: notes.filter((note) => note.project_id === projectId && !note.ai_locked),
      conversations,
      conversation,
      messages: detail.messages,
    };
  }

  return {
    load,
    async createConversation(projectId) {
      return request(assistantApi(projectId, "/conversations"), {
        method: "POST",
        body: JSON.stringify({ title: "Research Assistant" }),
      });
    },
    async send(projectId, conversationId, content, noteIds) {
      return request(assistantApi(projectId, `/conversations/${encodeURIComponent(conversationId)}/messages`), {
        method: "POST",
        body: JSON.stringify({ content, note_ids: noteIds }),
      });
    },
    async refine(projectId, payload) {
      return request(assistantApi(projectId, "/ideas/refine"), {
        method: "POST",
        body: JSON.stringify(payload),
      });
    },
    async captureIdea(projectId, payload) {
      return request(assistantApi(projectId, "/capture/idea"), {
        method: "POST",
        body: JSON.stringify(payload),
      });
    },
    async captureNote(projectId, payload) {
      return request(assistantApi(projectId, "/capture/note"), {
        method: "POST",
        body: JSON.stringify(payload),
      });
    },
  };
}
