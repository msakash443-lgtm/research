# Human acceptance checklist — 2026-12-08

**Status:** Awaiting owner/named-human verdicts. No item is accepted by this document.

## Instructions

The owner performs the owner-present actions. A named human who did not build the reviewed feature records the independent verdict. Record screenshot/API/audit identifiers and the exact verdict; do not approve from a description alone.

| Task | Action | Expected observable result | Evidence to record | Verdict |
| M2.11.8 | Run one authenticated extraction against the eligible stored PDF using the configured real model; retain model/task/schema/provenance. | Terminal successful extraction persisted as unverified; failure remains failed with no completed placeholder. | Owner verdict 2026-12-08: configured model failed to load with HTTP 500, exit `-1073740791`; no task/output/extraction record exists. | Blocked |
| M2.11 | Walk IDEA → G1/G2 → retrieval/screening; attempt forbidden gate actions as wrong role and worker; reopen a gate; inspect audit/citation/text protection. | Gates cannot be bypassed; audit identifies actor/model/prompt; later work becomes stale; researcher text is unchanged; fabricated citations are blocked. | Browser screenshots, API responses, audit IDs, owner decision. | Pending |
| M3.15 | Run the supplied Cohen ADHD extraction/evidence workflow through human verification. | Evidence table and ranked gaps are grounded in stored sources; human verification remains explicit. | Browser/API/audit IDs and owner verdict. | Pending |
| M8.9 / X.14 | Review figures and required wireframes with the named scholar; record approval or findings. | Wireframes are explicitly approved before dependent UI acceptance. | Dated signed verdict and wireframe identifiers. | Pending |
| X.160 | Walk the local workflow one stage at a time. | Each blocker is captured with a resolution plan; no stage/gate is silently advanced. | Screenshots, route/state, blocker IDs. | Pending |
| X.216 | Open Overview at retrieved-stage state. | Guidance prioritizes metadata verification and does not misdirect the current work. | Desktop screenshot and verdict. | Pending |
| X.220 | Open Sources in screening-needed and later-stage states. | “Ask” is optional/exploratory and does not conflict with the required current step. | Desktop screenshot and verdict. | Pending |
| X.221 | Open Sources at 390px width. | Research memory and controls remain visible without horizontal clipping. | Mobile screenshot and verdict. | Pending |
| X.227 | Use a project with a real disagreement; add discussion notes and submit an independent arbiter ruling with rationale. | Notes remain append-only; only an eligible independent arbiter can rule; rationale and audit row persist. | Browser screenshots, API/audit IDs, scholar verdict. | Pending |
| X.233.5 | Confirm runtime acceptance against the actual configured model endpoint. | Model loads and returns a terminal extraction result, or the failure is preserved and task stays blocked. | Runtime health, model response, task/extraction IDs. | Blocked: configured model returned HTTP 500 load failure. |

## Technical browser evidence already captured

- Playwright 1.65.2 and Chromium installed with owner approval.
- Route screenshots and console/network artifacts: `milestone-reports/browser-evidence-2026-12-08/`.
- Automated route coverage includes overview, scope, criteria, search, results, sources, screening, evidence, verification, gaps, ask, approvals and activity at desktop and selected mobile widths.
- Automated evidence does not replace human verdicts or a conflict-project walkthrough.
