import { $, $$, el, emptyCard, toast, saveOnce, label, formatDate } from "./js/dom.js";
import { errorCard } from "./js/steps/common.js";
import { request, projectApi } from "./js/api.js";
import { STAGES, STEPS, GROUPS, GUIDES, STEP_IDS, SCREEN_STAGE, screenInChain, stepStatus, setStageChain, stageLabel, stagesWithoutScreen } from "./js/workflow.js";
import { renderMemory } from "./js/memory.js";
import { aiLevel } from "./js/aiLevels.js";
import { renderInbox, refreshInboxAfterSync } from "./js/inbox.js";
import { parseInboxRoute } from "./js/inboxLogic.js";
import { readMemoryCollapsed, writeMemoryCollapsed } from "./js/memoryPanelLogic.js";
import { enqueueCapture, flushOutbox, pendingCount, registerOfflineSync, sendCapture } from "./js/offlineOutbox.js";
import { renderInvitations } from "./js/invitations.js";
import { renderPrivacy } from "./js/privacy.js";
import { parsePrivacyRoute } from "./js/privacyLogic.js";
import { answerStageQuestion, stageAssistantState } from "./js/stageAssistantLogic.js";
import { createAssistantClient } from "./js/assistantClient.js";

import overview from "./js/steps/overview.js";
import guide from "./js/steps/guide.js";
import scope from "./js/steps/scope.js";
import criteria from "./js/steps/criteria.js";
import search from "./js/steps/search.js";
import results from "./js/steps/results.js";
import sources from "./js/steps/sources.js";
import screen from "./js/steps/screen.js";
import evidence from "./js/steps/evidence.js";
import verification from "./js/steps/verification.js";
import gaps from "./js/steps/gaps.js";
import ask from "./js/steps/ask.js";
import write from "./js/steps/write.js";
import figures from "./js/steps/figures.js";
import approvals from "./js/steps/approvals.js";
import team from "./js/steps/team.js";
import activity from "./js/steps/activity.js";

const STEP_MODULES = { overview, guide, scope, criteria, search, results, sources, screen, evidence, verification, gaps, ask, write, figures, approvals, team, activity };

const state = {
  user: null,
  projects: [],
  activeProject: null,
  role: null,
  currentStep: "overview",
  summary: {},
  cache: { profiles: null, connectors: null, guide: null },
  pollTimer: null,
};

let assistantState = null;
let assistantContextData = null;
let assistantProjectId = null;
let assistantConversationId = null;
let assistantConversationList = [];
let assistantMessages = [];
let assistantNotes = [];
let assistantIdeaMessageId = null;
let assistantIdeaOrigin = "human";
let assistantLoadToken = 0;
const assistantClient = createAssistantClient(request);

function assistantWritable() {
  return ["owner", "co_author"].includes(state.role);
}

function assistantStage() {
  return state.summary.stage?.stage || state.activeProject?.stage || "unknown";
}

function selectAssistantTab(tabName) {
  document.querySelectorAll("[data-assistant-tab]").forEach((tab) => tab.classList.toggle("active", tab.dataset.assistantTab === tabName));
  ["chat", "ideas", "notes"].forEach((tab) => { $(`#assistant-${tab}-tab`).hidden = tab !== tabName; });
}

function clearAssistantDrafts() {
  $("#assistant-form").reset();
  $("#assistant-note-form").reset();
  $("#assistant-idea-text").value = "";
  $("#assistant-note-choices").replaceChildren();
  assistantIdeaMessageId = null;
  assistantIdeaOrigin = "human";
}

function sameAssistantSession(projectId, conversationId) {
  return state.activeProject?.id === projectId && assistantProjectId === projectId && assistantConversationId === conversationId;
}

function resetAssistant() {
  assistantLoadToken += 1;
  assistantProjectId = null;
  assistantConversationId = null;
  assistantConversationList = [];
  assistantContextData = null;
  assistantMessages = [];
  assistantNotes = [];
  clearAssistantDrafts();
  for (const id of ["messages", "conversation", "project-context", "idea-list", "note-destination", "suggestions", "gate"]) {
    $(`#assistant-${id}`).replaceChildren();
  }
  selectAssistantTab("chat");
  $("#assistant-panel").classList.remove("is-open");
  $("#assistant-panel").hidden = true;
  $("#assistant-button").setAttribute("aria-expanded", "false");
}

function renderAssistantStages() {
  assistantState = stageAssistantState(state.summary, STAGES.map(([stage, gate, stageLabelText]) => ({ stage, gate, label: stageLabelText })));
  $("#assistant-stage-list").replaceChildren(...assistantState.stages.map((stage) =>
    el("div", { className: stage.current ? "assistant-stage-current" : "assistant-stage-option", text: `${stage.current ? "Current: " : ""}${stage.label}` }),
  ));
  $("#assistant-local-guidance").textContent = answerStageQuestion("What should I do next?", assistantState);
}

function renderAssistantContext() {
  const stage = assistantContextData?.stage || assistantStage();
  const gate = assistantContextData?.pending_gate;
  const blockers = assistantContextData?.blockers || [];
  $("#assistant-gate").textContent = `Current stage: ${label(stage)}${gate ? ` · Pending decision: ${gate}` : ""}`;
  const context = $("#assistant-project-context");
  const items = blockers.map((blocker) => {
    const item = el("li");
    item.append(el("strong", { text: blocker.id }), document.createTextNode(` ${blocker.message}`));
    if (blocker.fix) item.append(el("p", { className: "muted small", text: blocker.fix }));
    return item;
  });
  context.replaceChildren(
    el("p", { className: "muted small", text: `Authoritative project context · ${label(stage)}${gate ? ` · ${gate} pending` : ""}` }),
    ...(items.length ? [el("ul", { className: "assistant-context-list", children: items })] : [el("p", { className: "muted small", text: "No current exit-condition blockers." })]),
  );
  const questions = assistantContextData?.suggested_questions || ["What should I do next?", "What is blocking progress?"];
  $("#assistant-suggestions").replaceChildren(...questions.map((question) => {
    const button = el("button", { className: "quiet-button small", type: "button", text: question });
    button.addEventListener("click", () => { $("#assistant-form [name=content]").value = question; });
    return button;
  }));
}

