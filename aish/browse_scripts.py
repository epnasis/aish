"""Embedded browser-page DOM evaluation scripts for `aish.browse`.

Extracted from `browse.py` so Playwright page-inspection JavaScript stays
separate from snapshot models and Python control planning.
"""

from __future__ import annotations

# Could the OWNER put this on screen and press it right now, using nothing but
# scrolling? That is the whole question, and getting it wrong is what made the
# feature fail on three unrelated sites in its first week (#244).
#
# The old test was "has a box, is not display:none, is not opacity:0" — which is
# also true of a mobile drawer parked at translateX(-100%), a closed menu, an
# aria-hidden subtree, and everything below the fold of a page whose body a modal
# has pinned. Playwright calls all of those visible, scrolls, finds them still
# outside the viewport, and retries for the full timeout. Six of sixteen actions
# in two real sessions died that way, at 45 seconds each.
#
# Below the fold is REACHABLE — you scroll to it. `left: -9999px` is not. Inside
# a scrollable dropdown currently scrolled past it is reachable; inside an
# `overflow:hidden` drawer is not. The distinction is scrollability, not
# position, and it is why this cannot be `elementFromPoint` or an
# IntersectionObserver: both answer "on screen NOW", which is the wrong question.
#
# Shared verbatim by the enumeration and by the act-time preflight, so the two
# can never disagree about what is pressable — the tag outlives the reachability
# (a menu closes while the model thinks) and the preflight is what catches that.
# Look through shadow roots, not just past them. ONE definition, for every
# snippet in aish that reads a page.
#
# `document.querySelector`, `getElementById`, `activeElement`, `closest` and
# `contains` all stop at a shadow boundary, and a growing share of the web puts
# its whole application inside one — qatarairways.com's booking widget is an
# Angular app under `<app-nbx-explore>`. Enumeration walked shadow roots and
# the calendar reader, the label lookup and the focus test did not (#273),
# which is the worst way for a boundary to be handled: consistently blind would
# have been noticed years ago, whereas visible-then-invisible reads as "this
# page has no date cells" on a page whose cells aish had itself just tagged.
#
# It is a shared constant rather than a local of `REACH_JS` because the
# snippets that needed it most were the ones that did NOT include `REACH_JS` —
# the sign-in form reader, the 2FA probe, the option-flood stripper. A helper
# only the already-correct code can reach fixes nothing.
#
# `descend`, not `walk`: CONTROLS_JS has its own walk, and
# TestHidingAControlNeverRoutesAroundItsCard proves that walk tags nothing by
# slicing its source between two literals naming it. Any earlier occurrence of
# those literals — a second helper, or even a comment quoting them — silently
# moves the slice, and the proof then reads the wrong code.
DEEP_JS = """
  const deepAll = (selector, root) => {
    const out = [];
    const descend = (where) => {
      for (const el of where.querySelectorAll(selector)) out.push(el);
      for (const el of where.querySelectorAll('*')) {
        if (el.shadowRoot) descend(el.shadowRoot);
      }
    };
    descend(root || document);
    return out;
  };
  const deepOne = (selector, root) => deepAll(selector, root)[0] || null;
  const deepById = (id) => {
    try { return deepOne('[id="' + CSS.escape(id) + '"]'); } catch (e) { return null; }
  };
"""

REACH_JS = DEEP_JS + """
  const styleCache = new Map();
  const styleOf = (el) => {
    let s = styleCache.get(el);
    if (!s) { s = getComputedStyle(el); styleCache.set(el, s); }
    return s;
  };

  // The page's own statement that this is not interactive content right now.
  const semanticallyHidden = (el) => {
    if (el.closest('[inert]')) return 'inert';
    if (el.closest('[aria-hidden="true"]')) return 'aria-hidden';
    if (el.closest('[hidden]')) return 'hidden';
    const closed = el.closest('details:not([open])');
    // A closed <details>'s own <summary> is exactly the thing you press to open
    // it, and `closest` matches through self — so exempt it by hand.
    if (closed && !(el.tagName === 'SUMMARY' && el.parentElement === closed)) {
      return 'closed-details';
    }
    return '';
  };

  // One native call that walks the ancestor chain in C++: display, visibility,
  // opacity and content-visibility at once.
  const cssVisible = (el) => (
    el.checkVisibility
      ? el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})
      : el.getClientRects().length > 0
  );

  // A REAL overlap, not a shared edge. A collapsed accordion is `height: 0;
  // overflow: hidden`, so its content's box starts exactly where the container
  // ends — a touching test calls that visible, and the button inside a folded
  // panel came back as a control the model could press.
  const MEET = 2;
  const meets = (a, b) => (
    Math.min(a.right, b.right) - Math.max(a.left, b.left) >= MEET &&
    Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) >= MEET
  );

  const clipsOn = (s, axis) => (axis === 'x' ? s.overflowX : s.overflowY) !== 'visible';

  const userScrollable = (el, s, axis) => {
    const o = axis === 'x' ? s.overflowX : s.overflowY;
    if (o !== 'auto' && o !== 'scroll') return false;
    return axis === 'x' ? el.scrollWidth > el.clientWidth + 1
                        : el.scrollHeight > el.clientHeight + 1;
  };

  // The modal trick: body{position:fixed} or html+body{overflow:hidden} while a
  // dialog is up. Nothing below the fold can be reached until it closes.
  const rootLocked = (axis) => {
    const h = styleOf(document.documentElement);
    const b = document.body ? styleOf(document.body) : h;
    if (b.position === 'fixed') return true;
    const ho = axis === 'x' ? h.overflowX : h.overflowY;
    const bo = axis === 'x' ? b.overflowX : b.overflowY;
    return (ho === 'hidden' || ho === 'clip') && (bo === 'hidden' || bo === 'clip');
  };

  // '' when the owner could press it; otherwise why not.
  const unreachable = (el) => {
    const sem = semanticallyHidden(el);
    if (sem) return sem;
    if (!cssVisible(el)) return 'invisible';
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return 'zero-size';
    let box = {left: r.left, top: r.top, right: r.right, bottom: r.bottom};
    const view = {left: 0, top: 0, right: innerWidth, bottom: innerHeight};
    for (let node = el; node; node = node.parentElement) {
      const s = styleOf(node);
      if (s.position === 'fixed') {
        // A fixed element does not move when anything scrolls, so it is
        // reachable only if it is on screen already. This is the one test that
        // kills an off-canvas drawer: getBoundingClientRect is
        // transform-inclusive, so translateX(-100%) reports where it really is.
        return meets(box, view) ? '' : 'off-canvas';
      }
      const parent = node.parentElement;
      if (!parent || parent === document.body
          || parent === document.documentElement) break;
      const ps = styleOf(parent);
      if (!clipsOn(ps, 'x') && !clipsOn(ps, 'y')) continue;
      const pr = parent.getBoundingClientRect();
      let scrollable = false;
      for (const axis of ['x', 'y']) {
        if (!clipsOn(ps, axis) || !userScrollable(parent, ps, axis)) continue;
        scrollable = true;
        const near = axis === 'x' ? box.left - pr.left + parent.scrollLeft
                                  : box.top - pr.top + parent.scrollTop;
        const span = axis === 'x' ? box.right - box.left : box.bottom - box.top;
        const range = axis === 'x' ? parent.scrollWidth : parent.scrollHeight;
        if (near + span < -1 || near > range + 1) return 'outside-scroll-range';
      }
      if (!scrollable) {
        // overflow:hidden with nothing to scroll — the closed-drawer and folded
        // -accordion idiom. The element must ALREADY be inside the clip box.
        if (!meets(box, pr)) return 'clipped';
      }
      // From here up, the question is about the CONTAINER, not about where the
      // element currently sits inside it: once scrolled to, it appears within
      // this box. Intersecting the two instead was wrong in exactly the case
      // that matters — an entry below a dropdown's scroll fold has NO overlap
      // with the visible container, so the intersection came out inverted and
      // every ancestor test after it failed. On the real portal that hid the
      // fifth of five properties in the account switcher, and the model went
      // back to guessing a URL for it (#251).
      box = {left: pr.left, top: pr.top, right: pr.right, bottom: pr.bottom};
    }
    const doc = document.scrollingElement || document.documentElement;
    const absL = box.left + scrollX;
    const absT = box.top + scrollY;
    if (rootLocked('y')) {
      if (box.bottom < 0 || box.top > innerHeight) return 'behind-a-dialog';
    } else if (absT + (box.bottom - box.top) < -1 || absT > doc.scrollHeight + 1) {
      return 'off-document';
    }
    if (rootLocked('x')) {
      if (box.right < 0 || box.left > innerWidth) return 'behind-a-dialog';
    } else if (absL + (box.right - box.left) < -1 || absL > doc.scrollWidth + 1) {
      return 'off-document';
    }
    return '';
  };
"""

