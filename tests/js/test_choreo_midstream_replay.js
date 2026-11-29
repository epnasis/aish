// Choreography pin: a replay that lands MID-STREAM (issue #181 phase 3).
//
// A replay is the app's universal repair — rendering is a pure function of the
// event array — and it is reachable from three paths that never asked whether a
// turn was running: the socket's own `replay` (a reconnect, a resume), the
// offline mirror tap, and the speculative paint of a committed swipe. All three
// used to hand-roll the same zeroing of the answer accumulators, which left the
// half-streamed bubble behind while its TAIL kept arriving: the rest of the
// answer painted into a fresh bubble, and `done` — the only carrier of the
// complete text — then saw `sawAnswer` and rendered nothing. The turn ended up
// showing whatever happened to arrive after the replay.
//
// The count of bubbles was usually right; WHICH TEXT was in them was not. So the
// property pinned here is the strong one — after any interleaving, the turn owns
// exactly ONE answer bubble and it holds the COMPLETE answer — plus its
// counterweight: a "noop" landing (the reconnect re-replay on every phone
// unlock) must not disturb a stream at all.
//
// Everything under test is the real app.js code: onReplay, resetLiveTurn,
// onToken, closeAnswer, onDone and handle's turn boundary, driven over
// harness.js's hostile world. Only collaborators that need a real browser are
// stubbed — notably renderAnswerNow, the incremental markdown renderer (the
// streaming hot path is deliberately untouched by this phase); its stub writes
// the accumulated text into the bubble, which is what it does.
//
// Run manually: node tests/js/test_choreo_midstream_replay.js
"use strict";

const { sessionWorld, fakeElement, checks } = require("./harness");

const { ok, report } = checks();

const ANSWER = "Hello world, this is the whole answer.";
const CHUNKS = ["Hello ", "world, ", "this is ", "the whole ", "answer."];

// A world that can run one full turn: user → tokens → done, with a replay
// insertable at any point.
function turnWorld() {
  const w = sessionWorld({
    visible: true,
    globals: {
      FINE_POINTER: false,
      OFFLINE_SYNC_AFTER_DONE_MS: 2000,
      replaying: false,
      sessionTitled: false,
      turnStart: 0,
      answerTiming: 0,
      taskErrored: false,
      userCmdBlock: null,
      turnAnchorEl: null,
      lastUserPrompt: "",
      currentTrace: null,
      currentTurnId: "",
      // The `user` turn builds its card at once (#398) — the card's own
      // lifecycle is test_choreo_turn_card.js's subject; here it stays a stub
      // so the answer bubble's choreography is what this world exercises.
      ensureTrace() {},
      // A replay settles any send held for this chat ([PENDING-SEND]); which
      // ones is that block's subject, not this one's.
      adjudicateHeldSends() {},
      // collaborators that would need a real browser
      renderMarkdown: (text) => ({ md: text }),
      stripAttachmentNotes: (text) => text,
      highlightFences() {},
      attachAnswerTools() {},
      settleItemActions() {},
      anchorAnswer() {},
      renderAnswerFrame() {}, // replaced below, once renderAnswerNow's stub exists
      collapseTimelineForAnswering() {},
      stopSpeaking() {},
      maybeSpeakReply() {},
      addSources() {},
      notify() {},
      scrollToEnd() {},
      snapViewportSoon() {},
      reportViewport() {},
      updateScrollButton() {},
      removeCwdChip() {},
      clearQueueChips() {},
      removeQueueChip() {},
      retireQuickReplies() {},
      rememberPrompt() {},
      addQueueChip() {},
      offlineSyncSoon() {},
      traceSvg: () => "",
      updateTraceHead() {},
      syncPendingApproval() {},
      releasePinnedTrace() {}, // needs offsetHeight + ResizeObserver
      finalizeAnswerRow() {},
    },
  });

  // The real code, in dependency order. Anything loaded here shadows the
  // recorder sessionWorld installed under the same name (onReplay especially).
  w.load("// [VIEWCACHE-START]", "// [VIEWCACHE-END]");
  w.load("let answerEl = null;", "function handle(event) {");
  w.load("function handle(event) {", "function onSessionRenamed(event) {");
  // A replayed `user` turn reads its origin off the event (the live trace
  // clock's; see test_trace_clock.js) — real, so a replay here can't silently
  // stop exercising it.
  w.load("function replayedTurnStart(event) {", "function traceStep(step) {");
  w.load("// [REPLAY-LANDING-START]", "// [REPLAY-LANDING-END]");
  w.load("function onToken(text) {", "function renderAnswerFrame");
  w.load("// [ANSWER-CLOSE-START]", "// [ANSWER-CLOSE-END]");
  w.load("function onDone(event) {", "// The server had nothing running");
  w.load("// [TRACE-CLOSE-START]", "// [TRACE-CLOSE-END]");
  w.load("function addMsg(kind, text) {", "// The prompt that started");

  const s = w.sandbox;
  s.addUserMsg = (text) => s.addMsg("user", text);
  s.addSystemMsg = (kind, text) => s.addMsg("system", text);
  // What renderAnswerNow does, minus the incremental machinery: the bubble on
  // screen shows the text accumulated so far.
  s.renderAnswerNow = () => {
    if (s.answerEl) s.answerEl.children = [{ md: s.answerText }];
  };
  // The real frame callback, minus the scroll anchoring.
  s.renderAnswerFrame = () => { s.answerRenderQueued = false; s.renderAnswerNow(); };
  s.setBusy = (busy) => { s.clientBusy = Boolean(busy); };
  s.currentSession = "a.jsonl";

  w.answers = () => w.el.children.filter((c) => (c.className || "").includes("answer"));
  w.answerTexts = () =>
    w.answers().map((el) => (el.children || []).map((c) => c.md || "").join(""));
  w.deliver = (event) => { s.handle(event); return w; };
  w.startTurn = () => w.deliver({ type: "user", text: "the question" });
  w.stream = (chunks) => { for (const c of chunks) w.deliver({ type: "token", text: c }); return w; };
  w.finish = () => w.deliver({ type: "done", result: ANSWER });
  // What is actually ON SCREEN: streaming paints on the next frame, and the
  // hostile world runs none until asked.
  w.painted = () => { w.drainFrames(); return w.answerTexts(); };
  // The session's transcript as the SERVER holds it mid-stream. Bridge._put
  // records token events (merging consecutive ones), so a reconnect during a
  // streaming answer replays the partial answer — and the loop thread makes that
  // snapshot contiguous with the live tail that follows it.
  w.replayEvent = (streamedSoFar = "") => ({
    type: "replay",
    events: [
      { type: "user", text: "the question" },
      ...(streamedSoFar ? [{ type: "token", text: streamedSoFar }] : []),
    ],
  });
  return w;
}

