// Unit test for Web UI /mail (/mail, /mail actions, /mail search) and
// /browser take|handoff slash dispatch + DOM rendering.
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

check("SLASH_COMMANDS includes /mail and /browser take and dispatches all /mail modes", () => {
  const calls = [];
  const mailSearch = fakeElement("input");
  const mailFilters = fakeElement("div");
  const mailList = fakeElement("div");
  const mailSummary = fakeElement("div");
  const wsMail = fakeElement("button");
  const wsMailActions = fakeElement("button");
  const ids = {
    "mail-search": mailSearch,
    "mail-filters": mailFilters,
    "mail-list": mailList,
    "mail-summary": mailSummary,
    "ws-mail": wsMail,
    "ws-mail-actions": wsMailActions,
  };
  const fetches = [];
  const code = surface(
    extract(SRC, "const SLASH_COMMANDS = [", "];") + "];\n" +
    extract(SRC, "const SLASH_ALL", "function handleSlash") +
    extract(SRC, "function handleSlash", "// ---- attachments") +
    extract(SRC, "// [MEMORY-VIEW-START]", "// [MEMORY-VIEW-END]") +
    extract(SRC, "// [MAIL-VIEW-START]", "// [MAIL-VIEW-END]")
  );
  const sandbox = {
    BASE: "/",
    token: "tok",
    currentSession: "session-1.jsonl",
    document: { createElement: (tag) => fakeElement(tag) },
    $: (id) => ids[id] || null,
    openSheet: (id) => calls.push(["openSheet", id]),
    openBrowserView: (url, profile, useChatTab) => {
      calls.push(["openBrowserView", url, profile || "", Boolean(useChatTab)]);
    },
    act: (msg, opts) => { calls.push(["act", msg, opts]); return true; },
    showToast: (t) => calls.push(["toast", t]),
    send: (m) => { calls.push(["send", m]); return true; },
    fetch: (url) => {
      fetches.push(url);
      return Promise.resolve({
        ok: true,
        json: async () => ({ mode: "inbox", actuation_enabled: false, stale_autoclose: false, lines: [] }),
      });
    },
    URLSearchParams,
    setTimeout,
    clearTimeout,
  };
  vm.createContext(sandbox);
  vm.runInContext(code, sandbox);

  assert.ok(sandbox.SLASH_COMMANDS.some(([c]) => c === "/mail"));
  assert.ok(sandbox.SLASH_COMMANDS.some(([c]) => c === "/browser take"));

  assert.strictEqual(sandbox.handleSlash("/mail"), true);
  assert.strictEqual(sandbox.mailMode, "inbox");
  assert.ok(fetches.some((u) => u.includes("/mail?") && u.includes("mode=inbox")));

  assert.strictEqual(sandbox.handleSlash("/mail actions"), true);
  assert.strictEqual(sandbox.mailMode, "actions");
  assert.ok(fetches.some((u) => u.includes("/mail?") && u.includes("mode=actions")));

  assert.strictEqual(sandbox.handleSlash("/mail search faktura"), true);
  assert.strictEqual(sandbox.mailMode, "search");
  assert.strictEqual(mailSearch.value, "faktura");
  assert.ok(fetches.some((u) => u.includes("mode=search") && u.includes("q=faktura")));

  assert.strictEqual(sandbox.handleSlash("/browser take"), true);
  assert.deepStrictEqual(
    JSON.parse(JSON.stringify(calls.find((c) => c[0] === "openBrowserView"))),
    ["openBrowserView", "", "", true],
  );

  // Never emits terminal-only toast for /mail.
  assert.ok(!calls.some((c) => c[0] === "toast" && /terminal-only/.test(c[1])));
});

check("renderMailSheet groups rows safely using textContent and status chips", () => {
  const mailList = fakeElement("div");
  const mailSummary = fakeElement("div");
  const railMailBtn = fakeElement("button");
  const ids = {
    "mail-search": fakeElement("input"),
    "mail-filters": fakeElement("div"),
    "mail-list": mailList,
    "mail-summary": mailSummary,
    "rail-mail-btn": railMailBtn,
  };
  const code = surface(
    extract(SRC, "// [MEMORY-VIEW-START]", "// [MEMORY-VIEW-END]") +
    extract(SRC, "// [MAIL-VIEW-START]", "// [MAIL-VIEW-END]")
  );
  const sandbox = {
    BASE: "/",
    token: "tok",
    currentSession: "s.jsonl",
    document: { createElement: (tag) => fakeElement(tag) },
    $: (id) => ids[id] || null,
    openSheet: () => {},
    fetch: () => Promise.resolve({ ok: true, json: async () => ({}) }),
    URLSearchParams,
    setTimeout,
    clearTimeout,
  };
  vm.createContext(sandbox);
  vm.runInContext(code, sandbox);

  assert.strictEqual(typeof railMailBtn.onclick, "function");
  sandbox.renderMailSheet({
    mode: "actions",
    actuation_enabled: true,
    stale_autoclose: false,
    lines: [
      { style: "body", text: "inbox actuation: LIVE ACTUATION ENABLED" },
      { style: "head", text: "Today 12:00  sender@example.com — <img src=x>" },
      { style: "body", text: "  [shadow] label aish/bill — classified as aish/bill" },
      { style: "warn", text: "  gate: blocked" },
    ],
  });
  const summaryText = mailSummary.children.map((c) => c.textContent).join(" ");
  assert.ok(/LIVE actuation enabled/.test(summaryText));
  assert.strictEqual(mailList.children.length, 1);
  const headRow = mailList.children[0].children[0];
  assert.strictEqual(headRow.children[0].textContent, "Today 12:00  sender@example.com — <img src=x>");
  assert.ok(headRow.children[1].children.some((b) => b.textContent === "SHADOW"));
  assert.ok(/Dry-run: would label "aish\/bill"/.test(mailList.children[0].children[1].textContent));
  assert.ok(mailList.children[0].children[2].className.includes("warn"));
  assert.ok(/Checks: blocked/.test(mailList.children[0].children[2].textContent));
});
