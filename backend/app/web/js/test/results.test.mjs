import test from "node:test";
import assert from "node:assert/strict";

class Node {
  constructor(tag) {
    this.tagName = tag;
    this.children = [];
    this.dataset = {};
  }

  append(...children) {
    this.children.push(...children);
  }

  replaceChildren(...children) {
    this.children = children;
  }

  querySelector() {
    return null;
  }

  addEventListener() {}

  setAttribute(name, value) {
    this[name] = value;
  }

  get childElementCount() {
    return this.children.length;
  }
}

function descendants(node) {
  return [node, ...node.children.filter((child) => child instanceof Node).flatMap(descendants)];
}

globalThis.document = {
  createElement(tag) {
    return new Node(tag);
  },
};

function fakeResponse(body) {
  return { ok: true, status: 200, text: async () => JSON.stringify(body) };
}

const resultsStep = (await import("../steps/results.js")).default;

const NO_DECISIONS = { decided: 0, included: 0, excluded: 0, conflicts: 0, excluded_by_reason: {} };
const NOT_SCREENED = { unscreened: 1, title_abstract: NO_DECISIONS, full_text: NO_DECISIONS, exclusion_reasons_missing: 0, exclusion_reasons_complete: true };

test("Results with search results renders a link to Sources", async () => {
  globalThis.fetch = async () => {
    throw new Error("network unavailable in this test");
  };
  const root = new Node("main");
  await resultsStep.render(root, {
    project: { id: "project-1" },
    cache: {},
    summary: {
      seeds: [],
      prisma: { screening: NOT_SCREENED, identification: { identified: 1, duplicates_removed: 0, after_duplicates_removed: 1, searches: [{ database: "openalex", version: 1, identified: 1, truncated: false, exact: true }] }, warnings: [] },
      knownItems: null,
      staleArtifacts: [],
      stage: { next: [{ stage: "retrieved", ready: true, conditions: [] }] },
    },
    canWrite: true,
  });

  const sources = descendants(root).find((node) => node.tagName === "a" && node.textContent === "Go to Sources");
  assert.ok(sources);
  assert.equal(sources.href, "#/p/project-1/sources");
});

test("the search-results box lists records ranked/filtered by citation count (M2.13.2)", async () => {
  globalThis.fetch = async () =>
    fakeResponse({
      search_id: "s1",
      version: 1,
      results: [
        { title: "A", year: 2020, cited_by_count: 5, citation_count_unknown: false },
        { title: "B", year: 2019, cited_by_count: null, citation_count_unknown: true },
        { title: "C", year: 2022, cited_by_count: 20, citation_count_unknown: false },
      ],
    });
  const root = new Node("main");
  await resultsStep.render(root, {
    project: { id: "project-2" },
    cache: {},
    summary: {
      seeds: [],
      prisma: {
        screening: NOT_SCREENED,
        identification: {
          identified: 3, duplicates_removed: 0, after_duplicates_removed: 3,
          searches: [{ search_id: "s1", database: "openalex", version: 1, identified: 3, truncated: false, exact: true }],
        },
        warnings: [],
      },
      knownItems: null,
      staleArtifacts: [],
      stage: { next: [] },
    },
    canWrite: true,
  });

  const all = descendants(root);
  const stats = all.find((n) => n.tagName === "p" && String(n.textContent).includes("unknown citation count"));
  assert.ok(stats, "expected a hidden/unknown citation stats line");
  assert.equal(stats.textContent, "0 hidden below the citation threshold · 1 unknown citation count · 3 of 3 shown");

  const resultsTable = all.filter((n) => n.tagName === "table")[1]; // [0] is the PRISMA counts table
  const dataRows = resultsTable.children.slice(1); // first row is the table header
  const citationCells = dataRows.map((row) => row.children[3].textContent);
  assert.deepEqual(citationCells, ["5", "Unknown", "20"]);
  const titleCells = dataRows.map((row) => row.children[0].textContent);
  assert.deepEqual(titleCells, ["A", "B", "C"]);
});

const RESULTS_SUMMARY = {
  seeds: [],
  prisma: {
    screening: NOT_SCREENED,
    identification: {
      identified: 1, duplicates_removed: 0, after_duplicates_removed: 1,
      searches: [{ search_id: "s9", database: "openalex", version: 1, identified: 1, truncated: false, exact: true }],
    },
    warnings: [],
  },
  knownItems: null,
  staleArtifacts: [],
  stage: { next: [] },
};

test("the PRISMA box shows the screening counts, and says so when nothing is screened", async () => {
  globalThis.fetch = async () => fakeResponse({ results: [] });
  const texts = async (screening) => {
    const root = new Node("main");
    const summary = { ...RESULTS_SUMMARY, prisma: { ...RESULTS_SUMMARY.prisma, screening } };
    await resultsStep.render(root, { project: { id: "project-screening" }, cache: {}, summary, canWrite: true });
    return descendants(root).map((node) => node.textContent);
  };
  assert.ok((await texts(NOT_SCREENED)).includes("No records have been screened yet."));

  const shown = await texts({
    ...NOT_SCREENED, unscreened: 4, exclusion_reasons_missing: 2,
    title_abstract: { ...NO_DECISIONS, decided: 10, included: 3, excluded: 6, conflicts: 1 },
  });
  assert.ok(shown.includes("Title and abstract: 3 included · 6 excluded · 1 maybe · 1 in conflict"), shown.join(" | "));
  assert.ok(shown.includes("Not screened yet: 4"));
  assert.ok(shown.includes("Exclusions without a valid reason: 2"));
  assert.ok(!shown.some((text) => String(text).startsWith("Full text:")));
});

test("a failed results request is reported as an error, not as an empty result list (M2.13.2)", async () => {
  globalThis.fetch = async () => {
    throw new Error("connection reset");
  };
  const root = new Node("main");
  await resultsStep.render(root, { project: { id: "project-3" }, cache: {}, summary: RESULTS_SUMMARY, canWrite: true });

  const texts = descendants(root).map((n) => String(n.textContent ?? ""));
  assert.ok(texts.some((t) => t.includes("Could not load the search results (Can't reach the server")), texts.join(" | "));
  assert.ok(!texts.some((t) => t.includes("No stored result records")));
});

test("a failed results request is retried on the next render, not stuck as empty (M2.13.2)", async () => {
  const ctx = { project: { id: "project-4" }, cache: {}, summary: RESULTS_SUMMARY, canWrite: true };
  globalThis.fetch = async () => {
    throw new Error("connection reset");
  };
  await resultsStep.render(new Node("main"), ctx);

  globalThis.fetch = async () =>
    fakeResponse({ search_id: "s9", version: 1, results: [{ title: "Recovered", year: 2021, cited_by_count: 3, citation_count_unknown: false }] });
  const root = new Node("main");
  await resultsStep.render(root, ctx);

  const titles = descendants(root).filter((n) => n.tagName === "td").map((n) => n.textContent);
  assert.ok(titles.includes("Recovered"), titles.join(" | "));
});