// ---- 1. The reconnect: a replay lands mid-stream, same session ------------
// The phone-unlock case, and by far the most common one: the socket re-sends the
// transcript while tokens are still arriving. That transcript CONTAINS the
// partial answer, so the answer must be back on screen immediately — waiting for
// `done` would blank a long answer for minutes — and the live tail must continue
// into the same bubble rather than starting a second one.
{
  const w = turnWorld();
  const partial = CHUNKS.slice(0, 2).join("");
  w.startTurn();
  w.stream(CHUNKS.slice(0, 2));
  ok("a bubble is streaming before the replay", w.answers().length === 1);

  w.deliver(w.replayEvent(partial));
  ok("the partial answer is back on screen at once, not held until done",
    w.answers().length === 1 && w.painted()[0] === partial);

  w.stream(CHUNKS.slice(2)); // the tail is contiguous with the snapshot
  ok("the live tail continues into the SAME bubble",
    w.answers().length === 1 && w.painted()[0] === ANSWER);

  w.finish();
  ok("exactly one answer bubble for the turn", w.answers().length === 1);
  ok("…holding the complete answer, rendered once", w.answerTexts()[0] === ANSWER);
}

// ---- 1b. …and when the replay carries no token for this turn -------------
// The honest boundary of the guarantee. If the snapshot has nothing to rebuild
// the bubble from, the stale live tail stays dropped — painting it alone would
// show a truncated answer AND suppress the `done` render that carries the whole
// text. The cost is no live streaming until `done`; the content is never wrong.
{
  const w = turnWorld();
  w.startTurn();
  w.stream(CHUNKS.slice(0, 2));

  w.deliver(w.replayEvent()); // a transcript with the question only
  ok("nothing to rebuild from leaves no bubble", w.answers().length === 0);
  w.stream(CHUNKS.slice(2));
  ok("the stale tail alone paints no half-written bubble", w.answers().length === 0);

  w.finish();
  ok("done still lands exactly one bubble", w.answers().length === 1);
  ok("…with the COMPLETE answer, not the tail", w.answerTexts()[0] === ANSWER);
}