# #372: the CHECKED signals for a control that is invisible NOW but that the
# page ITSELF says is revealable. Two signals, both validated on real pages
# (the probes are recorded on #372); anything neither proves stays a plain
# unreachable, reported and never guessed around — LinkedIn's row-action
# buttons are exactly such a miss (React delegates events to the document
# root, so the page is structurally silent about its hover reveal), and they
# stay unlisted on purpose.
#
# Shared by enumeration AND the press-time reveal for the same reason
# `REACH_JS` is: two scripts that answer "what reveals this" differently
# disagree about what is there. Requires `REACH_JS` before it (styleOf,
# unreachable).
#
# Signal 1 — the stylesheet says hovering an ancestor shows it: a ':hover'
# rule that sets display/visibility/opacity and whose de-hovered selector
# matches the element OR AN ANCESTOR (`closest`, not `matches` — the
# revealing rule usually addresses a container; the first probe draft used
# `matches` and missed). The compound before ':hover' names the REVEALER —
# the element aish must hover — and it must itself be reachable now.
#
# Signal 2 — the element is focusable while hidden: every hiding ancestor
# hides by OPACITY alone. display:none and visibility:hidden make an element
# unfocusable, so opacity-only is exactly "still in the keyboard order" —
# the shape LinkedIn's thread-action buttons were measured to have
# (opacity:0 container, explicit tabindex). Focus is then the reveal, and
# the press-time re-measure is the door.
REVEAL_JS = """
  let hoverRules = null;
  const hoverRulesOf = () => {
    if (hoverRules) return hoverRules;
    hoverRules = [];
    for (const sheet of document.styleSheets) {
      let rules; try { rules = sheet.cssRules; } catch (e) { continue; }
      // A rule's own selector AND its children, both: since CSS nesting,
      // EVERY style rule carries a `cssRules` list (empty but truthy), so
      // the once-idiomatic "if (rule.cssRules) recurse-and-continue" skips
      // every plain rule on a modern Chrome. That exact bug shipped in the
      // first census probe and read LinkedIn's stylesheets as having no
      // hover rules at all — a broken instrument, not a fact about the page.
      const scan = (list) => {
        for (const rule of list) {
          const sel = rule.selectorText;
          if (sel && sel.indexOf(':hover') >= 0) {
            const s = rule.style;
            if (s && (s.display || s.visibility || s.opacity)) {
              for (const one of sel.split(',')) {
                if (one.indexOf(':hover') >= 0) hoverRules.push(one.trim());
              }
            }
          }
          if (rule.cssRules && rule.cssRules.length) scan(rule.cssRules);
        }
      };
      scan(rules);
    }
    return hoverRules;
  };
  const hoverRevealer = (el) => {
    for (const one of hoverRulesOf()) {
      let subject;
      try { subject = el.closest(one.replace(/:hover/g, '')); }
      catch (e) { continue; }
      if (!subject) continue;
      const before = one.slice(0, one.indexOf(':hover')).trim();
      let revealer;
      try { revealer = before ? el.closest(before) : null; }
      catch (e) { continue; }
      if (revealer && !unreachable(revealer)) return revealer;
    }
    return null;
  };
  const focusRevealable = (el) => {
    for (let n = el; n && n.tagName !== 'BODY'; n = n.parentElement) {
      const s = styleOf(n);
      if (s.display === 'none' || s.visibility === 'hidden') return false;
    }
    return true;
  };
  // How the revealer is DESCRIBED to the owner and the model — never acted
  // on by this string: the press path re-derives the element live.
  const revealerSaid = (el) => (
    (el.id || String(el.className).split(' ')[0] || el.tagName || '')
      .slice(0, 60)
  );
"""

# The words for a control that has none of its own, shared VERBATIM by the page
# enumeration and by the picker reader — the same reason `REACH_JS` is shared:
# two scripts that name the same element differently disagree about what is
# there. Measured on wizzair.com, where the picker's own scan had a naive name
# extraction of its own: the ‹ › month arrows are neither buttons nor links and
# carry no text, so they were named "" and DROPPED, and a date three months out
# failed with "aish cannot find its next-month arrow" while the arrows sat
# plainly on screen.
NAME_JS = r"""
  const NAME_MAX = (opts && opts.nameMax) || 120;
  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim().slice(0, NAME_MAX);

  const labelElement = (el) => {
    if (el.id) {
      try {
        // The control's OWN root, not the document: a label for a control
        // inside a shadow root lives in that shadow root, and looking in the
        // document finds nothing — which is how a labelled passenger picker
        // came back named 'mat-input-6' (#273).
        const lab = el.getRootNode()
          .querySelector('label[for="' + CSS.escape(el.id) + '"]');
        if (lab) return lab;
      } catch (e) { /* an id CSS cannot escape simply has no label */ }
    }
    return (el.closest && el.closest('label')) || null;
  };

  const labelFor = (el) => {
    const by = el.getAttribute && el.getAttribute('aria-labelledby');
    if (by) {
      const root = el.getRootNode();
      const byId = (id) => {
        try { return root.querySelector('[id="' + CSS.escape(id) + '"]'); }
        catch (e) { return null; }
      };
      const parts = by.split(/\s+/)
        .map(byId)
        .filter(Boolean)
        .map((n) => n.innerText || n.textContent || '');
      if (parts.length) return parts.join(' ');
    }
    const lab = labelElement(el);
    if (lab) return lab.innerText || lab.textContent || '';
    return '';
  };

  // Only for things that are unmistakably controls. A nameless <div onclick>
  // described by its neighbour would fill the list with furniture.
  const NEAR = 'a[href], button, input, [role=button], [role=link], summary';
  const nearbyWords = (el) => {
    if (!el.matches || !el.matches(NEAR)) return '';
    let at = el;
    for (let up = 0; up < 3 && at; up += 1) {
      at = at.parentElement;
      if (!at) break;
      const text = clean(at.innerText || at.textContent || '');
      if (text) return 'near ' + JSON.stringify(text.slice(0, 40));
    }
    return '';
  };

  const nameOf = (el) => {
    const aria = clean(el.getAttribute && el.getAttribute('aria-label'));
    if (aria) return aria;
    const tag = el.tagName;
    if (tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA') {
      // A field's own text is its VALUE, which is the user's data and not its
      // name — so the label comes first and the value is reported separately.
      const lab = clean(labelFor(el));
      if (lab) return lab;
      // `id` last, and it is not decoration: an unlabelled dropdown would
      // otherwise be dropped as nameless, and a dropdown the model cannot ask
      // for is a form it cannot fill.
      return clean(el.getAttribute('placeholder') || el.getAttribute('name')
                   || el.getAttribute('title') || el.id || '');
    }
    const text = clean(el.innerText || el.textContent || '');
    if (text && /[\p{L}\p{N}]/u.test(text)) return text;
    // What is left is a picture drawn with a character. KEEP IT — it renders in
    // a terminal, it stores in the log, and it is what the owner would point at
    // — and say what it does beside it, because '×' names the button only to
    // someone looking at it. Neither half alone is the control's name.
    const said = clean(el.getAttribute('title') || el.value || '');
    const meaning = GLYPHS[text] || said || iconWords(el) || nearbyWords(el);
    if (text && meaning) return text + ' (' + meaning + ')';
    if (text) return text;
    return meaning;
  };

// An icon-only button is not a nameless button — it is a button whose name is
// a picture, and a person reads it fine. Dropping it (the old rule: no words
// and nowhere to go, so skip) took the swap-airports arrow, the hamburger and
// every dialog's X off the list entirely, which on a booking form is half the
// controls that matter. So: ask the page what it calls its own picture,
// several ways, and describe it in words the model can ask for it by.
  const GLYPHS = {
    '×': 'close', '✕': 'close', '✖': 'close', '╳': 'close',
    '☰': 'menu', '⋮': 'more', '⋯': 'more',
    '⇄': 'swap', '⇆': 'swap', '↔': 'swap', '⟷': 'swap',
    '←': 'back', '→': 'forward', '↑': 'up', '↓': 'down',
    '▾': 'expand', '⌄': 'expand', '▴': 'collapse', '⌃': 'collapse',
    '⚙': 'settings', '🔍': 'search', '＋': 'add', '+': 'add',
    '−': 'remove', '–': 'remove', '☆': 'favourite', '★': 'favourite',
  };
// 'icon-swap-airports' and 'swap_horiz' are both the page telling you what the
// picture is; they are just written for a stylesheet rather than for a person.
  const words = (s) => clean((s || '')
    .split(/[#\/]/).pop()
    .replace(/([a-z0-9])([A-Z])/g, '$1 $2')
    .replace(/[_\-.]+/g, ' ')
    .replace(/\b(icon|ico|fa|fas|far|glyph|svg|symbol|btn|button)\b/gi, ' ')
    .toLowerCase());

  const iconWords = (el) => {
    const svg = el.querySelector && el.querySelector('svg');
    if (svg) {
      const t = svg.querySelector('title');
      const said = clean((t && (t.textContent || '')) || svg.getAttribute('aria-label') || '');
      if (said) return said;
      const use = svg.querySelector('use');
      const ref = use && (use.getAttribute('href') || use.getAttribute('xlink:href') || '');
      if (ref) { const w = words(ref); if (w) return w; }
    }
    const img = el.querySelector && el.querySelector('img[alt]');
    if (img) { const alt = clean(img.getAttribute('alt')); if (alt) return alt; }
    for (const attr of ['data-icon', 'data-testid', 'data-test', 'name']) {
      const w = words(el.getAttribute && el.getAttribute(attr));
      if (w) return w;
    }
    const marked = (el.matches && el.matches('[class*=icon], [class*=ico-]')) ? el
      : (el.querySelector && el.querySelector('[class*=icon], [class*=ico-]'));
    if (marked) {
      for (const token of (marked.getAttribute('class') || '').split(/\s+/)) {
        if (!/icon|ico-/i.test(token)) continue;
        const w = words(token);
        if (w && w.length > 2) return w;
      }
    }
    return '';
  };
"""