function renderAssistantConversations() {
  const select = $("#assistant-conversation");
  select.replaceChildren(...assistantConversationList.map((conversation) =>
    el("option", { text: `${conversation.title} · ${formatDate(conversation.updated_at)}`, attrs: { value: conversation.id } }),
  ));
  select.value = assistantConversationId || "";
}

function renderAssistantDestinations() {
  const select = $("#assistant-note-destination");
  select.replaceChildren(...state.projects.map((project) =>
    el("option", { text: project.title, attrs: { value: project.id } }),
  ));
  select.value = assistantProjectId || "";
}

function renderAssistantNoteChoices() {
  const list = $("#assistant-note-choices");
  const selectedIds = new Set($$("input[name=assistant-note-id]:checked", list).map((input) => input.value));
  if (!assistantNotes.length) {
    list.replaceChildren(el("p", { className: "muted small", text: "No unlocked notes are available in this project." }));
    return;
  }
  list.replaceChildren(...assistantNotes.map((note) => {
    const checkbox = el("input", { type: "checkbox", attrs: { name: "assistant-note-id", value: note.id } });
    checkbox.addEventListener("change", () => {
      if (checkbox.checked && $$("input[name=assistant-note-id]:checked", list).length > 20) {
        checkbox.checked = false;
        toast("Select no more than 20 notes as assistant context.");
      }
    });
    checkbox.checked = selectedIds.has(note.id);
    const title = note.title || note.body.slice(0, 90) || "Untitled note";
    return el("label", { className: "assistant-note-choice", children: [checkbox, document.createTextNode(` ${title}`)] });
  }));
}

function renderAssistantMessages() {
  const messages = assistantMessages.slice(-12);
  if (!messages.length) {
    $("#assistant-messages").replaceChildren(el("p", { className: "muted small", text: "Start a conversation. The assistant can explain the current state but cannot make project decisions." }));
    return;
  }
  $("#assistant-messages").replaceChildren(...messages.map((message) => {
    const kind = message.role === "user" ? "user" : "assistant";
    const block = el("article", { className: `assistant-message ${kind}${message.status === "failed" ? " failed" : ""}` });
    block.append(el("p", { text: `${message.role === "user" ? "You" : "Assistant"}: ${message.content}` }));
    if (message.status === "failed") block.append(el("p", { className: "muted small", text: "This response failed and was not completed." }));
    if (message.model_id) block.append(el("p", { className: "muted small assistant-provenance", text: `Model: ${message.model_id}${message.prompt_version ? ` · Prompt: ${message.prompt_version}` : ""}` }));
    if (message.role === "assistant" && message.status === "completed" && assistantWritable()) {
      const actions = el("div", { className: "assistant-message-actions" });
      const save = el("button", { className: "quiet-button small", type: "button", text: "Save as idea" });
      save.addEventListener("click", () => { void saveAssistantIdea(message.content, message.id, "ai"); });
      const refine = el("button", { className: "quiet-button small", type: "button", text: "Refine as idea" });
      refine.addEventListener("click", () => {
        $("#assistant-idea-text").value = message.content;
        assistantIdeaMessageId = message.id;
        assistantIdeaOrigin = "ai";
        selectAssistantTab("ideas");
      });
      actions.append(save, refine);
      block.append(actions);
    }
    return block;
  }));
}

function renderAssistantIdeas() {
  const items = Array.isArray(state.summary.context) ? state.summary.context.filter((item) => item.kind === "idea") : [];
  $("#assistant-idea-list").replaceChildren(...items.map((item) => el("li", { text: item.content })));
}

function renderAssistantSession(session) {
  assistantContextData = session.context;
  assistantConversationId = session.conversation.id;
  assistantConversationList = session.conversations;
  assistantMessages = session.messages;
  assistantNotes = session.notes;
  if (!$("#assistant-idea-text").value) {
    assistantIdeaMessageId = [...assistantMessages].reverse().find((message) => message.role === "assistant" && message.status === "completed")?.id || null;
  }
  const writable = assistantWritable();
  $("#assistant-idea-write-controls").hidden = !writable;
  $("#assistant-idea-readonly").hidden = writable;
  $("#assistant-note-form").hidden = !writable;
  $("#assistant-note-readonly").hidden = writable;
  renderAssistantContext();
  renderAssistantConversations();
  renderAssistantNoteChoices();
  renderAssistantMessages();
  renderAssistantIdeas();
  $("#assistant-status").textContent = "Project context is current. Model responses are advisory; decisions and approvals remain with your team.";
}

async function loadAssistantSession(projectId, conversationId = null) {
  const token = ++assistantLoadToken;
  if (conversationId !== assistantConversationId) {
    clearAssistantDrafts();
    assistantConversationId = null;
    $("#assistant-messages").replaceChildren();
  }
  $("#assistant-status").textContent = "Loading project context and conversation…";
  try {
    const session = await assistantClient.load(projectId, conversationId);
    if (token !== assistantLoadToken || state.activeProject?.id !== projectId) return;
    assistantProjectId = projectId;
    renderAssistantDestinations();
    renderAssistantSession(session);
  } catch (error) {
    if (token !== assistantLoadToken) return;
    $("#assistant-status").textContent = `Assistant unavailable: ${error.message}`;
    $("#assistant-messages").replaceChildren(el("p", { className: "assistant-message assistant", text: `Local guidance: ${answerStageQuestion("What should I do next?", assistantState)}` }));
  }
}

async function openAssistant() {
  if (!state.activeProject) return;
  const button = $("#assistant-button");
  if (button.disabled) return;
  button.disabled = true;
  const panel = $("#assistant-panel");
  panel.hidden = false;
  requestAnimationFrame(() => panel.classList.add("is-open"));
  button.setAttribute("aria-expanded", "true");
  renderAssistantStages();
  try {
    await loadAssistantSession(state.activeProject.id, assistantConversationId);
  } finally {
    button.disabled = false;
  }
}

