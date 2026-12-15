// Unit test for the Phase 2 read-only Memory Viewer, /compact slash + compact_link
// renderer, and #469 third-party skill chip separation.
"use strict";

const assert = require("assert");
const vm = require("vm");
const { appSource, extract, fakeElement, surface } = require("./harness");
const SRC = appSource();

function check(name, fn) {
  try {
    fn();
    console.log(`ok - ${name}`);
  } catch (err) {
    console.error(`FAIL - ${name}\n    ${err.stack || err.message}`);
    process.exitCode = 1;
  }
}

check("SLASH_COMMANDS includes /memory and /compact and dispatches both", () => {
  const calls = [];
  const memSearch = fakeElement("input");
  const memFilters = fakeElement("div");
  const memDetail = fakeElement("div");
  const memList = fakeElement("div");
  const memSummary = fakeElement("div");
  const ids = {
    "memory-search": memSearch,
    "memory-filters": memFilters,
    "memory-detail": memDetail,
    "memory-list": memList,
    "memory-summary": memSummary,
  };
  const code = surface(
    extract(SRC, "const SLASH_COMMANDS = [", "];") + "];\n" +
    extract(SRC, "const SLASH_ALL", "function handleSlash") +
    extract(SRC, "function handleSlash", "// ---- attachments") +
    extract(SRC, "// [MEMORY-VIEW-START]", "// [MEMORY-VIEW-END]")
  );
  const sandbox = {
    BASE: "/",
    token: "tok",
    currentSession: "session-1.jsonl",
    document: { createElement: (tag) => fakeElement(tag) },
    $: (id) => ids[id] || null,
    openSheet: (id) => calls.push(["openSheet", id]),
    act: (msg, opts) => { calls.push(["act", msg, opts]); return true; },
    showToast: (t) => calls.push(["toast", t]),
    send: (m) => { calls.push(["send", m]); return true; },
    fetch: () => Promise.resolve({ ok: true, json: async () => ({ summary: {}, entries: [] }) }),
    URLSearchParams,
    setTimeout,
    clearTimeout,
  };
  vm.createContext(sandbox);
  vm.runInContext(code, sandbox);

  assert.ok(sandbox.SLASH_COMMANDS.some(([c]) => c === "/memory"));
  assert.ok(sandbox.SLASH_COMMANDS.some(([c]) => c === "/compact"));
  assert.strictEqual(sandbox.handleSlash("/compact"), true);
  assert.deepStrictEqual(
    JSON.parse(JSON.stringify(calls.find((c) => c[0] === "act")[1])),
    { type: "compact" },
  );

  assert.strictEqual(sandbox.handleSlash("/memory rent"), true);
  assert.strictEqual(memSearch.value, "rent");
  assert.ok(calls.some((c) => c[0] === "openSheet" && c[1] === "memory-sheet"));

  sandbox.renderMemorySheet({
    summary: { total_active: 2, pinned: 1, memory: 1, entities: 0, skills: 0, stale: 1 },
    entries: [
      {
        key: "pinned:r1", name: "r1", kind: "memory", slot: "pinned",
        description: "Always ask", pinned: true, active: true, stale: false,
        freshness: 0.95,
      },
      {
        key: "memory:old", name: "old", kind: "memory", slot: "memory",
        description: "Old item", pinned: false, active: true, stale: true,
        freshness: 0.25,
      },
    ],
  });
  assert.ok(memSummary.textContent.includes("2 active"));
  assert.ok(memList.children.length === 2);
});

check("#469 knowledge step separates third-party skills from owner skills", () => {
  const rows = [];
  const fnCode = extract(
    SRC,
    "  if (step.kind === \"knowledge\") {\n    t.started += 1;",
    "\n  if (step.kind === \"injected\") {",
  );
  // Wrap snippet in a helper function to test directly.
  const wrapped = "function runKnowledge(step, t) {\n" + fnCode + "\n}";
  const sandbox = {
    document: {
      createElement: (tag) => fakeElement(tag),
      createTextNode: (t) => ({ nodeType: 3, textContent: String(t), parentNode: null }),
    },
    traceSvg: () => fakeElement("svg"),
    traceRow: (_t, _ico, title, sub) => {
      const main = fakeElement("div");
      const row = fakeElement("div");
      rows.push({ title, sub, main, row });
      return { main, row };
    },
    updateTraceHead: () => {},
  };
  vm.createContext(sandbox);
  vm.runInContext(wrapped, sandbox);

  sandbox.runKnowledge({
    kind: "knowledge",
    items: [
      { label: "my-skill", kind: "skill", slot: "skill" },
      { label: "vendor-pdf", kind: "skill", slot: "third_party" },
      { label: "my-mem", kind: "memory", slot: "memory" },
    ],
  }, { started: 0 });
  assert.strictEqual(rows.length, 1);
  assert.strictEqual(rows[0].sub, "1 skill · 1 third-party · 1 memory from past work");
});