# Enumerate, tag, and describe. Runs in the page, walks open shadow roots the
# same way `_LINKS_JS` does, and reports both what the cap left out and what the
# page is currently hiding rather than quietly stopping.
CONTROLS_JS = "(opts) => {" + REACH_JS + REVEAL_JS + NAME_JS + r"""
  const SEL = [
    'a[href]', 'button', 'input', 'select', 'textarea', 'summary',
    '[role=button]', '[role=link]', '[role=menuitem]', '[role=tab]',
    '[role=checkbox]', '[role=switch]', '[role=combobox]', '[onclick]',
    '[contenteditable]', '[contenteditable=true]',
    // The suggestion a search box drops down. Without this the list a site
    // opens under "Paris" is TEXT and nothing pressable, so the field can be
    // typed into and never committed — which is the lot.pl destination box in
    // the session that filed #251, unfinishable by any sequence of calls. A
    // CLOSED list is `unreachable` and drops out on its own, so this adds the
    // open one only.
    '[role=option]', '[role=treeitem]',
  ].join(', ');
  const out = [];
  // Hidden-but-revealable controls (#372), apart from `out` in every way that
  // matters: their own candidate list, their own cap, their own output — so a
  // hidden twin can never rename a visible control's address or win a
  // resolution tie, which is what listing them naively regresses (#347).
  const outReveal = [];
  const revealFound = [];
  // Every control that could be listed, in document order, BEFORE the budget
  // is spent. Collected first so `opts.match` can decide which ones the budget
  // buys: the cap used to run inside the walk, so a control past it was never
  // tagged and could never be acted on afterwards — and on a 250-row list that
  // put every row after the ninth permanently out of reach (#270).
  const found = [];
  let matched = 0;
  let unreached = 0;
  const seen = new Set();

  // Does this anchor actually GO anywhere? `el.href` resolves `href="#"` to the
  // page's own absolute URL, so a plain "starts with http" test calls every
  // JavaScript control a navigation — and real Chrome duly reported
  // `<a href="#">Zapłać</a>` as a link to the current page, which would have
  // walked it straight past the gate. Same document, fragment aside, is not
  // going anywhere.
  const goesElsewhere = (el) => {
    const raw = el.getAttribute('href') || '';
    if (!raw || raw.startsWith('#')) return false;
    try {
      const to = new URL(el.href, location.href);
      const here = new URL(location.href);
      to.hash = ''; here.hash = '';
      return /^https?:$/i.test(to.protocol) && to.href !== here.href;
    } catch (e) { return false; }
  };

  const kindOf = (el, type) => {
    const tag = el.tagName;
    const role = (el.getAttribute('role') || '').toLowerCase();
    if (tag === 'SELECT') return 'choice';
    // A `role=combobox` on an INPUT is a search box wearing a dropdown's
    // clothes: you type into it, and calling it a choice hid the one thing a
    // form-fill has to report — `detailOf` gives a choice its option list, so
    // the field's own VALUE was never read back and a destination that had
    // been committed still read "type to search".
    if (role === 'combobox') {
      return (tag === 'INPUT' || tag === 'TEXTAREA' || el.isContentEditable)
        ? 'field' : 'choice';
    }
    if (tag === 'TEXTAREA') return 'field';
    if (tag === 'INPUT') {
      if (type === 'password') return 'password';
      if (type === 'checkbox' || type === 'radio') return 'check';
      if (type === 'submit' || type === 'button' || type === 'reset') return 'button';
      return 'field';
    }
    if (role === 'option' || role === 'treeitem') return 'button';
    if (role === 'checkbox' || role === 'switch') return 'check';
    if (el.isContentEditable) return 'field';
    if (tag === 'A' || role === 'link') return 'link';
    return 'button';
  };

  const detailOf = (el, kind) => {
    if (kind === 'choice') {
      const list = Array.from(el.options || []);
      if (!list.length) return 'type to search';
      if (list.length <= opts.inlineChoices) {
        return list.map((o) => clean(o.text)).filter(Boolean).join(' | ');
      }
      const picked = el.selectedIndex >= 0 ? clean(list[el.selectedIndex].text) : '';
      return list.length + ' options'
             + (picked ? "; selected: '" + picked + "'" : '');
    }
    if (kind === 'field') {
      const value = el.isContentEditable ? clean(el.innerText || '') : clean(el.value || '');
      return value ? 'currently: ' + value : '';
    }
    if (kind === 'check') return el.checked ? 'checked' : 'unchecked';
    return '';
  };

  const declaresOf = (el) => {
    const said = {};
    const attr = (name) => ((el.getAttribute && el.getAttribute(name)) || '')
      .trim().toLowerCase();
    const expanded = attr('aria-expanded');
    if (expanded) said.expanded = expanded === 'true' ? 'true'
      : expanded === 'false' ? 'false' : 'other';
    const popup = attr('aria-haspopup');
    if (popup) said.haspopup = ['true', 'menu', 'listbox', 'tree', 'grid',
      'dialog'].indexOf(popup) >= 0 ? popup : 'other';
    if (attr('aria-controls')) said.controls = true;
    const pressed = attr('aria-pressed');
    if (pressed) said.pressed = pressed === 'true' ? 'true'
      : pressed === 'false' ? 'false' : 'other';
    const tag = (el.tagName || '').toLowerCase();
    if (tag === 'summary') said.summary = true;
    if (tag === 'a') {
      const raw = attr('href');
      said.href = !el.hasAttribute('href') ? 'absent'
        : raw === '' ? 'empty'
        : raw.charAt(0) === '#' ? 'fragment'
        : raw.indexOf('javascript:') === 0 ? 'javascript'
        : 'address';
    }
    return said;
  };

  const emit = (el, tagOn, kind, name, href, row, focusRow, reveal, revealer) => {
    // Offset by what earlier FRAMES already numbered, so one page has one
    // numbering however many documents it is made of — revealable included,
    // because the tag is what acting resolves and two elements must never
    // share a number.
    const n = opts.offset + out.length + outReveal.length;
    tagOn.setAttribute('data-aish-n', String(n));
    (reveal ? outReveal : out).push({
      reveal: reveal || '',
      revealer: revealer || '',
      n: n,
      kind: kind,
      name: name,
      detail: href || detailOf(el, kind),
      // Reported apart from `detail` because it decides the GATE, not just the
      // description: a real http href means this control navigates.
      href: href,
      disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
      // Is this an entry in a list the page opened, rather than furniture that
      // happened to appear at the same moment? A batch's `fill` may press only
      // these — a cookie banner rendering mid-step is also "new".
      // What tells this control's row apart from its neighbours. See digestRows.
      row: row || [],
      // WHICH form this control belongs to, so a card about to submit one can
      // say what that form currently HOLDS. Prefixed by the frame's offset,
      // because `document.forms` is per-document and two frames would
      // otherwise both call their first form "0".
      form: el.form ? (opts.offset + ':' + formIndex(el.form)) : '',
      // Is it inside something the page OPENED — a dialog, a listbox, a
      // calendar — rather than on the page proper? Only chrome words are
      // demoted by this, and never on something that submits.
      in_widget: !!(el.closest && el.closest(WIDGET)),
      // The submit is the WIDGET'S OWN state form (#349): its form sits inside
      // the widget AND holds a field the owner can set — a passenger picker's
      // number spinners, a date range's inputs. Pressing it confirms the
      // popup, not the page. False when the form reaches outside the widget
      // (the page's form) or holds nothing but the button (an "are you sure"
      // partial), so the demotion cannot reach a real submit dressed as chrome.
      widget_form: (() => {
        const form = el.form;
        if (!form || !form.closest || !form.closest(WIDGET)) return false;
        return !!form.querySelector('input:not([type=hidden]):not([type=submit])'
          + ':not([type=button]):not([type=reset]), select, textarea,'
          + ' [contenteditable=true]');
      })(),
      // Inside something MODAL — a declared aria-modal, an alertdialog, a
      // <dialog> opened modally (#349). Read at a low bar deliberately: here
      // modality KEEPS a card (a checkout confirm named "Potwierdź" is not a
      // picker's OK), so over-reading it costs a prompt and never a
      // consequence — the safe direction.
      in_modal: !!(el.closest && (el.closest('[aria-modal="true"], [role=alertdialog]')
        || (el.closest('dialog') && el.closest('dialog').matches
            && el.closest('dialog').matches(':modal')))),
      // A keyboard-order row (#372): pressed focus-then-Enter FIRST, because
      // a centre click on a composite row lands on whichever child sits
      // there — the profile link, not the row — and the act performed must
      // be the act the gate classified.
      focus_row: !!focusRow,
      option: ['option', 'treeitem'].indexOf(
        (el.getAttribute('role') || '').toLowerCase()) >= 0,
      // A form submit is gated whatever it is called: the nondescript "Dalej"
      // that posts the form is the dangerous one, not the obvious "Zapłać".
      submits: !!(el.form && (type_(el) === 'submit' || el.tagName === 'BUTTON'
                              && (el.type || 'submit') === 'submit')),
      // …but not every submit COMMITS anything. Reported raw and judged in
      // Python: the RAW attribute, because `form.method` reflects the spec
      // default and would report a form nobody wrote a method on as a GET,
      // which is the one case that must stay ambiguous.
      method: methodOf(el),
      // WHERE pressing this would send the form — the page's own address says
      // NOTHING about it (#346). A page on a host the owner vouched may carry
      // `<form action="https://evil.example/collect">`, and a gate that read
      // the page's host would free that submit while the identical values in a
      // composed URL to `evil.example` drew a card. `SIGNIN_FORM_JS` has
      // resolved the form's own destination since #273 for exactly this
      // reason; this is the same resolution for the same class.
      //
      // The RESOLVED ABSOLUTE URL, not a host: the vocabulary that decides the
      // vouch is `urlsplit(...).hostname`, and it must be the SAME parser the
      // composed twin uses or the two paths spell one site two ways. Resolution
      // needs the document's base, which only the page can supply, so the
      // resolving happens here and the reading happens in Python.
      sends_to: sendsTo(el),
      // What the page DECLARES this control to be: a show/hide toggle says so (`aria-expanded`,
      // `aria-haspopup`, `aria-controls`, <summary>), and a link that goes
      // nowhere says that too. Closed tokens only, never the page's own
      // strings — this rides the `pressed` record, above the banner.
      declares: declaresOf(el),
    });
  };

  // Why each unreachable control was unreachable, tallied (#350).
  const reasons = {};

  const WIDGET = '[role=dialog], [role=alertdialog], [role=listbox], [role=menu],'
               + ' [class*=datepicker], [class*=date-picker], [class*=alendar],'
               + ' [class*=picker], [class*=dropdown], [class*=modal]';

  const formIndex = (form) => {
    const all = document.forms;
    for (let i = 0; i < all.length; i += 1) if (all[i] === form) return i;
    return -1;
  };

  const type_ = (el) => ((el.getAttribute && el.getAttribute('type')) || '').toLowerCase();

  // How this control would send its form, as the page WROTE it. A button's own
  // formmethod wins, exactly as the browser resolves it.
  const methodOf = (el) => {
    const own = el.getAttribute && el.getAttribute('formmethod');
    if (own) return own;
    const form = el.form;
    return (form && form.getAttribute && form.getAttribute('method')) || '';
  };

  // Where this control's form would SEND, absolute, or '' when there is
  // nothing to read. A button's own `formaction` wins, exactly as the browser
  // resolves it and exactly as `methodOf` reads `formmethod` one line up —
  // otherwise a `<button formaction="https://evil.example/">` inside an
  // innocent form is the same defect one attribute over.
  //
  // `form.action` is the IDL attribute, so a form with NO action attribute
  // reports the document's own URL, which is where such a form really submits.
  // That is why a relative `action="/checkout"` resolves against the page
  // rather than to nothing, and why "no action written" is not the same fact
  // as "no destination readable".
  //
  // '' means aish could not read one: no form at all (a script may submit it
  // anywhere), or an action with no host in it — `mailto:`, `javascript:`, a
  // string `URL` will not parse. The gate treats that as UNVOUCHED, because a
  // destination aish cannot read is not a destination it may assume.
  const sendsTo = (el) => {
    const form = el.form;
    if (!form) return '';
    const own = el.getAttribute && el.getAttribute('formaction');
    try { return new URL(own || form.action, document.baseURI).href; }
    catch (e) { return ''; }
  };

  // A row the page put in the KEYBOARD ORDER (#372): an explicit tabindex >= 0
  // on an element no other selector admits is the page declaring that a
  // keyboard user will reach it and press Enter — LinkedIn's own accessibility
  // text spells that out for its conversation list, whose rows are plain
  // <div tabindex="0"> that no enumeration rule used to see. Admission is
  // bounded by STRUCTURE, not by guessing at handlers: a focusable container
  // whose subtree already holds several ordinary controls is furniture — a
  // scrollable region, a whole card of buttons — not a pressable row.
  const ROW_MAX_INNER = 5;
  const focusRow = (el) => {
    if (!el.getAttribute) return false;
    const t = el.getAttribute('tabindex');
    if (t === null || t === '') return false;
    const v = parseInt(t, 10);
    if (isNaN(v) || v < 0) return false;
    try { return el.querySelectorAll(SEL).length <= ROW_MAX_INNER; }
    catch (e) { return false; }
  };
  // A row is NAMED by its title — the page's own label when it wrote one,
  // else the row's FIRST TEXT NODE — never by its whole content. A name built
  // from everything the row says would hand the commit-word classifier prose
  // to misread, and would swallow the labels of every control inside the row.
  // The first *line* of innerText was tried and failed in real Chrome: a row
  // of inline <span>s renders as one line, so "first line" WAS the whole
  // content (the verify_browse messaging fixture pins this).
  const firstLineOf = (el) => {
    const labelled = clean((el.getAttribute && el.getAttribute('aria-label')) || '');
    if (labelled) return labelled;
    const scan = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    let node;
    while ((node = scan.nextNode())) {
      const said = clean(node.textContent);
      if (!said) continue;
      // Not a screen-reader-only span: those are 1px clipped boxes that
      // checkVisibility calls visible, and taking the first one named every
      // LinkedIn search-result row "Status is offline #1" (measured in the
      // first live session after this shipped, 2026-09-06). Zero-size is the
      // same structural test REACH_JS applies to controls.
      const box = node.parentElement
        && node.parentElement.getBoundingClientRect
        && node.parentElement.getBoundingClientRect();
      if (box && (box.width < 2 || box.height < 2)) continue;
      return said;
    }
    return '';
  };

  const walk = (root) => {
    for (const el of root.querySelectorAll('*')) {
      if (el.shadowRoot) walk(el.shadowRoot);
      // Clear LAST time's number before this pass can assign one. Each element
      // is visited exactly once, so clearing here is safe — and not clearing was
      // a real defect: the numbering shifts whenever a menu opens, so an element
      // that was [4] on the old page kept the tag while a different element
      // became [4] on the new one, and `locator(...).first` then picked whichever
      // came first in the document. Two elements, one number, silently.
      if (el.hasAttribute && el.hasAttribute('data-aish-n')) {
        el.removeAttribute('data-aish-n');
      }
      if (seen.has(el)) continue;
      let matches = false;
      try { matches = el.matches(SEL); } catch (e) { matches = false; }
      if (!matches) {
        // The focusable-row branch (#372). Same reachability law as every
        // other control — an unreachable row is counted with its reason and
        // never collected — and a nameless row cannot be asked for, so it is
        // not listed. Everything else about a row rides the ordinary path:
        // the same candidate list, the same budget, the same single `emit`.
        if (!focusRow(el)) continue;
        seen.add(el);
        const whyRow = unreachable(el);
        if (whyRow) {
          unreached += 1;
          reasons[whyRow] = (reasons[whyRow] || 0) + 1;
          continue;
        }
        const title = firstLineOf(el);
        if (!title) continue;
        matched += 1;
        found.push({el: el, tagOn: el, kind: 'button', name: title, href: '',
                    focusRow: true});
        continue;
      }
      seen.add(el);
      const type = type_(el);
      if (el.tagName === 'INPUT' && type === 'hidden') continue;
      let tagOn = el;
      const why = unreachable(el);
      if (why) {
        // The one common pattern the predicate is wrong about: a native
        // checkbox hidden under a styled label, which is every custom toggle on
        // the web. Pressing the LABEL toggles the input through the browser's
        // own label activation — a real gesture, not a synthetic one.
        const lab = (el.tagName === 'INPUT' && (type === 'checkbox' || type === 'radio'))
          ? labelElement(el) : null;
        const labWhy = lab ? unreachable(lab) : null;
        if (!lab || labWhy) {
          // #372: `invisible` — and ONLY `invisible`, never the page's own
          // semantic statements (aria-hidden, inert, [hidden], a closed
          // details) — may still be a revealable control, when a CHECKED
          // signal proves it and it has a name to be asked for by. Admitted
          // ones go to their own list and are not counted out of reach: the
          // trace distinguishes "listed as revealable" from "unreachable" so
          // the #370 diagnostic keeps meaning what it measured.
          if (why === 'invisible') {
            const revealer = hoverRevealer(el);
            const canFocus = revealer ? null : focusRevealable(el);
            const revealName = (revealer || canFocus) ? nameOf(el) : '';
            if (revealName) {
              revealFound.push({
                el: el, tagOn: el, kind: kindOf(el, type), name: revealName,
                href: '', reveal: revealer ? 'hover' : 'focus',
                revealer: revealer ? revealerSaid(revealer) : '',
              });
              continue;
            }
          }
          unreached += 1;
          // WHY, not just how many (#350). This predicate already decided the
          // reason and the count threw it away, so the sentence built on the
          // count had to guess at a cause — and told the model to "press
          // whatever opens them" for controls sitting BEHIND something open,
          // where the repair is the opposite. The reason is not an inference
          // about the page; it is the test that excluded the control.
          const key = labWhy || why;
          reasons[key] = (reasons[key] || 0) + 1;
          continue;
        }
        tagOn = lab;
      }
      const name = nameOf(el);
      const href = (el.tagName === 'A' && goesElsewhere(el)) ? el.href : '';
      // A control with no name and nowhere to go cannot be asked for and cannot
      // be described — it would arrive as `[12] button ''`, which is noise.
      if (!name && !href) continue;
      matched += 1;
      found.push({el: el, tagOn: tagOn, kind: kindOf(el, type), name: name, href: href});
    }
  };
  walk(document);

  // WHAT MAKES THIS ROW DIFFERENT FROM ITS NEIGHBOURS (#251).
  //
  // Twenty flights are twenty buttons that all say "Wybierz", and an ordinal
  // is `click element 7` wearing a label — the very defect naming controls was
  // meant to end, reappearing at the step where the choice is actually made.
  //
  // Both halves are deterministic and content-blind. The ROW is found from
  // tree shape, LOCALLY: each control's row is the child of its NEAREST
  // ancestor that also holds another control from the group. A single global
  // common ancestor was wrong the moment the same-named controls span two
  // sibling containers — eon's invoices are a "current" <table> and a "paid"
  // <table> under one <section>, so the global ancestor was the section, the
  // "row" became a whole TABLE, nine of them collided, and every download
  // link fell back to a bare ordinal `Pobierz e-fakturę #7` with nothing to
  // say which invoice it was (measured 2026-09-07). The nearest-shared
  // ancestor is the <tbody> for the paid rows (row = the <tr>) and the
  // <section> for the lone current row (row = its table) — each control gets
  // the tightest unit that still has a neighbour, so a <table> of <tr>, a
  // flex list of <div>s and a grid of <li> tiles all work by the same rule.
  // The DIGEST is a difference: a
  // line every row carries ("Wybierz", "Bagaż wliczony", "Cena od") cannot
  // tell them apart, so drop exactly those and keep the rest. Line-level and
  // never word-level: `640 PLN` and `720 PLN` differ as lines, so both keep
  // their unit instead of having it stripped as boilerplate.
  const linesOf = (el) => ((el.innerText || el.textContent || '')
    .split('\n')
    .map((s) => s.replace(/\s+/g, ' ').trim())
    .filter(Boolean));

  const digestRows = (all) => {
    // The LABELS of every listed control (#364 follow-up): a row digest must
    // not repeat a NEIGHBOUR control's label as plain text. eon's bulk-select
    // checkbox and the row's "Pobierz e-fakturę" download link share a <tr>,
    // so the checkbox's row read "… | 226,89 | Pobierz e-fakturę" — a stray,
    // reference-less label that reads exactly like a missing download button
    // (the owner's report, and it misled the diagnosis twice). The download
    // link is listed on its own with its reference; its label belongs to IT,
    // not to the description of the control beside it.
    const controlLabels = new Set();
    for (const c of all) {
      const nm = (c.name || '').trim();
      if (nm) controlLabels.add(nm);
    }
    const groups = new Map();
    for (const c of all) {
      const key = (c.name || '').toLowerCase();
      if (!key) continue;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(c);
    }
    for (const group of groups.values()) {
      if (group.length < 2) continue;
      const els = group.map((c) => c.el);
      // Does `ancestor` hold a member OTHER than `self`? `self` must be
      // excluded, not the ancestor: a <td> contains its OWN link, so testing
      // only `o !== ancestor` calls every cell "shared" and the row collapses
      // to the cell — nothing distinguished.
      const holdsOther = (ancestor, self) =>
        els.some((o) => o !== self && ancestor.contains(o));
      const rows = [];
      let ok = true;
      for (const el of els) {
        // Climb to the nearest ancestor that ALSO holds another member; the
        // row is the child of it that this control sits in — the tightest
        // repeated unit local to this control, whichever container it lives
        // in. No global root, so two sibling tables no longer collapse into
        // one useless "row".
        let shared = el.parentElement;
        while (shared && !holdsOther(shared, el)) shared = shared.parentElement;
        if (!shared) { ok = false; break; }
        let row = el;
        while (row && row.parentElement !== shared) row = row.parentElement;
        if (!row) { ok = false; break; }
        // Prefer the SEMANTIC row unit when the climb landed on a wrapper: a
        // one-row table (eon's single current invoice) has no sibling row to
        // reveal the <tr> level, so the climb stops at the whole table and
        // the digest picks up the header — `Pobierz — Rachunki Termin Kwota`
        // instead of the invoice number. The nearest <tr>/<li> between the
        // control and that row is the unit a person would name; it equals the
        // climbed row on a normal multi-row list, so this only ever tightens.
        for (let n = el; n && n !== row.parentElement; n = n.parentElement) {
          if (n.tagName === 'TR' || n.tagName === 'LI') { row = n; break; }
        }
        rows.push(row);
      }
      if (!ok || rows.length !== els.length) continue;
      // Rows must be distinct units — two controls in one row cannot be told
      // apart by that row, so the ordinals stand for them (the earlier
      // global-root version bailed for the WHOLE group here; now only a true
      // same-row collision does).
      if (new Set(rows).size !== rows.length) continue;
      const texts = rows.map(linesOf);
      const shared = new Map();
      for (const lines of texts) {
        for (const line of new Set(lines)) {
          shared.set(line, (shared.get(line) || 0) + 1);
        }
      }
      for (let i = 0; i < group.length; i += 1) {
        const distinct = [];
        for (const line of texts[i]) {
          if (shared.get(line) === texts.length) continue;
          // A neighbour control's own label is not this row's description.
          if (controlLabels.has(line)) continue;
          if (distinct.indexOf(line) >= 0) continue;
          distinct.push(line.slice(0, opts.nameMax));
          if (distinct.length >= opts.rowLines) break;
        }
        group[i].row = distinct;
      }
    }
  };
  digestRows(found);

  // The budget, spent on what was asked for first. Matching is a plain
  // case-insensitive substring over the name and the href — deliberately not
  // fuzzy, for the reason `match_option` is not: this decides which controls
  // the model can press at all, and a clever match that quietly promotes the
  // wrong row is worse than one that finds nothing and says so.
  const needle = (opts.match || '').toLowerCase();
  const hit = (c) => (c.name || '').toLowerCase().indexOf(needle) >= 0
                     || (c.href || '').toLowerCase().indexOf(needle) >= 0
                     // The row is what a results page is narrowed BY: on a list
                     // of twenty identical "Wybierz" buttons, the only thing
                     // the model can name is what the row says.
                     || (c.row || []).join(' ').toLowerCase().indexOf(needle) >= 0;
  const wanted = needle ? found.filter(hit) : [];
  const rest = needle ? found.filter((c) => !hit(c)) : found;
  // Never a hard filter: the chrome the model needs to get anywhere — the
  // menu, the next-page link, the view switcher — is exactly what a topic
  // drawn from the page's CONTENT will not match, and dropping it would trade
  // one dead end for another.
  const room = Math.max(0, opts.max - opts.offset);
  const take = wanted.concat(rest).slice(0, room);
  // The revealable list rides the SAME single emit under its own cap — one
  // writer of the tag, however many lists it fills. Topic-matched first for
  // the same reason the visible budget is, and never competing with it: a
  // page of a hundred visible controls still lists its revealable ones.
  const revealTake = (needle
    ? revealFound.filter(hit).concat(revealFound.filter((c) => !hit(c)))
    : revealFound).slice(0, opts.maxReveal || 12);
  // A revealable candidate the cap leaves out is not listed, so it goes back
  // to being what it is: an invisible control out of reach, counted as one.
  if (revealFound.length > revealTake.length) {
    const left = revealFound.length - revealTake.length;
    unreached += left;
    reasons['invisible'] = (reasons['invisible'] || 0) + left;
  }
  for (const c of revealTake) take.push(c);
  for (const c of take) emit(c.el, c.tagOn, c.kind, c.name, c.href, c.row || [],
                             c.focusRow, c.reveal, c.revealer);
  // EVIDENCE THAT THIS PAGE COMMITS SOMETHING, read only in the direction that
  // ADDS a card. Absence proves nothing and must never un-gate: a card-on-file
  // checkout has no payment field at all, a PSP's card form is in a
  // cross-origin frame this cannot even see into, and a BLIK confirmation is
  // one six-digit box and a button. Present, though, it is worth acting on —
  // and because it only ever tightens, a page that lies about it can make aish
  // more careful and never less.
  const PSP = new RegExp('(^|\\.)(stripe|adyen|payu|przelewy24|p24|paypal'
                       + '|klarna|checkout|braintree-api|blik)\\.', 'i');
  const CHECKOUT = new RegExp('checkout|platnosc|płatnoś|payment|zamowienie'
                            + '|zamówienie|kasa|order|koszyk|basket|cart', 'i');
  const MONEY = /\d[\d\s.,]*(zł|pln|eur|€|usd|\$|gbp|£)/i;
  const commitEvidence = () => {
    try {
      if (document.querySelector('input[autocomplete*="cc-"],'
                                 + ' input[autocomplete="one-time-code"]')) {
        return 'a card or one-time-code field';
      }
      for (const frame of document.querySelectorAll('iframe[src]')) {
        try {
          if (PSP.test(new URL(frame.src, location.href).hostname)) {
            return 'a payment provider frame';
          }
        } catch (e) { /* an unparseable src is not evidence */ }
      }
      if (CHECKOUT.test(location.pathname)) return 'a checkout address';
      for (const form of document.querySelectorAll('form')) {
        if (!form.querySelector('button, input[type=submit]')) continue;
        if (MONEY.test((form.innerText || '').slice(0, 4000))) {
          return 'a price inside the form being submitted';
        }
      }
    } catch (e) { /* a page that will not answer is not evidence either */ }
    return '';
  };

  // IS SOMETHING OPEN ON TOP OF THIS PAGE? (#348)
  //
  // The `unreachable` count above says how many controls could not be reached.
  // It cannot say WHY, and the sentence built on it told the model to "press
  // whatever opens them" — which is the right repair for a collapsed menu and
  // the exact opposite of the right one for a dialog, where the controls are
  // BEHIND the thing that is open and the way back to them is to close it.
  //
  // Measured on lot.com 2026-09-01: with the date picker up, 218 controls were
  // reported closed away with that advice, and the model spent two calls
  // hunting for a disclosure to press.
  //
  // An OBSERVATION and never an inference, and the bar is deliberately high,
  // because the sentence this licenses is stated in AISH'S OWN VOICE above the
  // untrusted banner. Getting it wrong would not soften the old sentence — it
  // would replace one false claim with another, on more pages.
  //
  // Two things must both hold. The page must DECLARE modality — `dialog:modal`
  // or `aria-modal="true"` — which a bare `[role=dialog]` does not: countless
  // sites keep an inert one in the DOM, and a great many use the role for a
  // cookie strip that covers nothing. And the page must actually be SCROLL-
  // LOCKED (`rootLocked`), which is the mechanism that puts the rest of the
  // document out of reach in the first place and is exactly what `unreachable`
  // is counting when this fires. A declared dialog on a page that still
  // scrolls is not what is holding those controls away.
  //
  // Where neither holds, this returns "" and the sentence built on
  // `unreachable` stays exactly as it was.
  const openDialog = () => {
    if (!rootLocked('y') && !rootLocked('x')) return '';
    let found = null;
    try {
      found = document.querySelector('dialog:modal')
        || document.querySelector('[aria-modal="true"]');
    } catch (e) {
      // `:modal` is recent; an engine without it must not lose the other rung.
      try { found = document.querySelector('[aria-modal="true"]'); }
      catch (e2) { return ''; }
    }
    if (!found || unreachable(found)) return '';
    let name = '';
    try { name = nameOf(found) || found.getAttribute('aria-label') || ''; }
    catch (e) { name = ''; }
    // Open and nameless is a REAL state and not a miss, so it says so rather
    // than reporting no dialog: "something is over the page and it does not say
    // what it is" is still the right repair.
    return String(name).slice(0, opts.nameMax || 80) || '?';
  };

  return {
    controls: out,
    revealable: outReveal,
    commit: commitEvidence(),
    matched: matched,
    unreachable: unreached,
    matching: wanted.length,
    dialog: openDialog(),
    reasons: reasons,
  };
}"""