function closeAssistant() {
  const panel = $("#assistant-panel");
  panel.classList.remove("is-open");
  $("#assistant-button").setAttribute("aria-expanded", "false");
  window.setTimeout(() => { if (!panel.classList.contains("is-open")) panel.hidden = true; }, 220);
}

async function saveAssistantIdea(content, messageId, origin) {
  if (!assistantWritable() || !assistantProjectId || !assistantConversationId || !messageId || !content.trim()) {
    toast("Ask the assistant a question before saving an idea.");
    return false;
  }
  const projectId = assistantProjectId;
  const conversationId = assistantConversationId;
  try {
    const item = await assistantClient.captureIdea(projectId, {
      content: content.trim(), conversation_id: conversationId, message_id: messageId,
      stage: assistantStage(), text_origin: origin,
    });
    if (state.activeProject?.id === projectId && assistantProjectId === projectId && Array.isArray(state.summary.context)) {
      state.summary.context.push(item);
      renderAssistantIdeas();
    }
    toast("Idea saved to project memory.");
    return sameAssistantSession(projectId, conversationId);
  } catch (error) {
    toast(error.message);
    return false;
  }
}
async function saveAssistantNote() {
  const content = $("#assistant-note-text").value.trim();
  const title = $("#assistant-note-title").value.trim();
  if (!content || !assistantProjectId || !assistantConversationId) return;
  const projectId = assistantProjectId;
  const conversationId = assistantConversationId;
  const destinationProjectId = $("#assistant-note-destination").value;
  try {
    const note = await assistantClient.captureNote(projectId, {
      content, title: title || null, conversation_id: conversationId,
      stage: assistantStage(), text_origin: "human", destination_project_id: destinationProjectId,
    });
    toast(`Note saved to ${state.projects.find((project) => project.id === note.project_id)?.title || "the selected project"}.`);
    if (sameAssistantSession(projectId, conversationId)) {
      $("#assistant-note-form").reset();
      $("#assistant-note-destination").value = projectId;
      await loadAssistantSession(projectId, conversationId);
    }
  } catch (error) {
    toast(error.message);
  }
}


const captureSyncs = new Map();

function syncOfflineCaptures() {
  const ownerId = state.user?.id;
  if (!ownerId) return;
  if (!captureSyncs.has(ownerId)) {
    const chooseConflict = () => {
      if (state.user?.id !== ownerId) return null;
      const answer = window.prompt("Offline capture conflict. Choose mine, theirs, or both.", "mine");
      return ["mine", "theirs", "both"].includes(answer) ? answer : null;
    };
    const sync = flushOutbox(ownerId, chooseConflict).then(async (result) => {
      if (state.user?.id !== ownerId) return;
      if (result.sent) toast(`Synced ${result.sent} offline capture${result.sent === 1 ? "" : "s"}.`);
      // Keep open Inbox edit forms intact when replay changes a note (X.94).
      await refreshInboxAfterSync(result);
    }).finally(() => captureSyncs.delete(ownerId));
    captureSyncs.set(ownerId, sync);
  }
  return captureSyncs.get(ownerId);
}

registerOfflineSync(syncOfflineCaptures);

function buildCtx() {
  const role = state.role;
  return {
    project: state.activeProject,
    user: state.user,
    role,
    canWrite: role === "owner" || role === "co_author",
    isOwner: role === "owner",
    summary: state.summary,
    cache: state.cache,
    refresh,
    navigate,
  };
}

function navigate(stepId) {
  if (!state.activeProject) return;
  window.location.hash = `#/p/${state.activeProject.id}/${stepId}`;
}