// ---- 2. …and at every position in the stream ------------------------------
// Where a reconnect falls among the tokens is the network's choice, and the
// server's transcript at that moment holds exactly the tokens sent so far. The
// property must hold for all of them, including "after the last token, before
// done", and the intermediate state must never be emptier than the transcript.
{
  for (let at = 0; at <= CHUNKS.length; at += 1) {
    const w = turnWorld();
    const sent = CHUNKS.slice(0, at).join("");
    w.startTurn();
    w.stream(CHUNKS.slice(0, at));
    w.deliver(w.replayEvent(sent));
    ok(`replay after ${at} token(s): what was streamed is on screen`,
      w.painted().join("") === sent);
    w.stream(CHUNKS.slice(at));
    w.finish();
    ok(`replay after ${at} token(s): one bubble, complete text`,
      w.answers().length === 1 && w.answerTexts()[0] === ANSWER);
  }
}

// ---- 3. A "noop" landing must not disturb a live stream -------------------
// The counterweight, and the reason resetLiveTurn takes the landing rather than
// firing on every replay: "noop" means the DOM already IS this transcript. That
// is the re-replay every phone unlock produces, and a turn may genuinely still
// be running under it. Tearing the answer down there would turn a fix into the
// same bug with a different trigger.
{
  const w = turnWorld();
  const s = w.sandbox;
  w.startTurn();
  w.stream(CHUNKS.slice(0, 2));
  const streaming = s.answerEl;

  // The reconnect re-replay: same fingerprint as the paint on screen, nothing
  // arrived since (the socket dispatch, not handle(), is what marks dirty).
  const event = w.replayEvent(CHUNKS.slice(0, 2).join(""));
  s.viewFp = s.replayFp(event);
  s.viewDirty = false;
  w.deliver(event);

  ok("the live bubble survives a noop landing", s.answerEl === streaming);
  ok("…with its text intact", s.answerText === CHUNKS.slice(0, 2).join(""));
  w.stream(CHUNKS.slice(2));
  ok("…and the rest of the stream keeps filling the SAME bubble",
    s.answerEl === streaming && s.answerText === ANSWER);
  w.finish();
  ok("one bubble, complete text, nothing re-rendered",
    w.answers().length === 1 && w.answerTexts()[0] === ANSWER);
}

// ---- 4. A session switch mid-stream ---------------------------------------
// enterSession moves identity (and resets the fingerprint), then the landing
// replay repaints. The incoming transcript holds none of the outgoing turn's
// tokens, so the flag stays armed and A's tail paints nothing into B.
//
// That is a guarantee about THIS turn's leftovers, not a session firewall: until
// the server processes the resume it may still be sending A's events, and most
// live events carry no session name for the client to filter on. Closing that
// window needs server-side session stamping (out of scope here).
{
  const w = turnWorld();
  const s = w.sandbox;
  w.startTurn();
  w.stream(CHUNKS.slice(0, 2));

  s.enterSession("b.jsonl", { source: "hello", title: "the other chat", stash: true });
  ok("the switch reset the fingerprint", s.viewFp === "");
  w.deliver({ type: "replay", events: [{ type: "user", text: "b's question" }] });

  ok("chat B paints without A's answer", w.answers().length === 0);
  w.stream(CHUNKS.slice(2)); // A's stream has not caught up with the switch yet
  ok("A's tail paints nothing into B", w.answers().length === 0);
}

// ---- 5. …including onto a REUSED (stashed) view ---------------------------
// The view-cache landing skips the rebuild loop entirely, so it is the landing
// most easily forgotten. A stashed transcript is swapped back in whole; the
// abandoned turn must not append to it.
{
  const w = turnWorld();
  const s = w.sandbox;
  w.startTurn();
  w.stream(CHUNKS.slice(0, 2));

  const event = { type: "replay", events: [{ type: "user", text: "b's question" }] };
  const stashed = fakeElement("div");
  stashed.className = "msg user";
  s.enterSession("b.jsonl", { source: "hello", stash: true });
  s.viewCache.set("b.jsonl", { nodes: [stashed], fp: s.replayFp(event), renderedAnswers: 0 });

  w.deliver(event);
  ok("the stashed nodes came back", w.el.children.length === 1 && w.el.children[0] === stashed);
  w.stream(CHUNKS.slice(2));
  ok("and A's tail added nothing to them", w.el.children.length === 1);
}