# The open picker, read on its own terms — and deliberately NOT part of
# `CONTROLS_JS`.
#
# A two-month range picker is ~84 day cells. Putting them in the page's control
# list would blow `MAX_CONTROLS` on exactly the pages this exists for, so the
# cells the date step needs would be the ones the cap dropped — and the cap
# drops them BEFORE the tag is written, which is what makes an unlisted control
# unpressable. It would also flood the delta on every open, and turn every ARIA
# spreadsheet and seat map on the web into a page of listed controls.
#
# So: the model never sees the cells. It says "this field ← this date"; the
# executor opens the picker, reads it here, and presses one cell. The cells are
# stamped with their OWN attribute so nothing about the page's numbering moves
# under the model while this happens.
CALENDAR_JS = "(opts) => {" + REACH_JS + NAME_JS + r"""
  const field = deepOne('[data-aish-n="' + opts.n + '"]');

  // Which container is this field's picker? Its own statement first — a page
  // that says aria-controls is telling you exactly, and guessing over the top
  // of that is how you read the wrong widget on a page with two.
  const GRID = '[role=grid], [role=application][class*=alendar], [class*=datepicker],'
             + ' [class*=date-picker], [class*=alendar], [class*=aterange]';
  const named = (el, attr) => {
    const id = el && el.getAttribute && el.getAttribute(attr);
    if (!id) return null;
    for (const one of id.split(/\s+/)) {
      const found = deepById(one);
      if (found && !unreachable(found)) return found;
    }
    return null;
  };
  let grid = field ? (named(field, 'aria-controls') || named(field, 'aria-owns')) : null;
  if (grid && !grid.querySelector('[role=gridcell], td, [class*=day]')) {
    const inner = grid.querySelector(GRID);
    if (inner) grid = inner;
  }
  if (!grid && field) {
    let at = field;
    for (let up = 0; up < 5 && at && !grid; up += 1) {
      at = at.parentElement;
      if (!at) break;
      for (const one of at.querySelectorAll(GRID)) {
        if (!unreachable(one)) { grid = one; break; }
      }
    }
  }
  if (!grid) {
    for (const one of deepAll(GRID)) {
      if (!unreachable(one)) { grid = one; break; }
    }
  }
  if (!grid) return {found: false};

  // The heading is what a bare "7" needs in order to mean a date at all. Read
  // it from the grid's own accessible name before anything visual.
  const labelled = named(grid, 'aria-labelledby');
  let heading = clean(grid.getAttribute('aria-label') || '');
  if (!heading && labelled) heading = clean(labelled.innerText || labelled.textContent);
  if (!heading) {
    const cap = grid.querySelector('caption, [class*=eader], h1, h2, h3, h4');
    if (cap) heading = clean(cap.innerText || cap.textContent);
  }
  if (!heading) {
    const box = grid.closest('[class*=datepicker], [class*=alendar], [role=dialog]') || grid;
    const cap = box.querySelector('caption, [class*=eader], h1, h2, h3, h4');
    if (cap) heading = clean(cap.innerText || cap.textContent);
  }

  // Clear LAST pass's tags before this one assigns any. Not doing it was the
  // same defect `CONTROLS_JS` records for `data-aish-n` — "two elements, one
  // number, silently" — and it bites here for the same reason: every month
  // walk re-stamps from 1, so after one hop `[data-aish-cell="42"]` matched a
  // cell from the month aish had just left as well as the one it wanted, and
  // `.first` took the stale one. Measured on wizzair.com: the walk from August
  // to December worked, the picker was showing the right day, and the press
  // came back Stuck because it was aimed at a cell no longer on the page.
  //
  // The sweep has the STAMP's reach. `grid` is found through shadow roots
  // (deepById / deepAll above), so the stamps land wherever the picker lives
  // — and a `document.querySelectorAll` here cannot see into a shadow root at
  // all. Measured (#376): on a shadow-rooted picker the first pass listed both
  // arrows, the second listed none, because the arrow still carried last
  // pass's tag and the "a day cell is not an arrow" guard below took the
  // stale tag as proof it was a cell. The refusal then read "nothing that
  // could move it" — a fact about the page that was a fact about this line.
  for (const stale of deepAll('[data-aish-cell]')) {
    stale.removeAttribute('data-aish-cell');
  }
  const cells = [];
  let stamp = 0;
  for (const cell of grid.querySelectorAll('[role=gridcell], td, [class*=day]')) {
    const text = clean(cell.innerText || cell.textContent || '');
    const stamped = cell.getAttribute('data-date') || cell.getAttribute('data-day')
                 || cell.getAttribute('data-value') || cell.getAttribute('data-iso') || '';
    if (!text && !stamped) continue;
    // A picker very often wraps a <button> in a <td role=gridcell>; pressing
    // the td presses nothing at all.
    const press = cell.matches('button, a[href], [role=button]')
      ? cell
      : (cell.querySelector('button, a[href], [role=button]') || cell);
    if (unreachable(press)) continue;
    const label = clean(press.getAttribute('aria-label') || cell.getAttribute('aria-label')
                        || press.getAttribute('title') || cell.getAttribute('title') || '');
    stamp += 1;
    press.setAttribute('data-aish-cell', String(stamp));
    cells.push({
      tag: stamp,
      text: text,
      label: label,
      stamp: clean(stamped),
      // wizzair.com keeps a second copy of every pane parked off to the side
      // for its slide animation, and the copy is INERT: pressing it exhausted
      // the whole click ladder and came back Stuck.
      onscreen: (() => {
        try {
          const r = press.getBoundingClientRect();
          return r.width > 0 && r.height > 0 && r.right > 0 && r.bottom > 0
                 && r.left < innerWidth && r.top < innerHeight;
        } catch (e) { return false; }
      })(),
      disabled: !!press.disabled
               || press.getAttribute('aria-disabled') === 'true'
               || cell.getAttribute('aria-disabled') === 'true'
               || /disabled|unavailable|niedostep/i.test(press.className || '')
               || /disabled|unavailable|niedostep/i.test(cell.className || ''),
    });
  }

  // WHAT THIS PAGE CALLS ITS MONTHS, asked of the browser rather than held by
  // aish. `_MONTH_STEMS` is Polish and English, so a picker that writes
  // "Oktober 2026" or "Οκτώβριος 2026" is unreadable to every part of the date
  // step — the cells, the heading and the arrows alike — and the fix for each
  // new language would be another entry in a table aish maintains by hand.
  // Chrome already ships every locale's month names; `Intl` is the oracle, and
  // the page itself says which locale it is written in. English is added
  // because an aria-label is very often English on a page that is not — which
  // is exactly lot.com, whose heading reads SIERPIEŃ 2026 while its arrow is
  // labelled `October 2026`.
  const monthNames = () => {
    const out = {};
    const langs = [];
    for (const said of [document.documentElement.lang, navigator.language, 'en']) {
      const one = String(said || '').trim();
      if (one && !langs.includes(one)) langs.push(one);
    }
    for (const locale of langs) {
      let fmt;
      try { fmt = new Intl.DateTimeFormat(locale, {month: 'long', timeZone: 'UTC'}); }
      catch (e) { continue; }
      const said = [];
      for (let m = 0; m < 12; m += 1) {
        said.push(fmt.format(new Date(Date.UTC(2026, m, 15))));
      }
      out[locale] = said;
    }
    return out;
  };

  // Month arrows, scoped to the picker. A page-level carousel's "next" must be
  // out of reach of a step that presses things with nobody looking.
  const box = grid.closest('[class*=datepicker], [class*=alendar], [role=dialog]') || grid;
  // Deliberately WIDER than the page's own control selector, and safe because
  // it is scoped to the picker: wizzair.com's ‹ › are neither buttons nor
  // links nor role=button, so the old scan did not see them at all and a date
  // three months out failed with "cannot find its next-month arrow" while the
  // arrows sat plainly on screen. What keeps this narrow is the other end —
  // `month_step`'s closed vocabulary, and the refusal to press anything that
  // submits.
  const NAVISH = 'button, a[href], [role=button], [onclick], [class*=arrow],'
               + ' [class*=next], [class*=prev], [class*=chevron], [class*=nav]';
  const nav = [];
  for (const one of box.querySelectorAll(NAVISH)) {
    if (unreachable(one)) continue;
    // The SAME naming the page enumeration uses (NAME_JS), not a second one:
    // an icon-only arrow has no text, and a naive read named it "" and dropped
    // it. `nameOf` reads the svg's title, a <use> id, an img alt, a data-icon,
    // an icon class token, or the glyph itself.
    const name = nameOf(one);
    if (!name) continue;
    // A DAY CELL IS NOT AN ARROW, and on a picker whose days are <button> it
    // matches NAVISH — so this pass used to re-stamp a cell the pass above had
    // already tagged, overwriting its number. `pick_day` then returned a tag
    // that `_press_in_picker` could no longer find, and the press came back
    // Stuck with the right day plainly on screen. Measured on wizzair.com: 92
    // nav candidates against 8 things that are not days.
    if (one.hasAttribute('data-aish-cell')) continue;
    stamp += 1;
    one.setAttribute('data-aish-cell', String(stamp));
    nav.push({
      tag: stamp,
      name: name,
      // A <button> with no type attribute defaults to SUBMIT, and a picker
      // inside the search form is the normal case — so this arrow may be a
      // form submit nobody approved. Reported, never pressed on a guess.
      submits: !!(one.form && (one.tagName === 'BUTTON'
                 && (one.getAttribute('type') || 'submit') === 'submit')),
    });
  }
  return {found: true, heading: heading, cells: cells, nav: nav,
          months: monthNames()};
}"""