function parseHash() {
  const match = window.location.hash.match(/^#\/p\/([^/]+)\/([^/]+)$/);
  if (!match) return null;
  return { projectId: match[1], stepId: match[2] };
}

function memberRole() {
  const members = state.summary.members || [];
  const mine = members.find((m) => m.user_id === state.user?.id);
  return mine?.role || null;
}

// On phones/tablets the project rail and research memory are off-canvas drawers opened from the
// top bar; on wider screens the memory sidebar can instead be collapsed to a two-column layout.
// Only one drawer is open at a time; the rest of the page is inert while one is open.
function setDrawer(name) {
  const wasOpen = document.body.classList.contains("nav-open") ? "nav" : document.body.classList.contains("memory-open") ? "memory" : null;
  document.body.classList.remove("nav-open", "memory-open");
  $(".topbar").inert = false;
  $("#step-view").inert = false;
  $("#nav-toggle").setAttribute("aria-expanded", String(name === "nav"));
  $("#memory-toggle").setAttribute("aria-expanded", String(name === "memory"));
  if (name) {
    document.body.classList.add(`${name}-open`);
    $(".topbar").inert = true;
    $("#step-view").inert = true;
    (name === "nav" ? $("#new-project") : $("#memory-sidebar")).focus();
  } else if (wasOpen) {
    (wasOpen === "nav" ? $("#nav-toggle") : $("#memory-toggle")).focus();
  }
}

// The server marks the page when research figures are switched on (M8.10); the screen is hidden while they are off.
function stepOffered(stepId) {
  return stepId !== "figures" || document.documentElement.dataset.researchFigures === "on";
}

function stepLink(step) {
  const { status, count } = stepStatus(step.id, state.summary);
  const classes = ["step-link", `step-status-${status}`];
  if (state.currentStep === step.id) classes.push("active");
  const a = el("a", { className: classes.join(" "), href: `#/p/${state.activeProject.id}/${step.id}` });
  const glyph = status === "done" ? "✓" : status === "attention" ? "!" : status === "todo" ? "○" : "";
  a.append(el("span", { children: [el("span", { className: "step-glyph", text: glyph }), document.createTextNode(` ${step.title}`)] }));
  if (count) a.append(el("span", { className: "step-count", text: String(count) }));
  a.addEventListener("click", () => setDrawer(null));
  return a;
}

function renderProjectList() {
  const list = $("#project-list");
  const focusedId = list.contains(document.activeElement) ? document.activeElement.dataset.projectId : null;
  const items = state.projects.map((project) => {
    const active = state.activeProject?.id === project.id;
    const a = el("a", { className: `project-item${active ? " active" : ""}`, text: project.title, href: `#/p/${project.id}/overview` });
    a.dataset.projectId = project.id;
    a.addEventListener("click", () => setDrawer(null));
    return a;
  });
  list.replaceChildren(...items);
  const toFocus = items.find((item) => item.dataset.projectId === focusedId);
  if (toFocus) toFocus.focus();
}

function renderShell() {
  renderProjectList();
  $("#idea-button").hidden = !(state.activeProject && (state.role === "owner" || state.role === "co_author"));
  $("#assistant-button").hidden = !state.activeProject;
  $("#memory-toggle").hidden = !state.activeProject;
  if (!state.activeProject) {
    $("#role-chip").hidden = true;
    $("#ai-chip").hidden = true;
    $("#assistant-panel").hidden = true;
    return;
  }
  $("#crumb").textContent = state.activeProject.title;
  $("#role-chip").hidden = !state.role;
  if (state.role) {
    $("#role-chip").textContent = label(state.role);
    $("#role-chip").title = ["supervisor", "reviewer"].includes(state.role)
      ? "You can view everything; supervisors approve gates. Editing is for owners and co-authors."
      : "";
  }
  const level = aiLevel(state.activeProject.ai_involvement);
  $("#ai-chip").hidden = false;
  $("#ai-chip").textContent = level.label;
  $("#ai-chip").title = level.help;
  const stageName = state.summary.stage?.stage;
  const idx = STAGES.findIndex(([name]) => name === stageName);
  $("#progress-block").hidden = false;
  $("#stage-progress-label").textContent = `Stage ${idx + 1} of ${STAGES.length} · ${idx >= 0 ? stageLabel(STAGES[idx]) : label(stageName || "")}`;
  $("#stage-progress").value = idx >= 0 ? idx : 0;

  const chain = state.summary.stage?.chain;
  const navSteps = STEPS.filter((step) => stepOffered(step.id) && (step.id !== "gaps" || screenInChain(step.id, chain)));
  const rail = $("#step-rail");
  rail.replaceChildren(...navSteps.filter((step) => !step.group).map(stepLink));
  GROUPS.forEach((group) => {
    rail.append(el("p", { className: "step-group-label", text: group.toUpperCase() }));
    navSteps.filter((step) => step.group === group).forEach((step) => rail.append(stepLink(step)));
  });

  const laterList = $("#later-stages-list");
  laterList.replaceChildren();
  stagesWithoutScreen().forEach((entry) => {
    const [, gate] = entry;
    laterList.append(el("li", { text: gate ? `${stageLabel(entry)} (${gate})` : stageLabel(entry) }));
  });
  $("#later-stages").hidden = false;
}

const STEP_DEPENDENCIES = {
  overview: ["stage", "gates"],
  guide: ["stage"],
  scope: ["context", "gates", "stage"],
  criteria: ["criteria", "seeds"],
  search: ["searches", "gates", "stage"],
  results: ["prisma", "knownItems", "seeds"],
  sources: ["sources"],
  gaps: ["stage", "gates"],
  ask: ["runs"],
  approvals: ["stage", "gates", "staleArtifacts"],
  team: ["members"],
  activity: [],
};

// Dialogs that belong to the account, not to a step: moving to another view leaves them open.
const ACCOUNT_DIALOGS = new Set(["capture-dialog", "notes-dialog", "project-dialog"]);

// Ends the step on screen (X.297). Its element is replaced, not emptied, so a render, timer or shortcut still in flight
// is left holding a detached node and can't bring its controls back. The shallow copy keeps the data-* attributes that
// Evidence sets for Verification. Its dialogs close too: their forms would act on whichever project is open next.
function closeStep() {
  write.leave();
  $$("dialog[open]").filter((dialog) => !ACCOUNT_DIALOGS.has(dialog.id)).forEach((dialog) => dialog.close());
  const old = $("#step-body");
  const body = old.cloneNode(false);
  body.append(el("p", { className: "muted", text: "Loading…" }));
  old.replaceWith(body);
}

async function renderStep(stepId) {
  const step = STEPS.find((s) => s.id === stepId) || STEPS[0];
  const screenStages = SCREEN_STAGE[step.id];
  const stageNames = Array.isArray(screenStages) ? screenStages : [screenStages];
  const chain = state.summary.stage?.chain || [];
  const requiredStages = stageNames.map((name) => chain.find((item) => item.stage === name)?.label || label(name)).join(" or ");
  $("#step-group").textContent = step.group || "Project";
  $("#step-title").textContent = step.title;
  $("#step-purpose").textContent = GUIDES[stepId]?.what || "";
  const body = $("#step-body");
  const failedKey = (STEP_DEPENDENCIES[stepId] || []).find((key) => state.summary.errors?.[key]);
  if (failedKey) {
    body.replaceChildren(errorCard(state.summary.errors[failedKey], refresh));
  } else if (!screenInChain(step.id, state.summary.stage?.chain)) {
    body.replaceChildren(emptyCard("Not part of this research type", `This project's research type has no "${requiredStages}" stage, so this screen has no work for it.`));
  } else {
    try {
      await STEP_MODULES[stepId].render(body, buildCtx());
    } catch (error) {
      if (body.isConnected) body.replaceChildren(errorCard(error.message, refresh));
    }
    if (!body.isConnected) return; // the person has moved on; the view they are on now looks after itself
  }
  $("#memory-sidebar").hidden = false;
  renderMemory($("#memory-body"), buildCtx());
  updatePoll();
}

// Raised each time a project is opened or left. A response that belongs to an earlier visit is dropped, even when the
// person has come back to the same project since (X.297).
let projectVisit = 0;
let summariesRequested = 0;
let summaryShown = 0;

async function fetchSummary(projectId) {
  const endpoints = {
    stage: "/stage", gates: "/gates", context: "/context", criteria: "/criteria", seeds: "/seeds",
    searches: "/searches", sources: "/sources", runs: "/research-runs", members: "/members",
    knownItems: "/known-items", prisma: "/prisma", staleArtifacts: "/artifacts?status=stale", objectives: "/objectives",
  };
  const keys = Object.keys(endpoints);
  const settled = await Promise.allSettled(keys.map((key) => request(projectApi(projectId, endpoints[key]))));
  const summary = { errors: {} };
  keys.forEach((key, index) => {
    const result = settled[index];
    if (result.status === "fulfilled") summary[key] = result.value;
    else {
      summary[key] = key === "staleArtifacts" || key === "gates" || key === "context" || key === "objectives" || key === "seeds" || key === "sources" || key === "members" ? [] : null;
      summary.errors[key] = result.reason.message;
    }
  });
  return summary;
}

function showSummary(summary) {
  state.summary = summary;
  state.role = memberRole();
  if (summary.stage?.chain) setStageChain(summary.stage.chain);
}

// Reloads the open project's summary. False when the project was left meanwhile: the caller must then draw nothing.
// An answer overtaken by a newer one is not shown, but the caller still redraws, from the newer data.
async function reloadSummary() {
  if (!state.activeProject) return false;
  const visit = projectVisit;
  summariesRequested += 1;
  const request_ = summariesRequested;
  const summary = await fetchSummary(state.activeProject.id);
  if (visit !== projectVisit) return false;
  if (request_ > summaryShown) {
    summaryShown = request_;
    showSummary(summary);
  }
  return true;
}

async function refresh() {
  if (!(await reloadSummary())) return;
  renderShell();
  await renderStep(state.currentStep);
}

function shouldPoll() {
  const runs = state.summary.runs || [];
  const activeRun = runs.some((r) => r.status === "queued" || r.status === "running");
  const pending = state.summary.searches?.pending || [];
  const activeSearch = pending.some((p) => p.status === "queued" || p.status === "running");
  return activeRun || activeSearch;
}

function updatePoll() {
  window.clearTimeout(state.pollTimer);
  if (shouldPoll()) state.pollTimer = window.setTimeout(pollTick, 2500);
}

async function pollTick() {
  const wasActive = shouldPoll();
  // The project may have changed or been cleared (logout, switch) while this tick was in flight;
  // the new state already scheduled its own poll, so this stale tick must not touch the DOM.
  if (!(await reloadSummary())) return;
  renderShell();
  if (wasActive && !shouldPoll()) {
    // Something just finished (e.g. a search or a run that adds sources): a full re-render
    // picks up the new data everywhere, not just the polled list.
    await renderStep(state.currentStep);
    return;
  }
  const mod = STEP_MODULES[state.currentStep];
  if (mod.update) mod.update($("#step-body"), buildCtx());
  renderMemory($("#memory-body"), buildCtx());
  updatePoll();
}

async function setStep(stepId) {
  closeStep();
  state.currentStep = STEP_IDS.has(stepId) && stepOffered(stepId) ? stepId : "overview";
  renderShell();
  setDrawer(null);
  await renderStep(state.currentStep);
}

const MAIN_VIEWS = ["step-content", "inbox-view", "privacy-view", "empty-state"];
const PROJECT_CONTROLS = ["progress-block", "later-stages", "memory-sidebar", "role-chip", "ai-chip", "idea-button", "memory-toggle", "assistant-button"];

// Closes the open project and everything that acts on it, and shows `viewId` in its place.
function leaveProject(viewId, crumb) {
  projectVisit += 1;
  window.clearTimeout(state.pollTimer);
  closeStep();
  resetAssistant();
  $("#idea-popover").hidePopover();
  state.activeProject = null;
  state.role = null;
  state.summary = {};
  MAIN_VIEWS.forEach((id) => { $(`#${id}`).hidden = id !== viewId; });
  PROJECT_CONTROLS.forEach((id) => { $(`#${id}`).hidden = true; });
  $("#step-rail").replaceChildren();
  $("#crumb").textContent = crumb;
  renderProjectList();
}

// `#/inbox`, `#/inbox/{filed|archived|decisions}` and `#/inbox/decisions/{projectId}` (X.31.2.1, X.31.2.4).
// Not tied to a project, so the project rail is cleared.
function parseInboxHash() {
  return parseInboxRoute(window.location.hash);
}

async function showInbox(tab, projectId = null) {
  leaveProject("inbox-view", "Inbox");
  setDrawer(null);
  await renderInbox($("#inbox-view"), tab, state.user.id, projectId);
}

// `#/privacy`: the account privacy screen (X.85). Like the Inbox it is not tied to a project, so the project rail is cleared.
async function showPrivacy() {
  leaveProject("privacy-view", "Privacy");
  setDrawer(null);
  renderPrivacy($("#privacy-view"), { user: state.user, confirmNoPendingCaptures, onAccountEnded: endSession });
}

function showEmpty() {
  leaveProject("empty-state", "");
}

// The project opens only once everything it needs has arrived, and only if the person is still waiting for it.
async function selectProject(id, stepId = "overview") {
  leaveProject("step-content", state.projects.find((p) => p.id === id)?.title || "");
  const visit = projectVisit;
  $("#step-group").textContent = "Project";
  $("#step-title").textContent = "Opening project…";
  $("#step-purpose").textContent = "";
  let project;
  try {
    project = await request(`/api/projects/${id}`);
  } catch (error) {
    if (visit !== projectVisit) return;
    toast(error.message);
    if (state.projects.some((p) => p.id !== id) && state.projects.length) {
      await selectProject(state.projects.find((p) => p.id !== id).id, "overview");
    } else {
      showEmpty();
    }
    return;
  }
  if (visit !== projectVisit) return;
  const summary = await fetchSummary(id);
  if (visit !== projectVisit) return;
  state.activeProject = project;
  showSummary(summary);
  await setStep(stepId);
}

async function loadProjects() {
  state.projects = await request("/api/projects");
  renderProjectList();
  const inbox = parseInboxHash();
  if (inbox) {
    await showInbox(inbox.tab, inbox.projectId);
    return;
  }
  if (parsePrivacyRoute(window.location.hash)) {
    await showPrivacy();
    return;
  }
  const parsed = parseHash();
  if (parsed && state.projects.some((p) => p.id === parsed.projectId)) {
    await selectProject(parsed.projectId, parsed.stepId);
  } else if (state.projects.length) {
    await selectProject(state.projects[0].id, "overview");
  } else {
    showEmpty();
  }
}

window.addEventListener("hashchange", () => {
  if (parsePrivacyRoute(window.location.hash) && state.user) {
    showPrivacy();
    return;
  }
  const inbox = parseInboxHash();
  if (inbox && state.user) {
    showInbox(inbox.tab, inbox.projectId);
    return;
  }
  const parsed = parseHash();
  if (!parsed || !state.user) return;
  if (!state.activeProject || state.activeProject.id !== parsed.projectId) {
    if (state.projects.some((p) => p.id === parsed.projectId)) selectProject(parsed.projectId, parsed.stepId);
    return;
  }
  if (parsed.stepId !== state.currentStep) setStep(parsed.stepId);
});

if (readMemoryCollapsed()) document.body.classList.add("memory-collapsed");

$("#nav-toggle").addEventListener("click", () => setDrawer(document.body.classList.contains("nav-open") ? null : "nav"));
$("#memory-toggle").addEventListener("click", () => {
  if (window.matchMedia("(min-width: 1280px)").matches) {
    document.body.classList.toggle("memory-collapsed");
    writeMemoryCollapsed(document.body.classList.contains("memory-collapsed"));
  } else {
    setDrawer(document.body.classList.contains("memory-open") ? null : "memory");
  }
});
$("#nav-backdrop").addEventListener("click", () => setDrawer(null));
$("#memory-backdrop").addEventListener("click", () => setDrawer(null));
window.matchMedia("(max-width: 760px)").addEventListener("change", () => setDrawer(null));
window.matchMedia("(max-width: 1279px)").addEventListener("change", () => setDrawer(null));

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    if (document.body.classList.contains("nav-open") || document.body.classList.contains("memory-open")) setDrawer(null);
    return;
  }
  if (event.altKey && event.code === "KeyI" && state.activeProject && !document.querySelector("dialog[open]")) {
    event.preventDefault();
    $("#idea-popover").showPopover();
    $("#idea-form textarea").focus();
  }
});

