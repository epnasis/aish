// Unit test for Web UI version badge, /version slash command, and GitHub link sanitization.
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

check("applyVersionInfo renders rail pill, workspace card, and safe GitHub URLs", () => {
  const wsVersion = fakeElement("div");
  const wsMeta = fakeElement("div");
  const wsRel = fakeElement("a");
  const wsCommit = fakeElement("a");
  const railVer = fakeElement("button");
  const ids = {
    "ws-version": wsVersion,
    "ws-version-meta": wsMeta,
    "ws-release-link": wsRel,
    "ws-commit-link": wsCommit,
    "rail-version-btn": railVer,
  };
  const code = surface(
    extract(SRC, "// [MEMORY-VIEW-START]", "// [MEMORY-VIEW-END]") +
    extract(SRC, "// [VERSION-VIEW-START]", "// [VERSION-VIEW-END]")
  );
  const sandbox = {
    BASE: "/",
    token: "tok",
    $: (id) => ids[id] || null,
    openSheet: () => {},
    showToast: () => {},
    fetch: () => Promise.resolve({ ok: false }),
    URLSearchParams,
    setTimeout,
    clearTimeout,
  };
  vm.createContext(sandbox);
  vm.runInContext(code, sandbox);

  sandbox.applyVersionInfo({
    version: "0.2.0",
    tag: "v0.2.0",
    commit: "96b84f3e",
    commit_full: "96b84f3ed5be0d56efa2a36b86b5776bd4dc3b9c",
    dirty: false,
    built_at: "2026-12-15T21:10:00Z",
    source: "wheel",
    display: "v0.2.0 (96b84f3e)",
    release_url: "https://github.com/epnasis/aish/releases/tag/v0.2.0",
    commit_url: "https://github.com/epnasis/aish/commit/96b84f3ed5be0d56efa2a36b86b5776bd4dc3b9c",
  });

  assert.strictEqual(wsVersion.textContent, "v0.2.0 (96b84f3e)");
  assert.ok(wsMeta.textContent.includes("2026-12-15T21:10:00Z"));
  assert.strictEqual(wsRel.hidden, false);
  assert.strictEqual(wsRel.href, "https://github.com/epnasis/aish/releases/tag/v0.2.0");
  assert.strictEqual(wsCommit.hidden, false);
  assert.strictEqual(railVer.hidden, false);
  assert.strictEqual(railVer.textContent, "v0.2.0");

  // Non-GitHub or javascript: URLs are rejected before setting href.
  sandbox.applyVersionInfo({
    version: "0.2.0",
    tag: "v0.2.0",
    display: "v0.2.0",
    release_url: "javascript:alert(1)",
    commit_url: "https://evil.example/commit/123",
  });
  assert.strictEqual(wsRel.hidden, true);
  assert.strictEqual(wsCommit.hidden, true);
});

check("/version slash command is listed and opens workspace version view", () => {
  const calls = [];
  const wsSection = fakeElement("div");
  wsSection.scrollIntoView = (opts) => calls.push(["scrollIntoView", opts]);
  const ids = {
    "ws-version-section": wsSection,
    "ws-version": fakeElement("div"),
    "ws-version-meta": fakeElement("div"),
    "ws-release-link": fakeElement("a"),
    "ws-commit-link": fakeElement("a"),
    "rail-version-btn": fakeElement("button"),
  };
  const code = surface(
    extract(SRC, "const SLASH_COMMANDS = [", "];") + "];\n" +
    extract(SRC, "const SLASH_ALL", "function handleSlash") +
    extract(SRC, "function handleSlash", "// ---- attachments") +
    extract(SRC, "// [MEMORY-VIEW-START]", "// [MEMORY-VIEW-END]") +
    extract(SRC, "// [VERSION-VIEW-START]", "// [VERSION-VIEW-END]")
  );
  const sandbox = {
    BASE: "/",
    token: "tok",
    $: (id) => ids[id] || null,
    openSheet: (id) => calls.push(["openSheet", id]),
    showToast: (t) => calls.push(["toast", t]),
    send: () => true,
    act: () => true,
    fetch: (url) => {
      calls.push(["fetch", url]);
      return Promise.resolve({ ok: false });
    },
    URLSearchParams,
    setTimeout,
    clearTimeout,
  };
  vm.createContext(sandbox);
  vm.runInContext(code, sandbox);

  assert.ok(sandbox.SLASH_COMMANDS.some(([c]) => c === "/version"));
  assert.strictEqual(sandbox.handleSlash("/version"), true);
  assert.ok(calls.some((c) => c[0] === "openSheet" && c[1] === "workspace-sheet"));
  assert.ok(calls.some((c) => c[0] === "fetch" && c[1].includes("/version?")));
});