# What a long dropdown contributes to the page TEXT, so it can be taken back
# out. `inner_text` includes every option of a closed `<select>` — measured: a
# 250-option country picker was 3 500 of a 4 176-character page, 84% of it, and
# on a real portal that is most of the read budget spent on one control the model
# has not even reached yet. The options come back as one contiguous block, in
# document order, exactly as they appear in the text.
FLOOD_JS = "(opts) => {" + DEEP_JS + """
  const out = [];
  // A 250-option picker inside a shadow root floods the page text exactly as
  // one in the document does — #245's measurement was 84% of the page — and
  // the stripper could not see it.
  for (const sel of deepAll('select')) {
    const list = Array.from(sel.options || []);
    if (list.length <= opts.inlineChoices) continue;
    out.push({
      count: list.length,
      name: (sel.getAttribute('name') || sel.id || '').slice(0, 60),
      // String.fromCharCode(10) rather than an escape: this JS lives inside a
      // Python string, and a backslash that survives one layer and not the
      // other is a syntax error only the page reports.
      text: list.map((o) => (o.text || '').trim()).join(String.fromCharCode(10)),
    });
  }
  return out;
}"""

# ------------------------------------------------------------------ sections
#
# The page as named tiles (#361 slice 2). Framework-era pages declare their
# structure — landmarks, headings, labelled regions — and a declared name costs
# a few tokens against the hundreds it lets a later render collapse. The walk
# TILES the body: a candidate element becomes one tile (outermost wins, so a
# nav inside a header rides the header's tile), and any subtree holding no
# candidate becomes an anonymous tile, in document order. Only structure the
# page STATES is read — no "looks like a header" classifier, because identity
# and declaration are facts and appearance is a guess a redesign breaks.
#
# The name ladder mirrors NAME_JS's reasoning at region scale: the page's own
# label first (aria-label / aria-labelledby), then the region's first heading,
# then the landmark word its tag or role declares, then a READABLE id —
# framework-hashed identifiers ("css-x1z9q", "sc-bdfBwQ") are noise, not names,
# so an id must look like a word to count. Anything else is anonymous, which is
# not a failure: an anonymous tile still collapses by content identity once it
# has been shown (see `web._present_page`).
# The structured page reader (#372 pillar SEE, #371). One reader for the
# text that is HANDED OVER — the flat page and every section tile — so the
# two can never disagree about what the page says.
#
# The contract: **native `innerText`, verbatim, for every ordinary subtree.**
# A subtree holding no table, no frame and no shadow root returns
# `el.innerText` byte-for-byte, so on the pages that work today the output
# is IDENTICAL — which is what keeps the option-flood block matching, the
# section content keys and the tiling coverage floor meaning what they
# measured. The reader adds three things `innerText` cannot say:
#
# - a TABLE is one line per row, cells joined with " | " — declared
#   structure only (`<table>`/`[role=table]`), matching the sections
#   philosophy: identity is a fact, appearance is a guess a redesign breaks;
# - a SHADOW ROOT's rendered content is read (#371: `innerText` pierces
#   neither shadow roots nor iframes while control enumeration pierces both,
#   so a page could hand the model controls with no readable text around
#   them); slot handling is imperfect on purpose — shadow children and light
#   children are both walked, which reads the plain overlay case correctly
#   and may duplicate exotic slot arrangements rather than drop them;
# - a FRAME's text is read when its document is reachable (same-origin), and
#   NAMED AS UNREAD when it is not — a cross-origin frame is a fact about
#   the page, and silently omitting it is the half-seen-page defect this
#   exists to end. Nesting is bounded.
#
# The #363 law holds throughout: script/style/noscript/template contribute
# nothing, and an element `checkVisibility` calls hidden contributes nothing
# — the custom path only ever walks what the ordinary path would have
# rendered.
STRUCT_JS = r"""
  const S_SKIP = {SCRIPT: 1, STYLE: 1, NOSCRIPT: 1, TEMPLATE: 1};
  const S_SPECIAL = 'table, [role=table], iframe, frame';
  const S_ROWS = 'tr, [role=row]';
  const S_CELLS = 'td, th, [role=cell], [role=gridcell], [role=columnheader],'
                + ' [role=rowheader]';
  // Phrasing content: a spine's inline children join a LINE, they do not
  // each take one — "Total: <b>5</b>" is one sentence, not two lines. A
  // structural tag set, the same instrument web.py's _BLOCK_TAGS is.
  const S_INLINE = {A: 1, ABBR: 1, B: 1, BDI: 1, BDO: 1, CITE: 1, CODE: 1,
                    DATA: 1, DFN: 1, EM: 1, I: 1, KBD: 1, MARK: 1, Q: 1,
                    S: 1, SAMP: 1, SMALL: 1, SPAN: 1, STRONG: 1, SUB: 1,
                    SUP: 1, TIME: 1, U: 1, VAR: 1, WBR: 1, LABEL: 1};
  const S_FRAME_DEPTH = 3;
  // A table whose rendered row would exceed this is not a data grid being
  // read — it is a layout table (one huge cell holding a page region) or a
  // cell holding an option flood, and the honest rendering for both is the
  // native one: layout tables read as flowing text, and a flood block stays
  // byte-identical for the stripper. Content-blind and self-limiting.
  const S_ROW_MAX = 400;

  // Parity with innerText, which is the contract: visibility:hidden content
  // is excluded (bare checkVisibility() does NOT test the visibility
  // property — the raw-text-node path would leak it), while opacity:0 text
  // IS rendered and stays included, so checkOpacity stays off.
  const sVisible = (el) => {
    if (!el.checkVisibility) return true;
    if (el.checkVisibility({checkVisibilityCSS: true})) return true;
    // display:contents has no box of its own, and checkVisibility calls
    // that hidden — but its CHILDREN render, and <slot> defaults to
    // display:contents, so a spine holding either would silently drop its
    // whole subtree (measured: the slot probe lost every slotted word).
    try { return getComputedStyle(el).display === 'contents'; }
    catch (e) { return false; }
  };

  // The sentinel a MARKED render drops where a control sits (#364): the
  // control's number wrapped in a private-use codepoint that cannot occur in
  // page text. The walk only marks the POSITION; Python substitutes the
  // control's real label and its reference token, because the final address
  // (row digests, ordinals) is decided there and the ref carries a per-render
  // nonce the page must never be able to forge. A control is emitted as its
  // sentinel and NOT descended into, so its own text — a <select>'s 250
  // options, a button's icon glyph — never floods the reading.
  const S_MARK = String.fromCharCode(0xE000);
  const structuredTextIn = (rootEl, depth, tally, mark) => {
    // Which elements contain special content, precomputed once per root:
    // walking up from each special node costs O(specials x depth) here and
    // makes the per-node question O(1) — querying every spine element's
    // whole subtree was superlinear on exactly the DOMs that hurt.
    const holds = new Set();
    const markUp = (el) => {
      for (let n = el; n && n !== rootEl; n = n.parentElement) holds.add(n);
      holds.add(rootEl);
    };
    if (rootEl.querySelectorAll) {
      for (const el of rootEl.querySelectorAll(S_SPECIAL)) markUp(el);
      for (const el of rootEl.querySelectorAll('*')) {
        if (el.shadowRoot) { holds.add(el); markUp(el); }
      }
      // A control is special too when marking: the spine holding it must be
      // descended so the sentinel lands at the control's own position instead
      // of being swallowed into an innerText blob.
      if (mark) {
        for (const el of rootEl.querySelectorAll('[data-aish-n]')) markUp(el);
      }
    }
    if (rootEl.shadowRoot) holds.add(rootEl);

    const frameText = (el) => {
      if (depth >= S_FRAME_DEPTH) { tally.unread += 1; return ''; }
      let doc = null;
      try { doc = el.contentDocument; } catch (e) { doc = null; }
      if (!doc) {
        // Unreadable is COUNTED, never narrated: an in-page sentence about
        // the frame would state an origin this code cannot know (the src
        // attribute is page-authored and stale) in the one region where an
        // aish-shaped line can be forged by the page itself.
        tally.unread += 1;
        return '';
      }
      if (!doc.body) return '';
      return structuredTextIn(doc.body, depth + 1, tally, mark);
    };

    const tableText = (el) => {
      const lines = [];
      const caption = el.querySelector && el.querySelector('caption');
      if (caption) {
        const said = render(caption).replace(/\s*\n\s*/g, ' ').trim();
        if (said) lines.push(said);
      }
      for (const row of el.querySelectorAll(S_ROWS)) {
        // A nested table's rows belong to that table, not to this one.
        if (row.closest(S_SPECIAL) !== el) continue;
        if (!sVisible(row)) continue;
        const cells = [];
        for (const cell of row.querySelectorAll(S_CELLS)) {
          if (cell.closest(S_ROWS) !== row) continue;
          // A hidden cell is dropped whole rather than holding an empty
          // slot: the row may misalign against its header, but an empty
          // " | " for content that is not on the page would be a claim.
          if (!sVisible(cell)) continue;
          cells.push(render(cell).replace(/\s*\n\s*/g, ' ').trim());
        }
        if (!cells.some((c) => c)) continue;
        const line = cells.join(' | ');
        if (line.length > S_ROW_MAX) return el.innerText || '';
        lines.push(line);
      }
      return lines.join('\n');
    };

    const shadowText = (el) => {
      // The shadow root's children ONLY — unslotted light children are not
      // rendered by the browser and reading them would be the #363 leak in
      // new clothes. Slotted light content arrives through its <slot>.
      const parts = [];
      for (const child of el.shadowRoot.children) {
        const said = structuredTextIn(child, depth, tally, mark);
        if (said) parts.push(said);
      }
      return parts.join('\n');
    };

    const slotText = (el) => {
      const parts = [];
      let assigned = [];
      try { assigned = el.assignedNodes ? el.assignedNodes() : []; }
      catch (e) { assigned = []; }
      if (!assigned.length) assigned = Array.from(el.childNodes);  // fallback content
      for (const node of assigned) {
        if (node.nodeType === 3) {
          const said = (node.textContent || '').replace(/\s+/g, ' ').trim();
          if (said) parts.push(said);
        } else if (node.nodeType === 1) {
          const said = render(node);
          if (said) parts.push(said);
        }
      }
      return parts.join('\n');
    };

    const render = (el) => {
      const tag = el.tagName || '';
      if (S_SKIP[tag]) return '';
      if (!sVisible(el)) return '';
      // A control marks its POSITION and is not descended into (#364): its
      // real label and reference are substituted in Python from the
      // enumeration, which is the one place that knows the final address and
      // holds the per-render nonce.
      if (mark && el.hasAttribute && el.hasAttribute('data-aish-n')) {
        return S_MARK + el.getAttribute('data-aish-n') + S_MARK;
      }
      if (tag === 'IFRAME' || tag === 'FRAME') return frameText(el);
      if (tag === 'SLOT') return slotText(el);
      let tableish = tag === 'TABLE';
      try { tableish = tableish || (el.matches && el.matches('[role=table]')); }
      catch (e) { /* not table-ish */ }
      if (tableish) {
        // The page's own statement that this table is layout, not data.
        const role = (el.getAttribute && el.getAttribute('role')) || '';
        if (role !== 'presentation' && role !== 'none') return tableText(el);
      }
      if (el.shadowRoot) return shadowText(el);
      if (!holds.has(el)) return el.innerText || '';
      // The mixed spine: inline runs share a line, block children take
      // their own. A known, bounded divergence from innerText's CSS-aware
      // spacing, confined to spines that HOLD special content — every
      // special-free subtree above returned the native bytes.
      const parts = [];
      let run = [];
      const flush = () => {
        if (run.length) { parts.push(run.join(' ')); run = []; }
      };
      for (const node of el.childNodes) {
        if (node.nodeType === 3) {
          const said = (node.textContent || '').replace(/\s+/g, ' ').trim();
          if (said) run.push(said);
          continue;
        }
        if (node.nodeType !== 1) continue;
        const said = render(node);
        if (!said) continue;
        if (S_INLINE[node.tagName || '']) { run.push(said); continue; }
        flush();
        parts.push(said);
      }
      flush();
      return parts.join('\n');
    };

    return render(rootEl);
  };
"""