$("#guide-popover").addEventListener("beforetoggle", (event) => {
  if (event.newState !== "open") return;
  const guide = GUIDES[state.currentStep] || {};
  $("#guide-what").textContent = guide.what || "";
  $("#guide-why").textContent = guide.why || "";
  $("#guide-approval").textContent = guide.approval || "";
});

function prepareDialogsForAssistiveTech() {
  document.querySelectorAll("dialog").forEach((dialog, index) => {
    if (!dialog.getAttribute("aria-labelledby")) {
      const heading = dialog.querySelector("h2, h3");
      if (heading) {
        if (!heading.id) heading.id = `dialog-title-${index}`;
        dialog.setAttribute("aria-labelledby", heading.id);
      }
    }
    dialog.querySelectorAll(".close").forEach((button) => {
      if (!button.getAttribute("aria-label")) {
        button.setAttribute("aria-label", "Close dialog");
      }
    });
  });
}

prepareDialogsForAssistiveTech();

$("#new-project").addEventListener("click", () => {
  setDrawer(null);
  $("#project-dialog").showModal();
});
$("#empty-new-project").addEventListener("click", () => $("#project-dialog").showModal());
document.querySelectorAll("[data-close]").forEach((button) => button.addEventListener("click", () => button.closest("dialog").close()));

