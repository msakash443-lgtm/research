// Project invitations addressed to the signed-in account (X.339): shown above every view until the person joins.
import { el, label, toast } from "./dom.js";
import { projectApi, request } from "./api.js";

// `isCurrent()` is false once the account that asked has signed out; `onJoined(projectId)` opens the joined project.
export async function renderInvitations(host, { isCurrent, onJoined }) {
  let invitations;
  try {
    invitations = await request("/api/invitations");
  } catch (error) {
    if (!isCurrent()) return;
    host.replaceChildren(el("p", { className: "muted small", text: `Your project invitations could not be loaded: ${error.message}` }));
    host.hidden = false;
    return;
  }
  if (!isCurrent()) return;
  host.replaceChildren(...invitations.map((invitation) => {
    const join = el("button", { type: "button", text: "Join project", attrs: { "aria-label": `Join project ${invitation.project_title}` } });
    join.addEventListener("click", async () => {
      join.disabled = true;
      try {
        await request(projectApi(invitation.project_id, `/members/invitations/${invitation.id}/accept`), { method: "POST" });
        if (!isCurrent()) return;
        toast(`You joined ${invitation.project_title}.`);
        await onJoined(invitation.project_id);
      } catch (error) {
        toast(error.message);
      }
      // Drawn again either way: a refused invitation may have been withdrawn or answered in another tab.
      if (isCurrent()) await renderInvitations(host, { isCurrent, onJoined });
    });
    const text = `${invitation.invited_by || "A project owner"} invited you to “${invitation.project_title}” as ${label(invitation.role)}.`;
    return el("div", { className: "invitation", children: [el("p", { text }), join] });
  }));
  host.hidden = !invitations.length;
}