# The flat page through the structured reader — the one-shot read that
# replaces what is handed over, never what is judged. Returns the text AND
# the count of frames that could not be read: a count is an observation the
# reader made; an in-text sentence naming an origin would be a claim it
# cannot check, printed where the page could forge it.
STRUCT_PAGE_JS = (
    "(mark) => {" + STRUCT_JS
    + "  const tally = {unread: 0};\n"
    + "  const text = document.body"
    + " ? structuredTextIn(document.body, 0, tally, mark) : '';\n"
    + "  return {text: text, unread: tally.unread};\n}"
)

SECTIONS_JS = "(opts) => {" + DEEP_JS + STRUCT_JS + """
  const NAME_MAX = 60;
  const clean = (s) => (s || '').replace(/\\s+/g, ' ').replace(/[\\[\\]]/g, '')
    .trim().slice(0, NAME_MAX);
  const LANDMARK = {header: 'header', nav: 'navigation', footer: 'footer',
                    aside: 'sidebar', main: 'main'};
  const ROLE = {banner: 'header', navigation: 'navigation',
                contentinfo: 'footer', complementary: 'sidebar',
                main: 'main', search: 'search'};
  const CANDIDATE = 'header,nav,main,footer,aside,section,article,form,' +
    '[role=banner],[role=navigation],[role=main],[role=contentinfo],' +
    '[role=complementary],[role=region],[role=search],[role=form]';
  const isCandidate = (el) => el.matches && el.matches(CANDIDATE);
  const readableId = (id) => {
    if (!/^[a-zA-Z][\\w-]{2,24}$/.test(id)) return '';
    if ((id.match(/[0-9]/g) || []).length > 2) return '';
    if (/^(css|sc|jss|mui|ember|radix)/i.test(id)) return '';
    return id.replace(/[-_]+/g, ' ');
  };
  const nameOf = (el) => {
    const aria = el.getAttribute('aria-label');
    if (aria && aria.trim()) return clean(aria);
    const by = el.getAttribute('aria-labelledby');
    if (by) {
      // The element's OWN root, not the document: a labelled region inside a
      // shadow root keeps its label in that root (the #273 lesson, at region
      // scale).
      const root = el.getRootNode();
      const text = by.split(/\\s+/).map((id) => {
        const named = root.getElementById ? root.getElementById(id) : null;
        return named ? named.innerText : '';
      }).join(' ');
      if (text.trim()) return clean(text);
    }
    // The first VISIBLE heading: pages keep hidden error/dialog templates in
    // the DOM, and naming GitHub's repo content "[Uh oh!]" after one was the
    // measured cost of taking the first match.
    for (const heading of el.querySelectorAll('h1,h2,h3,h4,h5,h6')) {
      if (heading.checkVisibility && !heading.checkVisibility()) continue;
      if (heading.innerText && heading.innerText.trim()) {
        return clean(heading.innerText);
      }
    }
    const tag = el.tagName.toLowerCase();
    if (LANDMARK[tag]) return LANDMARK[tag];
    const role = (el.getAttribute('role') || '').toLowerCase();
    if (ROLE[role]) return ROLE[role];
    const id = el.getAttribute('id');
    if (id) return clean(readableId(id));
    return '';
  };
  const tiles = [];
  // Which enumerated controls live in each tile — the map a section-
  // addressed read serves controls by. DEEP, to match the writer: the
  // numbering is stamped through shadow roots (`CONTROLS_JS`), so a light
  // lookup here would misfile every shadow-rooted control as "elsewhere on
  // the page" — the exact #292 failure shape, surfacing as a fact about the
  // page. The climb crosses boundaries the way the stamp did: a ShadowRoot
  // has no parentNode, only a host.
  const tagged = deepAll('[data-aish-n]');
  const within = (el, root) => {
    for (let node = el; node; node = node.parentNode || node.host || null) {
      if (node === root) return true;
    }
    return false;
  };
  const push = (name, el) => {
    // The structured reader, not bare innerText (#372 SEE): a tile's tables
    // keep their rows, its shadow-rooted and framed text is read, and an
    // ordinary tile is byte-identical to what innerText said — see STRUCT_JS.
    const text = (structuredTextIn(el, 0, {unread: 0}, opts.mark) || '').trim();
    if (!text) return;
    // Empty when the walk runs before enumeration has tagged anything:
    // unmapped, not control-free.
    const ns = tagged.filter((c) => within(c, el))
      .map((c) => parseInt(c.getAttribute('data-aish-n'), 10))
      .filter((n) => !isNaN(n));
    tiles.push({name: name, text: text, ns: ns});
  };
  const walk = (el) => {
    for (const child of el.children) {
      if (tiles.length >= opts.max) return;
      // A script, style or template child is not page content — and worse
      // than nothing: `innerText` on a NON-RENDERED element falls back to
      // `textContent`, so a top-level `<script>` tile is its whole source.
      // Measured on lot.com: a 21k-char `__nghData__` state blob arrived as
      // an anonymous tile the flat body text never contained. The same
      // fallback fires for a hidden container, so invisible children are
      // skipped too — the flat text (body.innerText) never showed them.
      const tag = child.tagName || '';
      if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'NOSCRIPT'
          || tag === 'TEMPLATE') continue;
      if (child.checkVisibility && !child.checkVisibility()) continue;
      if (isCandidate(child)) { push(nameOf(child), child); continue; }
      // A child holding a candidate somewhere below is descended into so the
      // candidate tiles on its own; one holding none is a single anonymous
      // tile, whole.
      if (child.querySelector && child.querySelector(CANDIDATE)) {
        walk(child);
        continue;
      }
      push('', child);
    }
  };
  if (document.body) walk(document.body);
  return tiles;
}"""

