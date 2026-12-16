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

async function runAsyncChecks() {
  const mailList = fakeElement("div");
  const mailSummary = fakeElement("div");
  const mailFilters = fakeElement("div");
  const ids = {
    "mail-search": Object.assign(fakeElement("input"), { value: "" }),
    "mail-filters": mailFilters,
    "mail-list": mailList,
    "mail-summary": mailSummary,
  };
  const posts = [];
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
    fetch: (url, opts) => {
      if (opts && opts.method === "POST") {
        posts.push({ url, body: JSON.parse(opts.body) });
        if (url.includes("mail/prefs/act") && opts.body.includes('"confirm":false')) {
          return Promise.resolve({
            ok: true,
            json: async () => ({ ok: true, confirm_required: true, preview: "Matches 2 mails in 90d." }),
          });
        }
        return Promise.resolve({ ok: true, json: async () => ({ ok: true, summary: "Done!" }) });
      }
      return Promise.resolve({ ok: true, json: async () => ({ mode: "actions", lines: [], items: { pending: [], recent: [] } }) });
    },
    URLSearchParams,
    setTimeout,
    clearTimeout,
  };
  vm.createContext(sandbox);
  vm.runInContext(code, sandbox);

  sandbox.renderMailSheet({
    mode: "actions",
    actuation_enabled: false,
    stale_autoclose: false,
    lines: [],
    items: {
      total_pending: 1,
      pending: [{
        digest: "a".repeat(64),
        sender: "promo@shop.example",
        subject: "Sale <b>now</b>",
        action: "trash",
        action_label: "Move to 30-day Trash",
        reason: "expired past 7d grace window",
      }],
      recent: [],
    },
  });
  const pendingHead = mailList.children[0].children[0];
  assert.strictEqual(pendingHead.children[0].textContent, "Pending Gmail cleanups (1)");
  const batchBtn = pendingHead.children[1].children[0];
  assert.strictEqual(batchBtn.textContent, "Run Pending Gmail Cleanups");
  await batchBtn.onclick();
  assert.strictEqual(posts[0].url, "/mail/actions/apply?token=tok");

  sandbox.renderMailSheet({
    mode: "inbox",
    actuation_enabled: false,
    stale_autoclose: false,
    lines: [],
    items: [{
      digest: "b".repeat(64),
      when: "2026-12-16 07:00",
      sender: "billing@power.example",
      raw_sender: "billing@power.example",
      subject: "Bill <script>alert(1)</script>",
      mailbox: "gmail",
      kind: "bill",
      meaning: "Invoice due",
      wanted: "pay",
      disposition: "surface",
      disposition_label: "Keep visible",
      cautioned: false,
      checks: ["authenticated"],
      open_item: true,
      item_ref: "b".repeat(12),
      can_done: true,
      can_mark_needed: true,
      can_mark_junk: true,
      can_hide_sender: true,
    }],
  });
  assert.strictEqual(mailList.children[0].textContent, "Done!");
  const card = mailList.children[1];
  assert.ok(card.children[0].children[0].textContent.includes("<script>alert(1)</script>"));
  const btns = card.children[4].children.map((b) => b.textContent);
  assert.deepStrictEqual(btns, ["Mark Done", "Not Junk", "Junk", "Hide Sender"]);
  console.log("ok - renderMailSheet renders interactive inbox and actions buttons safely");
}

runAsyncChecks().catch((err) => {
  console.error(`FAIL - renderMailSheet renders interactive inbox and actions buttons safely\n    ${err.stack || err.message}`);
  process.exitCode = 1;
});
