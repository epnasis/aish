// Node-only, dependency-free check for a subagent's trace row
// (docs/subagents.md): the row shows the prompt aish sent VERBATIM — the only
// thing of the chat the subagent saw — and aish's own envelope, as text and
// never as markup.
//
// Runs the REAL subagentDetail extracted from app.js by marker.
//
// Run manually: node tests/js/test_subagent_step.js
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");
const assert = require("assert");

const src = fs.readFileSync(
  path.join(__dirname, "..", "..", "aish", "static", "app.js"), "utf8"
);
const start = src.indexOf("// [SUBAGENT-STEP-START]");
const end = src.indexOf("// [SUBAGENT-STEP-END]");
assert(start !== -1 && end !== -1, "subagent step markers not found");

function makeElement(tag) {
  let own = "";
  const el = {
    tagName: tag, className: "", children: [],
    set innerHTML(_v) { throw new Error("subagentDetail must never write markup"); },
    get textContent() { return own + el.children.map((c) => c.textContent).join(""); },
    set textContent(v) { own = String(v); el.children.length = 0; },
    append(...nodes) { el.children.push(...nodes); },
    appendChild(node) { el.children.push(node); return node; },
  };
  return el;
}

const sandbox = { document: { createElement: makeElement } };
vm.createContext(sandbox);
vm.runInContext(src.slice(start, end) + "\nthis.subagentDetail = subagentDetail;", sandbox);

const prompt = "Review <b>parser.py</b>\n  keep   spacing\n" + "M".repeat(5000);
const out = sandbox.subagentDetail({
  type: "reviewer", description: "Review parser", prompt,
  envelope: "[aish: agent result…]\n- Ended: x",
});
const labels = out.children.filter((c) => c.tagName === "span").map((c) => c.textContent);
assert.deepStrictEqual(labels, ["Prompt it was given", "What aish observed"]);
const bodies = out.children.filter((c) => c.tagName === "pre").map((c) => c.textContent);
assert.strictEqual(bodies[0], prompt, "the prompt is shown verbatim and whole");
assert.ok(bodies[1].startsWith("[aish: agent result"), "the envelope is shown");

const bare = sandbox.subagentDetail({ prompt: "p" });
assert.strictEqual(bare.children.length, 2, "only the parts the step carries");

// toolFinish draws it for a step that carries one, whatever its status.
const finish = src.slice(src.indexOf("function toolFinish("), start);
assert.ok(/if \(step\.subagent\) ref\.main\.appendChild\(subagentDetail\(step\.subagent\)\);/
  .test(finish));

console.log("ok - subagent step row");