$("#project-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  saveOnce(form, async () => {
    const data = Object.fromEntries(new FormData(form));
    try {
      const project = await request("/api/projects", { method: "POST", body: JSON.stringify(data) });
      form.reset();
      $("#project-dialog").close();
      state.projects = await request("/api/projects");
      toast("Project created.");
      window.location.hash = `#/p/${project.id}/overview`;
    } catch (error) {
      toast(error.message);
    }
  });
});

$("#context-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  saveOnce(form, async () => {
    const data = Object.fromEntries(new FormData(form));
    if (!data.rationale) delete data.rationale;
    try {
      await request(projectApi(state.activeProject.id, "/context"), { method: "POST", body: JSON.stringify(data) });
      form.reset();
      $("#context-dialog").close();
      toast("Research context saved.");
      await refresh();
    } catch (error) {
      toast(error.message);
    }
  });
});

$("#source-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const data = Object.fromEntries(new FormData(form));
  ["url", "year", "evidence_excerpt", "locator"].forEach((key) => {
    if (!data[key]) delete data[key];
  });
  if (data.year) data.year = Number(data.year);
  saveOnce(form, async () => {
    try {
      await request(projectApi(state.activeProject.id, "/sources"), { method: "POST", body: JSON.stringify(data) });
      form.reset();
      $("#source-dialog").close();
      toast("Evidence source saved.");
      await refresh();
    } catch (error) {
      toast(error.message);
    }
  });
});

$("#idea-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  saveOnce(form, async () => {
    const content = form.elements.content.value;
    try {
      await request(projectApi(state.activeProject.id, "/context"), { method: "POST", body: JSON.stringify({ kind: "idea", content }) });
      form.reset();
      $("#idea-popover").hidePopover();
      toast("Idea saved to research memory.");
      await refresh();
    } catch (error) {
      toast(error.message);
    }
  });
});

// Quick capture (X.31.1): always available once signed in, no project required. The capture
// dialog assigns one client-generated id per open, so retrying a failed Save after a network
// blip can't create a second note.
function closeCaptureDialog() {
  const form = $("#capture-form");
  $("#capture-dialog").close();
  form.reset();
  delete form.dataset.ownerId;
}

function openCaptureDialog() {
  const ownerId = state.user?.id;
  if (!ownerId) return;
  const form = $("#capture-form");
  form.reset();
  form.elements.kind.value = "typed";
  form.dataset.clientId = crypto.randomUUID();
  form.dataset.ownerId = ownerId;
  $$(".tab-button[data-capture-kind]", form).forEach((button) => button.classList.toggle("active", button.dataset.captureKind === "typed"));
  $("#capture-link-field").hidden = true;
  $("#capture-quote-field").hidden = true;
  $("#capture-dialog").showModal();
  form.elements.body.focus();
}