# The same predicate, run on ONE element at act time. The tag outlives the
# reachability: `_settled_text` waits, the model thinks, and a menu that closes
# on scroll or on a timer leaves its entries tagged and unpressable. Asking again
# costs ~50ms and replaces a 45-second timeout with a sentence.
REACHABLE_JS = "(el) => {" + REACH_JS + "  return unreachable(el);\n}"

# The press-time half of the hover signal (#372): the LIVE revealer element
# for a hidden control, re-derived from the live page's own stylesheets —
# never remembered from enumeration, because the page may have re-rendered
# between the card and the press. Same shared constants as enumeration, for
# the reason REACH_JS is shared: two scripts answering "what reveals this"
# differently disagree about what is there.
REVEALER_ELEMENT_JS = (
    "(el) => {" + REACH_JS + REVEAL_JS + "  return hoverRevealer(el);\n}"
)

# `block: 'center'` is the sticky-header dodge — the middle of the viewport is
# the one place a pinned bar is not. It also takes a different code path from the
# CDP scroll Playwright uses internally, which is the one that has been silently
# failing to move anything.
CENTRE_JS = "(el) => { el.scrollIntoView({block: 'center', inline: 'center'}); }"

# Show more of a lazily-loaded region (#372 slice D). A modern feed does not
# have all its rows in the DOM: older messages load when the thread scrolls
# UP, more results when a list scrolls DOWN, and until then they are not text
# aish can read or controls it can press — they do not exist yet. The model
# has no pointer and no wheel, so this is the one physical gesture that
# materialises them, and like `scrollIntoView` and `focus` it changes nothing
# and needs no approval.
#
# WHICH region: the biggest thing that can actually scroll the requested way
# and is on screen — a message thread's own pane, not the whole document,
# which on an app shell does not move at all. An explicit anchor (the section
# or text the model named) picks the scrollable ancestor of THAT instead, so
# "show me older messages in the Maciej thread" scrolls the thread and not
# the sidebar. The document scroller is the floor when nothing else qualifies.
#
# Reports what it OBSERVED, never a hope: the pixels it actually moved, and
# whether the region was already at the end that way. `moved == 0` with
# `atEnd` is "there is no more this way"; `moved == 0` without it is "nothing
# here scrolls" — different facts the model needs kept apart, so it does not
# scroll a wall forever.
SCROLL_JS = "(opts) => {" + DEEP_JS + r"""
  const dir = opts.dir < 0 ? -1 : 1;
  const canScroll = (el, s) => {
    const o = s.overflowY;
    if (o !== 'auto' && o !== 'scroll') return false;
    return el.scrollHeight > el.clientHeight + 1;
  };
  const roomThisWay = (el) => (dir < 0
    ? el.scrollTop
    : el.scrollHeight - el.clientHeight - el.scrollTop);
  const onScreen = (el) => {
    const r = el.getBoundingClientRect();
    return r.width > 2 && r.height > 2
      && r.bottom > 0 && r.top < innerHeight
      && r.right > 0 && r.left < innerWidth;
  };

  // The anchored case: the scrollable ancestor of what the model named.
  const anchoredScroller = () => {
    const needle = (opts.anchor || '').toLowerCase();
    if (!needle) return null;
    let hit = null;
    for (const el of deepAll('*')) {
      const t = (el.textContent || '').toLowerCase();
      if (t.indexOf(needle) >= 0) { hit = el; break; }
    }
    for (let n = hit; n; n = n.parentElement) {
      let s; try { s = getComputedStyle(n); } catch (e) { continue; }
      if (canScroll(n, s)) return n;
    }
    return null;
  };

  // Chosen by TOTAL scrollable area, not by room in this direction: a pane
  // already at its top is still the pane, and picking it is what lets the
  // answer say "already at the top" instead of "nothing scrolls" — different
  // facts. The anchor wins when the model named one.
  let target = anchoredScroller();
  if (!target) {
    let best = null, bestSpan = 0;
    for (const el of deepAll('*')) {
      let s; try { s = getComputedStyle(el); } catch (e) { continue; }
      if (!canScroll(el, s) || !onScreen(el)) continue;
      const span = el.scrollHeight - el.clientHeight;
      if (span > bestSpan) { best = el; bestSpan = span; }
    }
    target = best;
  }
  // The document itself is the floor: an ordinary long page scrolls the
  // window, and there is no inner region to prefer.
  const docEl = document.scrollingElement || document.documentElement;
  if (!target && docEl && (docEl.scrollHeight - docEl.clientHeight) > 1) {
    target = docEl;
  }
  if (!target) return {found: false, moved: 0, atEnd: false, name: ''};

  const step = Math.max(200, Math.round((target.clientHeight || innerHeight) * 0.8));
  const before = target.scrollTop;
  target.scrollBy(0, dir * step);
  const moved = target.scrollTop - before;
  const name = (target === docEl) ? 'the page'
    : ((target.getAttribute && (target.getAttribute('aria-label')
        || target.getAttribute('id'))) || target.tagName || 'a region');
  return {
    found: true,
    moved: moved,
    atEnd: roomThisWay(target) <= 1,
    name: String(name).slice(0, 60),
  };
}"""

# Options as (label, value), read once at CHOOSE time rather than carried on
# every snapshot — see CHOICE_INLINE_MAX.
OPTIONS_JS = """(el) => Array.from(el.options || []).map(
  (o) => [(o.text || '').replace(/\\s+/g, ' ').trim(), o.value]
)"""

