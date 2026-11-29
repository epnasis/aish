// Node-only, dependency-free check of message actions ([MESSAGE-ACTIONS]) —
// the brief's per-line `done` button, which replaced a quick reply that sent a
// message and then vanished with every other chip (the owner, 2026-11-29).
// Runs the REAL functions extracted from app.js against a minimal fake DOM.
//
// Pins: the link renders as inert text until an answer is armed; arming makes
// buttons and asks the server for their state; a press is sent as an action
// (never typed into the composer), shown at once, and survives — it becomes
// the record of the act with `undo` beside it; undo sends the inverse; a lost
// or refused press puts the line back; a caution asks first; the state drawn
// is the server's, on every button of that ref.
//
// Run manually: node tests/js/test_message_actions.js
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");
const assert = require("assert");

const src = fs.readFileSync(
  path.join(__dirname, "..", "..", "aish", "static", "app.js"), "utf8"
);
const start = src.indexOf("// [MESSAGE-ACTIONS-START]");
const end = src.indexOf("// [MESSAGE-ACTIONS-END]");
assert(start !== -1 && end !== -1, "message-actions markers not found");

// ---- a fake DOM: just what the block touches -----------------------------
function el(tag) {
  const node = {
    tagName: tag.toUpperCase(), className: "", textContent: "", title: "",
    dataset: {}, children: [], parent: null, disabled: false, onclick: null,
    classList: {
      toggle(name, on) {
        const set = new Set(node.className.split(/\s+/).filter(Boolean));
        if (on) set.add(name); else set.delete(name);
        node.className = [...set].join(" ");
      },
      contains(name) { return node.className.split(/\s+/).includes(name); },
    },
    appendChild(child) { child.parent = node; node.children.push(child); return child; },
    replaceWith(other) {
      const at = node.parent.children.indexOf(node);
      other.parent = node.parent;
      node.parent.children[at] = other;
      node.parent = null;
    },
    after(other) {
      const at = node.parent.children.indexOf(node);
      other.parent = node.parent;
      node.parent.children.splice(at + 1, 0, other);
    },
    remove() {
      node.parent.children.splice(node.parent.children.indexOf(node), 1);
      node.parent = null;
    },
    get nextElementSibling() {
      if (!node.parent) return null;
      return node.parent.children[node.parent.children.indexOf(node) + 1] || null;
    },
    closest(sel) {
      for (let at = node; at; at = at.parent) if (at.tagName === sel.toUpperCase()) return at;
      return null;
    },
    querySelectorAll(sel) {
      const [tag, cls] = sel.split(".");
      const out = [];
      const walk = (n) => {
        for (const child of n.children) {
          if (child.tagName === tag.toUpperCase() && child.classList.contains(cls)) out.push(child);
          walk(child);
        }
      };
      walk(node);
      return out;
    },
  };
  return node;
}

function sandbox() {
  const box = {
    document: { createElement: el },
    messagesEl: el("div"),
    sent: [], acts: [], toasts: [], confirms: [],
    composer: { value: "" },
    Map, Set, Object,
  };
  box.send = (message) => { box.sent.push(message); return true; };
  box.act = (message, opts) => { box.acts.push({ message, opts }); return true; };
  box.showToast = (text) => box.toasts.push(text);
  box.askConfirm = (ask) => box.confirms.push(ask);
  vm.createContext(box);
  vm.runInContext(src.slice(start, end), box);
  // `const`s do not land on the context object; hand the test what it reads.
  vm.runInContext("this.states = itemStates; this.pending = itemPending;", box);
  return box;
}

// An answer holding two brief lines, each with its own action mark.
function answer(box, refs) {
  const root = box.messagesEl.appendChild(el("div"));
  for (const ref of refs) {
    const li = root.appendChild(el("li"));
    li.appendChild(box.itemActionMark(" done ", "resolve", ref));
  }
  return root;
}

const buttons = (box) => box.messagesEl.querySelectorAll("button.item-action");
const undos = (box) => box.messagesEl.querySelectorAll("button.item-action-undo");
const A = "0123456789ab";
const B = "ba9876543210";

// 1. Unarmed, the link is inert text: a span with the label, no button. This
// is all a model-written `aish-action://` link ever becomes.
{
  const box = sandbox();
  answer(box, [A]);
  assert.strictEqual(buttons(box).length, 0);
  const marks = box.messagesEl.querySelectorAll("span.item-action-mark");
  assert.strictEqual(marks.length, 1);
  assert.strictEqual(marks[0].textContent, "done");
  assert.strictEqual(marks[0].onclick, null);
  assert.deepStrictEqual(box.sent, []);
}

// 2. Arming turns every mark of THAT answer into a button and asks the server
// what each should show; another answer's marks stay inert.
{
  const box = sandbox();
  const presented = answer(box, [A, B, A]);
  answer(box, [B]); // a model's answer in the same chat
  box.armItemActions(presented);
  assert.strictEqual(buttons(box).length, 3);
  assert.strictEqual(box.messagesEl.querySelectorAll("span.item-action-mark").length, 1);
  assert.deepStrictEqual(JSON.parse(JSON.stringify(box.sent)),
                         [{ type: "item_states", refs: [A, B] }]);
  assert(buttons(box).every((b) => !b.disabled && b.textContent === "done"));
}