// ---- A paint from the offline mirror is never authoritative --------------
// The mirror's events come from IndexedDB: capped by `offline_events`, and only
// re-synced when a chat's ACTIVITY stamp moves — so a chat nobody has touched
// keeps whatever was stored, written by whatever app version stored it. A
// fingerprint is a claim that the DOM on screen equals a SERVER replay, and a
// mirror paint cannot make that claim.
//
// The bug this pins was invisible to `replayFp` by construction: #202 added a
// `turn` field to `user` events (what the delete chip names), which changes
// neither the event COUNT nor the LAST event — so the authoritative replay
// no-op'd, the chip-less mirror DOM stayed, and the delete control was simply
// missing from every chat that had not been used since the deploy.
{
  const w = turnWorld();
  const s = w.sandbox;
  // A finished turn, as both sources hold it. The only difference is the field
  // added to the `user` event — which is neither the count nor the last event,
  // so `replayFp` cannot see it. That is the point.
  const stale = {
    type: "replay",
    events: [{ type: "user", text: "the question" }, { type: "done", result: ANSWER }],
  };
  const fresh = {
    type: "replay",
    events: [
      { type: "user", text: "the question", turn: "abc123" },
      { type: "done", result: ANSWER },
    ],
  };

  s.offlineViewing = true;
  w.deliver(stale);
  ok("the mirror painted", w.el.children.length > 0);
  ok("…and claimed no fingerprint", s.viewFp === "");
  ok("the two replays are indistinguishable to the fingerprint",
    s.replayFp(stale) === s.replayFp(fresh));

  const painted = w.el.children[0];
  s.offlineViewing = false; // the socket's hello lands, then its replay
  w.deliver(fresh);
  ok("the authoritative replay repainted over it",
    !w.el.children.includes(painted) && w.el.children.length > 0);
  ok("…and it is the one that claims the fingerprint", s.viewFp === s.replayFp(fresh));
}

// ---- a busy landing with no card: the running turn's start fell outside the
// window (#398). The card is where Stop and the status channel live now, so
// the replay builds one — through the one creator, in the state a step would
// build it in (no turn id, no origin) — and only when nothing else did.
function landingWorld() {
  const w = turnWorld();
  const s = w.sandbox;
  w.built = [];
  s.ensureTrace = () => {
    w.built.push({ id: s.currentTurnId, start: s.turnStart });
    s.currentTrace = { stub: true };
  };
  s.finishTrace = () => { s.currentTrace = null; };
  s.addErrorMsg = (text) => s.addMsg("error", text);
  const earlier = [
    { type: "user", text: "an earlier question", turn: "prev" },
    { type: "done", result: "the earlier answer" },
  ];
  w.land = (events) => w.deliver({ type: "replay", events });
  w.earlier = earlier;
  return w;
}
{
  const w = landingWorld();
  const s = w.sandbox;
  s.setBusy(true); // the hello said busy
  w.land(w.earlier);
  ok("a busy landing whose window holds no running `user` builds the card",
    w.built.length === 2 && s.currentTrace !== null);
  ok("…with no turn id to name (the last replayed turn's is not this one's) and no origin",
    w.built[1].id === "" && w.built[1].start === 0);
}
{
  const w = landingWorld();
  const s = w.sandbox;
  s.setBusy(false);
  w.land(w.earlier);
  ok("an idle landing builds nothing beyond the replayed turns' own cards",
    w.built.length === 1 && s.currentTrace === null);
}
{
  // Busy is the server's word: a replayed transcript's own `user`/`done`/`error`
  // must not move it, or a window trimmed past the running turn's start reads
  // as idle — which is what used to hide the bottom line's Stop here.
  const w = landingWorld();
  const s = w.sandbox;
  s.setBusy(true);
  w.land([...w.earlier, { type: "user", text: "q2", turn: "t2" }, { type: "error", text: "cut off" }]);
  ok("a busy landing stays busy through replayed endings", s.clientBusy === true);
  s.setBusy(false);
  w.land([{ type: "user", text: "q3", turn: "t3" }]);
  ok("an idle landing stays idle through a replayed `user`", s.clientBusy === false);
}
{
  const w = landingWorld();
  const s = w.sandbox;
  s.setBusy(true);
  w.land([...w.earlier, { type: "user", text: "the running question", turn: "run", ts: 1 }]);
  ok("a busy landing whose window holds the running `user` leaves that card alone",
    w.built.length === 2 && w.built[1].id === "run" && s.currentTrace !== null);
}
{
  const w = landingWorld();
  const s = w.sandbox;
  s.setBusy(true);
  s.offlineViewing = true; // a mirror paint: no socket, so no Stop to wire
  w.land(w.earlier);
  ok("a mirror paint builds no card for a turn it cannot stop", w.built.length === 1);
}

report("test_choreo_midstream_replay.js");
