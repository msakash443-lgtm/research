// Project invitations addressed to the signed-in account (X.339): shown above every view until the person answers.
import { confirmAction, el, label, toast } from "./dom.js";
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
    const decline = el("button", { type: "button", className: "quiet-button", text: "Decline", attrs: { "aria-label": `Decline invitation to ${invitation.project_title}` } });
    const answer = async (verb, done) => {
      join.disabled = true;
      decline.disabled = true;
      try {
        await request(projectApi(invitation.project_id, `/members/invitations/${invitation.id}/${verb}`), { method: "POST" });
        if (!isCurrent()) return;
        await done();
      } catch (error) {
        toast(error.message);
      }
      // Drawn again either way: a refused invitation may have been withdrawn or answered in another tab.
      if (isCurrent()) await renderInvitations(host, { isCurrent, onJoined });
    };
    join.addEventListener("click", () => answer("accept", async () => {
      toast(`You joined ${invitation.project_title}.`);
      await onJoined(invitation.project_id);
    }));
    decline.addEventListener("click", async () => {
      const ok = await confirmAction("Decline invitation?", `To join ${invitation.project_title} later, you will need a new invitation.`, "Decline");
      if (ok && isCurrent()) await answer("decline", () => toast("Invitation declined."));
    });
    const text = `${invitation.invited_by || "A project owner"} invited you to “${invitation.project_title}” as ${label(invitation.role)}.`;
    return el("div", { className: "invitation", children: [el("p", { text }), el("div", { className: "invitation-actions", children: [join, decline] })] });
  }));
  host.hidden = !invitations.length;
}