$("#capture-button").addEventListener("click", openCaptureDialog);

document.querySelectorAll("#capture-form .tab-button[data-capture-kind]").forEach((button) => {
  button.addEventListener("click", () => {
    const form = $("#capture-form");
    const kind = button.dataset.captureKind;
    form.elements.kind.value = kind;
    $$(".tab-button[data-capture-kind]", form).forEach((other) => {
      const active = other === button;
      other.classList.toggle("active", active);
      other.setAttribute("aria-pressed", String(active));
    });
    $("#capture-link-field").hidden = kind !== "clip";
    $("#capture-quote-field").hidden = kind !== "clip";
  });
});

$("#capture-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  saveOnce(form, async () => {
    const { ownerId, clientId } = form.dataset;
    if (!ownerId || ownerId !== state.user?.id) return;
    const data = Object.fromEntries(new FormData(form));
    data.ai_locked = form.elements.ai_locked.checked;
    data.client_id = clientId;
    data.captured_at = new Date().toISOString();
    // The link/quote inputs are only hidden on the Note tab, so drop anything left in them from the Web link tab.
    if (data.kind !== "clip") {
      delete data.source_url;
      delete data.quoted_text;
    }
    if (!data.body) delete data.body;
    if (!data.source_url) delete data.source_url;
    if (!data.quoted_text) delete data.quoted_text;
    const stillOpen = () => state.user?.id === ownerId && form.dataset.clientId === clientId;
    try {
      await sendCapture(ownerId, "/api/notes", data);
      if (!stillOpen()) return;
      closeCaptureDialog();
      toast("Saved to your Inbox.");
    } catch (error) {
      const queued = !error.status && await enqueueCapture(ownerId, data);
      if (!stillOpen()) return;
      if (queued) closeCaptureDialog();
      toast(queued ? "No connection. Capture queued on this device for this account." : error.message);
    }
  });
});

document.addEventListener("keydown", (event) => {
  if (event.altKey && event.shiftKey && event.code === "KeyN" && state.user && !document.querySelector("dialog[open]")) {
    event.preventDefault();
    openCaptureDialog();
  }
});

function noteRow(note) {
  const badge = el("span", { className: "note-kind-badge", text: note.kind === "clip" ? "Web link" : "Note" });
  const statusBadge = el("span", { className: "note-status-badge", text: note.status });
  const text = note.kind === "clip" ? note.quoted_text || note.source_url || "" : note.body;
  const archiveButton = el("button", { className: "quiet-button small", type: "button", text: "Archive" });
  archiveButton.hidden = note.status === "archived";
  archiveButton.addEventListener("click", async () => {
    try {
      await request(`/api/notes/${note.id}/archive`, { method: "POST" });
      await renderNotesList();
    } catch (error) {
      toast(error.message);
    }
  });
  const meta = el("p", { className: "muted small", text: `${note.kind === "clip" ? "clipped" : "typed"} · ${formatDate(note.captured_at)}` });
  const row = el("div", { className: "note-row" });
  row.append(
    el("div", { className: "note-row-head", children: [badge, statusBadge] }),
    el("p", { className: "note-row-body", text: text || "(no text)" }),
    note.source_url ? el("a", { href: note.source_url, target: "_blank", rel: "noopener", text: note.source_url }) : el("span"),
    meta,
    archiveButton
  );
  return row;
}

async function renderNotesList() {
  const list = $("#notes-list");
  list.replaceChildren();
  try {
    const notes = await request("/api/notes");
    if (notes.length === 0) {
      list.append(el("p", { className: "muted", text: "No notes yet. Press Capture (or Alt+Shift+N) to save one." }));
      return;
    }
    list.append(...notes.map(noteRow));
  } catch (error) {
    list.append(errorCard(error.message));
  }
}

$("#assistant-button").addEventListener("click", () => { void openAssistant(); });
$("#assistant-close").addEventListener("click", closeAssistant);
document.querySelectorAll("[data-assistant-tab]").forEach((button) => {
  button.addEventListener("click", () => selectAssistantTab(button.dataset.assistantTab));
});
$("#assistant-conversation").addEventListener("change", (event) => {
  if (assistantProjectId) void loadAssistantSession(assistantProjectId, event.currentTarget.value);
});
$("#assistant-new-conversation").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  const projectId = assistantProjectId;
  if (!projectId || button.disabled) return;
  button.disabled = true;
  try {
    const conversation = await assistantClient.createConversation(projectId);
    if (assistantProjectId === projectId && state.activeProject?.id === projectId) {
      await loadAssistantSession(projectId, conversation.id);
    }
  } catch (error) {
    if (assistantProjectId === projectId) $("#assistant-status").textContent = `Could not start a new conversation: ${error.message}`;
  } finally {
    button.disabled = false;
  }
});
$("#assistant-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  await saveOnce(form, async () => {
    const content = form.elements.content.value.trim();
    const projectId = assistantProjectId;
    const conversationId = assistantConversationId;
    if (!content || !projectId || !conversationId) return;
    const noteIds = $$("input[name=assistant-note-id]:checked", $("#assistant-note-choices")).map((input) => input.value);
    try {
      await assistantClient.send(projectId, conversationId, content, noteIds);
      if (sameAssistantSession(projectId, conversationId)) {
        if (form.elements.content.value.trim() === content) form.reset();
        await loadAssistantSession(projectId, conversationId);
      }
    } catch (error) {
      if (!sameAssistantSession(projectId, conversationId)) return;
      $("#assistant-status").textContent = `Message failed: ${error.message}`;
      toast(error.message);
      await loadAssistantSession(projectId, conversationId);
    }
  });
});
$("#assistant-idea-text").addEventListener("input", () => { assistantIdeaOrigin = "human"; });
$("#assistant-refine-idea").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  const content = $("#assistant-idea-text").value.trim();
  const projectId = assistantProjectId;
  const conversationId = assistantConversationId;
  const messageId = assistantIdeaMessageId;
  if (!projectId || !conversationId || !messageId || !content) {
    toast("Enter an idea and choose an assistant reply to refine it.");
    return;
  }
  button.disabled = true;
  try {
    const result = await assistantClient.refine(projectId, {
      content, conversation_id: conversationId, message_id: messageId, stage: assistantStage(),
    });
    if (!sameAssistantSession(projectId, conversationId) || assistantIdeaMessageId !== messageId ||
        $("#assistant-idea-text").value.trim() !== content) return;
    assistantIdeaMessageId = result.message_id;
    $("#assistant-idea-text").value = result.proposal;
    assistantIdeaOrigin = "ai";
    toast(`Idea refined with ${result.model_id}. Review it before saving.`);
    await loadAssistantSession(projectId, conversationId);
  } catch (error) {
    toast(error.message);
  } finally {
    button.disabled = false;
  }
});
$("#assistant-save-idea").addEventListener("click", async () => {
  const field = $("#assistant-idea-text");
  const saved = await saveAssistantIdea(field.value, assistantIdeaMessageId, assistantIdeaOrigin);
  if (saved) {
    field.value = "";
    assistantIdeaOrigin = "human";
  }
});
$("#assistant-note-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  await saveOnce(event.currentTarget, saveAssistantNote);
});