// 3. A press is an ACTION, not a message: nothing is typed, and the line shows
// it at once. The other line's button is untouched and stays pressable.
{
  const box = sandbox();
  box.armItemActions(answer(box, [A, B]));
  const [first, second] = buttons(box);
  first.onclick();
  assert.deepStrictEqual(JSON.parse(JSON.stringify(box.acts.map((a) => a.message))),
                         [{ type: "item_action", verb: "resolve", ref: A }]);
  assert.strictEqual(box.composer.value, "");
  assert.strictEqual(first.textContent, "✓ done");
  assert(first.disabled && first.classList.contains("pending"));
  assert(first.closest("li").classList.contains("item-acted"));
  assert(!second.disabled && second.textContent === "done");

  // The server's state arrives: the press is settled, and undo is offered.
  box.onItemStates({ states: { [A]: "done" } });
  box.onItemActionResult({ verb: "resolve", ref: A, ok: true, text: "Marked done: …" });
  assert(!first.classList.contains("pending") && first.classList.contains("acted"));
  assert.strictEqual(undos(box).length, 1);
  assert.strictEqual(first.nextElementSibling, undos(box)[0]);
  assert(!undos(box)[0].disabled);
  assert.deepStrictEqual(box.toasts, []);

  // The second line still works after the first was pressed — the defect.
  second.onclick();
  box.onItemStates({ states: { [B]: "done" } });
  assert.strictEqual(undos(box).length, 2);
  assert.strictEqual(buttons(box).length, 2, "no button ever disappears");

  // Undo sends the inverse act and the line comes back as it was.
  undos(box)[0].onclick();
  assert.deepStrictEqual(JSON.parse(JSON.stringify(box.acts[2].message)),
                         { type: "item_action", verb: "restore", ref: A });
  box.onItemStates({ states: { [A]: "open" } });
  assert.strictEqual(first.textContent, "done");
  assert(!first.disabled && !first.closest("li").classList.contains("item-acted"));
  assert.strictEqual(undos(box).length, 1);
}

// 4. A press that never reached the server, or was refused, puts the line back.
{
  const box = sandbox();
  box.armItemActions(answer(box, [A]));
  const [btn] = buttons(box);
  btn.onclick();
  box.acts[0].opts.lost();
  assert.strictEqual(btn.textContent, "done");
  assert(!btn.disabled && !box.pending.has(A));

  btn.onclick();
  box.onItemActionResult({ verb: "resolve", ref: A, ok: false, text: "Not changed: x." });
  assert.strictEqual(btn.textContent, "done");
  assert(!btn.disabled);
  assert.deepStrictEqual(box.toasts, ["Not changed: x."]);
}

// 5. A double press sends one action.
{
  const box = sandbox();
  box.armItemActions(answer(box, [A]));
  const [btn] = buttons(box);
  btn.onclick();
  btn.onclick();
  assert.strictEqual(box.acts.length, 1);
}

// 6. A caution asks first, in the server's sentence; confirming presses again
// with `confirmed`, and dismissing leaves the line open.
{
  const box = sandbox();
  box.armItemActions(answer(box, [A]));
  const [btn] = buttons(box);
  btn.onclick();
  box.onItemActionResult({ verb: "resolve", ref: A, confirm: "Mark as done: PAY from x." });
  assert.strictEqual(btn.textContent, "done");
  assert(!btn.disabled);
  assert.strictEqual(box.confirms.length, 1);
  assert(box.confirms[0].body.includes("Mark as done: PAY from x."));
  assert(box.confirms[0].body.includes("caution"));
  box.confirms[0].action();
  assert.deepStrictEqual(JSON.parse(JSON.stringify(box.acts[1].message)),
                         { type: "item_action", verb: "resolve", ref: A, confirmed: true });
}

// 7. The state drawn is the server's: every button of a ref follows it, a ref
// the store no longer knows is disabled and says why, and a press made on
// another device shows here without one.
{
  const box = sandbox();
  box.armItemActions(answer(box, [A, A, B]));
  box.onItemStates({ states: { [A]: "done", [B]: "gone" } });
  const [a1, a2, b] = buttons(box);
  assert(a1.classList.contains("acted") && a2.classList.contains("acted"));
  assert.strictEqual(undos(box).length, 2);
  assert(b.disabled && b.title.includes("no longer"));
  assert.strictEqual(b.textContent, "done");
  assert.strictEqual(box.acts.length, 0);
  assert.deepStrictEqual([...box.armedItemRefs()], [A, B]);
}

// 8. The link grammar is closed in INLINE_RE: the two verbs, a 12-hex ref,
// nothing after it — and a quick reply is still read as a quick reply.
{
  const m = src.match(/const INLINE_RE = new RegExp\(([\s\S]*?)\n\);/);
  const re = vm.runInNewContext(`new RegExp(${m[1].replace(/^\s*\/\/.*$/gm, "")})`);
  const hit = `x [done](aish-action://resolve ref ${A}) y`.match(re);
  assert.deepStrictEqual([hit[14], hit[15], hit[16]], ["done", "resolve", A]);
  for (const bad of [
    `[x](aish-action://delete ref ${A})`,
    `[x](aish-action://resolve ref ${A} extra)`,
    "[x](aish-action://resolve ref 0123)",
    `[x](aish-action://resolve ${A})`,
  ]) assert.strictEqual(bad.match(re), null, bad);
  const chip = `[done](aish-reply://resolve ref ${A})`.match(re);
  assert.strictEqual(chip[7], "done");
  assert.strictEqual(chip[14], undefined);
}

console.log("message actions: ok");
