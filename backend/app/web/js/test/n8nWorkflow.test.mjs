// The example n8n workflow (integrations/n8n), its Code steps run as n8n runs them: no web globals such as URL (X.298.1).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const workflow = JSON.parse(
  readFileSync(new URL("../../../../../integrations/n8n/task-completion-notifications.json", import.meta.url), "utf8"),
);
const node = (name) => workflow.nodes.find((item) => item.name === name);

function runCode(name, globals) {
  // The JSON round trip drops the other realm's prototypes, which deepEqual would refuse.
  return JSON.parse(JSON.stringify(vm.runInNewContext(`(() => {${node(name).parameters.jsCode}})()`, globals)));
}

test("the workflow polls from its saved cursor and saves the page's cursor only after the emails", () => {
  const state = {};
  const $getWorkflowStaticData = () => state;
  const pollUrl = () => runCode("Build poll URL", { $getWorkflowStaticData })[0].json.url;
  assert.match(pollUrl(), /\/n8n\/task-events\?limit=100$/);

  const page = { events: [{ task_id: "a" }, { task_id: "b" }], cursor: 7 };
  const items = runCode("Expand events", { $input: { first: () => ({ json: page }) } });
  assert.deepEqual(items.map((item) => item.json), [{ task_id: "a", cursor: 7 }, { task_id: "b", cursor: 7 }]);
  assert.match(pollUrl(), /\?limit=100$/);

  runCode("Advance cursor after email succeeds", { $getWorkflowStaticData, $items: () => items, $input: { all: () => [] } });
  assert.match(pollUrl(), /\?limit=100&after=7$/);
  assert.equal(workflow.connections["Send task email"].main[0][0].node, "Advance cursor after email succeeds");
});

test("n8n evaluates every template in the workflow: such a value must start with =", () => {
  const templates = workflow.nodes.flatMap((item) => Object.values(item.parameters)).filter((value) => typeof value === "string" && value.includes("{{"));
  assert.equal(templates.length, 3);
  for (const value of templates) assert.ok(value.startsWith("="), value);
});