$("#notes-button").addEventListener("click", () => {
  $("#notes-dialog").showModal();
  renderNotesList();
});


$("#reject-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const dialog = $("#reject-dialog");
  const code = dialog.dataset.gateCode;
  saveOnce(form, async () => {
    const note = form.elements.note.value.trim();
    try {
      await request(projectApi(state.activeProject.id, `/gates/${code}/reject`), { method: "POST", body: JSON.stringify({ note }) });
      form.reset();
      dialog.close();
      toast(`${code} rejected.`);
      await refresh();
    } catch (error) {
      toast(error.message);
    }
  });
});

$("#reopen-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const dialog = $("#reopen-dialog");
  const code = dialog.dataset.gateCode;
  saveOnce(form, async () => {
    const reason = form.elements.reason.value.trim();
    try {
      await request(projectApi(state.activeProject.id, `/gates/${code}/reopen`), { method: "POST", body: JSON.stringify({ reason }) });
      form.reset();
      dialog.close();
      toast(`${code} reopened.`);
      await refresh();
    } catch (error) {
      toast(error.message);
    }
  });
});

// Invitations addressed to this account (X.339). Joining opens the project.
function showInvitations() {
  const userId = state.user.id;
  return renderInvitations($("#invitations"), {
    isCurrent: () => state.user?.id === userId,
    onJoined: async (projectId) => {
      state.projects = await request("/api/projects");
      window.location.hash = `#/p/${projectId}/overview`;
    },
  });
}

async function authenticate() {
  try {
    state.user = await request("/api/auth/me");
  } catch {
    state.user = null;
  }
  if (state.user) {
    $("#auth-screen").hidden = true;
    $("#workspace").hidden = false;
    $("#account").hidden = false;
    $("#nav-toggle").hidden = false;
    $("#account-name").textContent = state.user.display_name || state.user.email;
    $("#account-name").title = $("#account-name").textContent;
    void showInvitations();
    await loadProjects();
    await syncOfflineCaptures();
    return;
  }
  const methods = await request("/api/auth/methods");
  $("#auth-screen").hidden = false;
  $("#workspace").hidden = true;
  $("#google-login").hidden = !methods.google_configured;
  $("#development-login").hidden = !methods.development_login;
  $("#auth-note").textContent = methods.google_configured
    ? "Sign in securely to access your research."
    : "Google login can be enabled later. This local account is only available while developing the app.";
}

$("#development-login").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = new FormData(event.currentTarget);
  try {
    await request("/api/auth/development/login", { method: "POST", body: JSON.stringify(Object.fromEntries(form)) });
    toast("Development account ready.");
    await authenticate();
  } catch (error) {
    toast(error.message);
  }
});

$("#logout").addEventListener("click", async () => {
  if (!(await confirmNoPendingCaptures("Sign out"))) return;
  await request("/api/auth/logout", { method: "POST" });
  await endSession();
});

// Offline captures are synced first; if some remain on this device the user decides before the account changes (X.85 reuses this).
async function confirmNoPendingCaptures(action) {
  const ownerId = state.user?.id;
  if (!(await pendingCount(ownerId))) return state.user?.id === ownerId;
  if (state.user?.id !== ownerId) return false;
  await syncOfflineCaptures();
  const remaining = await pendingCount(ownerId);
  if (state.user?.id !== ownerId) return false;
  if (!remaining) return true;
  return window.confirm(`${remaining} offline capture${remaining === 1 ? "" : "s"} remain on this device for this account. ${action} anyway?`);
}

// Back to the sign-in screen. The message, if any, is shown after the account change (sign out, erasure) (X.85).
async function endSession(message) {
  state.user = null;
  $("#invitations").replaceChildren();
  $("#invitations").hidden = true;
  closeCaptureDialog();
  showEmpty();
  setDrawer(null);
  $("#account").hidden = true;
  $("#nav-toggle").hidden = true;
  if (message) toast(message);
  authenticate();
}

// Theme and light/dark choice (X.245). js/theme-init.js already applied the saved choice before first paint; these
// controls change it and keep it in this browser (js/theme-init.js owns the storage).
function setupThemeControls() {
  const html = document.documentElement;
  const select = $("#theme-select");
  const toggle = $("#mode-toggle");
  const theme = window.RaTheme.page;
  select.replaceChildren(...theme.available().map((name) => el("option", { text: name[0].toUpperCase() + name.slice(1), attrs: { value: name } })));
  const sync = () => {
    select.value = html.getAttribute("data-theme");
    const dark = html.getAttribute("data-mode") === "dark";
    toggle.setAttribute("aria-pressed", String(dark));
    toggle.textContent = dark ? "Light mode" : "Dark mode";
  };
  select.addEventListener("change", () => { theme.setTheme(select.value); sync(); });
  toggle.addEventListener("click", () => { theme.setMode(html.getAttribute("data-mode") === "dark" ? "light" : "dark"); sync(); });
  sync();
}
setupThemeControls();

authenticate().catch((error) => toast(error.message));
