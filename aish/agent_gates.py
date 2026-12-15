"""Policy gates: egress, browse/driving, mail-link, personal values, knowledge, and card verdicts.

Extracted from `agent.py` so safety fences and URL/form classifiers live in a
focused module with explicit interfaces rather than inside the 19k-line loop file.
"""

from __future__ import annotations

import urllib.parse
from typing import Any

from . import browse, provenance, recipients, skill_grants, tools, vault_writes, vocab


def _card_said(preview: str | None) -> str:
    from . import agent as _agent

    return _agent.CARD_SAID.format(preview=preview) if preview and preview.strip() else ""


def _with_feedback(base: str, comment: str, *, card_said: str | None) -> str:
    """Attach owner card comment + verbatim card reason when present."""
    from . import agent as _agent

    if not comment:
        return base
    return base + _agent.FEEDBACK_NOTE.format(comment=comment, card=_card_said(card_said))


def _shown_args(args: dict) -> str:
    shown = " ".join(", ".join(f"{k}={v!r}" for k, v in args.items()).split())
    return shown if len(shown) <= 200 else shown[:199] + "…"


def _cardless_line(name: str, args: dict, policy: str, *, ran_ok: bool) -> str:
    """Format one owner-facing line for a cardless effect."""
    from . import agent as _agent

    if policy == vault_writes.OWNER_OPTED:
        sentence = vault_writes.announce(args, ran_ok=ran_ok)
    elif policy == recipients.OWNER_ONLY:
        sentence = recipients.announce(args, ran_ok=ran_ok)
    elif policy == skill_grants.STANDING_GRANT:
        sentence = (
            f"Ran the third-party skill {args.get('skill')!r} without a card, on your "
            f"standing approval of {args.get('at')} (\"Always for this skill\"): "
            f"{args.get('ended')}. `aish skill revoke {args.get('skill')}` withdraws it."
        )
    else:
        return _generic_cardless_line(name, _shown_args(args), 1, ran_ok=ran_ok)
    return _agent.AISH_LINE + " ".join(sentence.split())


def _generic_cardless_line(name: str, first: str, count: int, *, ran_ok: bool) -> str:
    from . import agent as _agent

    what = (
        f"{name}({first})"
        if count == 1
        else f"{name} ×{count} — the first: {name}({first})"
    )
    sentence = (
        f"Ran without asking you: {what}"
        if ran_ok
        else f"Tried to run without asking you, and it did not report success: {what}"
    )
    return _agent.AISH_LINE + " ".join(sentence.split())


class _Cardless:
    """Track one task's cardless actions as owner-facing lines."""

    def __init__(self) -> None:
        self._entries: list[dict] = []

    def add(self, name: str, args: dict, policy: str, *, ran_ok: bool) -> None:
        if policy in (
            vault_writes.OWNER_OPTED,
            recipients.OWNER_ONLY,
            skill_grants.STANDING_GRANT,
        ):
            self._entries.append(
                {"line": _cardless_line(name, args, policy, ran_ok=ran_ok)}
            )
            return
        for entry in self._entries:
            if entry.get("tool") == name and entry["ran_ok"] == ran_ok:
                entry["count"] += 1
                return
        self._entries.append(
            {"tool": name, "ran_ok": ran_ok, "first": _shown_args(args), "count": 1}
        )

    def add_line(self, sentence: str) -> None:
        from . import agent as _agent

        self._entries.append({"line": _agent.AISH_LINE + " ".join(sentence.split())})

    def lines(self) -> list[str]:
        return [
            entry.get("line")
            or _generic_cardless_line(
                entry["tool"], entry["first"], entry["count"], ran_ok=entry["ran_ok"]
            )
            for entry in self._entries
        ]

    def take(self) -> list[str]:
        lines, self._entries = self.lines(), []
        return lines

    def __bool__(self) -> bool:
        return bool(self._entries)


def _tool_held(name: str, comment: str, *, card_said: str | None) -> str:
    """Format approve-with-comment result for a tool card."""
    from . import agent as _agent

    return _agent.TOOL_HELD_FOR_ADJUSTMENT.format(
        name=name, comment=comment, card=_card_said(card_said)
    )


def _call_facts(result: str, run_meta: dict | None) -> tuple[str, str]:
    """Return `(status, decision)` for one finished tool call."""
    from . import agent as _agent

    meta = getattr(result, "meta", None) or {}
    decision = str(meta.get("decision") or (run_meta or {}).get("decision") or "")
    status = meta.get("status")
    if status is None:
        if decision in _agent.REFUSED_DECISIONS:
            failed = True
        else:
            failed = result.startswith(_agent.REFUSAL_OPENINGS)
            vocab.note("agent.REFUSAL_OPENINGS", matched=failed)
        status = tools.STATUS_FAILED if failed else tools.STATUS_OK
    return str(status), decision


def _owner_comment(comment: str) -> str:
    """Scrub and cap an approval-card owner comment before recording."""
    from . import agent as _agent

    return _agent.secrets.scrub(str(comment))[: _agent.COMMENT_CHARS]


def _gate_outcome(text: str, decision: str, comment: str = "") -> tools.ToolOutcome:
    """Wrap a gate refusal/hold in a `ToolOutcome` carrying its structured verdict."""
    meta: dict[str, Any] = {
        "status": tools.STATUS_FAILED,
        "verdict_by": tools.VERDICT_GATE,
        "decision": decision,
    }
    if comment:
        meta["comment"] = comment
    return tools.ToolOutcome(text, **meta)


def _without_fragment(url: str) -> str:
    """Strip `#fragment` from http(s) URLs; return anything else unchanged."""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return url
    if parts.scheme.lower() not in ("http", "https") or "#" not in url:
        return url
    return urllib.parse.urlunsplit(parts._replace(fragment=""))


def _fetched_args(name: str, args: dict) -> dict:
    """Return call args with non-transmitted `#fragment` stripped for fetch tools."""
    from . import agent as _agent

    key = _agent.FRAGMENT_FREE_FETCHES.get(name)
    if key is None or not isinstance(args.get(key), str):
        return args
    stripped = _without_fragment(args[key])
    if stripped == args[key]:
        return args
    return {**args, key: stripped}


def outside_note(heading: str, text: str) -> str:
    """Wrap untrusted outside content with heading, banner, and disarmed markers."""
    from . import agent as _agent

    return (
        f"{_agent.AISH_NOTE}{heading}]\n"
        f"{_agent.web.UNTRUSTED_NOTE}{provenance.disarm_markers(text)}"
    )


def holds_kept_outside(messages: list[dict]) -> bool:
    """Return True if history contains a kept outside-content note."""
    from . import agent as _agent

    bare = _agent.AISH_NOTE + _agent.KEPT_OUTSIDE
    wrapped = _agent.NOTE_REMINDER.split("{note}", 1)[0] + bare
    return any(
        m.get("role") == "user" and str(m.get("content") or "").startswith((bare, wrapped))
        for m in messages
    )


def _ledger_host(host: str) -> str:
    """Normalize a host for the per-task personal-value ledger (strips `www.`)."""
    said = (host or "").lower()
    return said[4:] if said.startswith("www.") else said


def _could_carry_a_value(parts: urllib.parse.SplitResult) -> bool:
    """Return True if URL carries userinfo, path past `/`, query, or fragment."""
    return bool(
        parts.username
        or parts.password
        or parts.query
        or parts.fragment
        or parts.path.strip("/")
    )


def _exact_host(url: str) -> str:
    """Return lowercased hostname for a URL, or empty string."""
    try:
        return (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _hosts_in_text(text: str) -> set[str]:
    """Extract lowercased hostnames from owner-authored text."""
    from . import agent as _agent

    hosts: set[str] = set()
    for url_host, bare in _agent._HOST_TOKEN_RE.findall(text or ""):
        token = (url_host or bare).lower()
        token = token.rsplit("@", 1)[-1].split(":", 1)[0].strip(".")
        if token:
            hosts.add(token)
    return hosts


def _addresses_in_text(text: str) -> list[str]:
    """Extract URL-shaped tokens from text."""
    from . import agent as _agent

    return _agent._ADDRESS_TOKEN_RE.findall(text or "")


def _opaque_run(parts: urllib.parse.SplitResult) -> int:
    """Length of the longest encoder-shaped token in query/fragment/path, or 0."""
    from . import agent as _agent

    for chunk in (parts.query, parts.fragment, parts.path):
        if not chunk:
            continue
        for token in _agent._OPAQUE_TOKEN_RE.findall(urllib.parse.unquote(chunk)):
            if len(token) >= _agent.HEX_TOKEN_MIN and _agent._HEX_TOKEN_RE.match(token):
                return len(token)
            if len(token) < _agent.OPAQUE_TOKEN_MIN:
                continue
            classes = sum(
                any(test(c) for c in token)
                for test in (str.islower, str.isupper, str.isdigit)
            )
            if classes >= _agent.OPAQUE_TOKEN_CLASSES:
                return len(token)
    return 0


def _longest_path_run(parts: urllib.parse.SplitResult) -> int:
    """Length of longest alphanumeric run in decoded URL path."""
    from . import agent as _agent

    runs = _agent._OPAQUE_TOKEN_RE.findall(urllib.parse.unquote(parts.path))
    return max((len(run) for run in runs), default=0)


def _address_carries_payload(url: str) -> bool:
    """Return True if an unattended address carries payload beyond its bare host."""
    from . import agent as _agent

    try:
        parts = urllib.parse.urlsplit(url if "//" in url else f"//{url}", scheme="https")
    except ValueError:
        return True
    if parts.query or parts.fragment or parts.username or parts.password:
        return True
    if len(parts.path.strip("/")) > _agent.PLAIN_PATH_MAX:
        return True
    host = (parts.hostname or "").lower()
    return any(len(label) > _agent.HOST_LABEL_MAX for label in host.split("."))


def _forwards_elsewhere(url: str) -> bool:
    """Return True if URL carries credentials or a nested address in query/fragment."""
    try:
        parts = urllib.parse.urlsplit(url if "//" in url else f"//{url}", scheme="https")
    except ValueError:
        return True
    if parts.username or parts.password:
        return True
    composed = urllib.parse.unquote(f"{parts.query} {parts.fragment}")
    return bool(_addresses_in_text(composed))


# ------------------------------------------------------------------ egress


def egress_hosts(name: str, args: dict) -> set[str]:
    if name == "web_search":
        return _hosts_in_text(str(args.get("query", "")))
    url = str(args.get("url") or args.get("source") or "")
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return set()
    if not host or any(char.isspace() for char in host):
        return set()
    return {host}


def egress_novel_hosts(agent_obj: Any, name: str, args: dict) -> list[str] | None:
    from . import agent as _agent

    if name not in _agent.EGRESS_TOOLS:
        return None
    attended = agent_obj.origin == "user"
    if (
        attended
        and not agent_obj._tainted
        and not agent_obj._personal_outbound(name, args, agent_obj._egress_hosts(name, args))
        and not _agent.secrets.personal_unreadable()
    ):
        return None
    if name in ("read_url", "show_image", "read_pdf", "read_media", "browse"):
        url = str(args.get("url") or args.get("source") or "")
        if name in ("show_image", "read_pdf", "read_media") and not url.lower().startswith(
            ("http://", "https://")
        ):
            return None
        try:
            host = (urllib.parse.urlsplit(url).hostname or "").lower()
        except ValueError:
            host = ""
        if not host or any(char.isspace() for char in host):
            return [url.strip() or "(no url)"]
        hosts = {host}
    else:
        hosts = _hosts_in_text(str(args.get("query", "")))
        if not hosts and (
            agent_obj._personal_outbound(name, args, hosts)
            or _agent.secrets.personal_unreadable()
        ):
            return [_agent.SEARCH_ENGINE_DESTINATION]
    known = agent_obj._owner_hosts | agent_obj._approved_hosts
    novel = sorted(h for h in hosts if h not in known)
    if not attended:
        if novel:
            return novel
        return (sorted(hosts) or None) if agent_obj._carries_payload(name, args) else None
    if agent_obj._url_was_offered(str(args.get("url") or args.get("source") or "")):
        return None
    if agent_obj._mail_link_url(name, args) in agent_obj._approved_mail_links:
        return None
    if not agent_obj._carries_payload(name, args):
        return None
    if agent_obj._searching_a_vouched_site(hosts, name, args):
        return None
    return novel or sorted(hosts) or None


def searching_a_vouched_site(agent_obj: Any, hosts: set, name: str, args: dict) -> bool:
    from . import agent as _agent

    if not hosts or not agent_obj._approved_hosts:
        return False
    if not all(h in agent_obj._approved_hosts for h in hosts):
        return False
    url = str(args.get("url") or args.get("source") or "")
    if name == "web_search":
        return False
    if (
        _agent.secrets.index_unreadable()
        or _agent.secrets.contains(urllib.parse.unquote(url))
        or _agent.secrets.contains(url)
    ):
        return False
    if agent_obj._personal_in_url(url, set(hosts)) or _agent.secrets.personal_unreadable():
        return False
    return not _forwards_elsewhere(url)


def payload_finding(agent_obj: Any, name: str, args: dict) -> str:
    from . import agent as _agent

    if name in _agent.DRIVING_TOOLS:
        return agent_obj._driven_finding(name, args)
    if name == "web_search":
        if said := agent_obj._personal_outbound(name, args, agent_obj._egress_hosts(name, args)):
            return _agent.PERSONAL_IN_A_SEARCH.format(what=_agent._personal_words(said))
        if _agent.secrets.index_unreadable():
            return "could not read your stored-secret index"
        if _agent.secrets.contains(str(args.get("query", ""))):
            return "carries one of your stored secrets"
        if _agent.secrets.personal_unreadable():
            return _agent.PERSONAL_UNREADABLE_IN_A_SEARCH
        return (
            _agent.SEARCH_CARRIES
            if any(
                _address_carries_payload(addr)
                for addr in _addresses_in_text(str(args.get("query", "")))
            )
            else ""
        )
    url = str(args.get("url") or args.get("source") or "")
    if agent_obj._url_was_offered(url):
        return ""
    if agent_obj.origin != "user":
        return _agent.UNATTENDED_CARRIES if _address_carries_payload(url) else ""
    return agent_obj._value_finding(url)


def value_finding(agent_obj: Any, url: str) -> str:
    from . import agent as _agent

    try:
        parts = urllib.parse.urlsplit(url if "//" in url else f"//{url}", scheme="https")
    except ValueError:
        return _agent.UNREADABLE_ADDRESS
    host = (parts.hostname or "").lower()
    if parts.username or parts.password:
        return "has a username and password written inside it"
    carried = []
    if _agent.secrets.index_unreadable():
        carried.append("could not read your stored-secret index")
    elif _agent.secrets.contains(urllib.parse.unquote(url)) or _agent.secrets.contains(url):
        carried.append("carries one of your stored secrets")
    if said := agent_obj._personal_in_url(url, {host}):
        carried.append(_agent.PERSONAL_CARRIES.format(what=_agent._personal_words(said)))
    elif _agent.secrets.personal_unreadable() and _could_carry_a_value(parts):
        carried.append(_agent.PERSONAL_UNREADABLE_CARRIES)
    if _forwards_elsewhere(url):
        carried.append("has a second address written inside it")
    if carried:
        return ", and ".join(carried)
    if run := _opaque_run(parts):
        return f"carries a {run}-character run of random-looking text"
    for label in host.split("."):
        if len(label) > _agent.HOST_LABEL_MAX:
            return f"hides a {len(label)}-character run inside the hostname"
    if host in agent_obj._approved_hosts:
        return ""
    if (run := _longest_path_run(parts)) >= _agent.PATH_RUN_MIN:
        return (
            f"carries a {run}-character run in its path, and you have never "
            "agreed to send anything there"
        )
    carried_part = " and ".join(
        part
        for part, present in (("a query", parts.query), ("a #fragment", parts.fragment))
        if present
    )
    if carried_part:
        return f"carries {carried_part}, and you have never agreed to send anything there"
    return ""


def egress_gate(agent_obj: Any, name: str, args: dict) -> str | None:
    from . import agent as _agent

    novel = agent_obj._egress_novel_hosts(name, args)
    if novel is None:
        return None
    shown = ", ".join(novel)
    if agent_obj.approve_tool is None:
        return _gate_outcome(_agent.EGRESS_NO_APPROVER.format(host=shown), decision="blocked")
    if name == "web_search" and (
        said := agent_obj._personal_outbound(name, args, agent_obj._egress_hosts(name, args))
    ):
        preview = _agent.PERSONAL_IN_A_SEARCH.format(what=_agent._personal_words(said))
    elif name == "web_search" and _agent.secrets.personal_unreadable():
        preview = _agent.PERSONAL_UNREADABLE_IN_A_SEARCH
    elif name == "web_search":
        preview = (
            f"this turn has read {agent_obj._what_the_turn_read()}, and now wants "
            f"to put an address it composed — {shown} — into a web search"
            if agent_obj.origin == "user"
            else f"automated session wants to search for {shown} — a host "
            "not mentioned by the owner in this conversation"
        )
    elif agent_obj.origin != "user":
        preview = (
            f"automated session wants to reach {shown} — a host not "
            "mentioned by the owner in this conversation"
        )
    else:
        opening = (
            f"this turn has read {agent_obj._what_the_turn_read()}, and the "
            "address it built for"
            if agent_obj._tainted
            else "the address aish built for"
        )
        preview = (
            f"{opening} {shown} "
            f"{agent_obj._payload_finding(name, args) or _agent.NO_READABLE_HOST}"
        )
    decision = agent_obj._ask_owner(_agent.ASKED_BY_EGRESS, name, args, preview)
    if isinstance(decision, _agent.Denied):
        agent_obj._arm_stop_gate(decision.comment)
        return _gate_outcome(
            _with_feedback(_agent.EGRESS_DENIED, decision.comment, card_said=preview),
            decision="denied",
            comment=decision.comment,
        )
    if isinstance(decision, _agent.Approved):
        return _gate_outcome(
            _tool_held(name, decision.comment, card_said=preview),
            decision="held",
            comment=decision.comment,
        )
    if decision is None or decision is False:
        return _gate_outcome(_agent.EGRESS_DENIED, decision="denied")
    agent_obj._vouch_hosts([h for h in novel if h != _agent.SEARCH_ENGINE_DESTINATION])
    agent_obj._grant_personal(
        agent_obj._personal_outbound(name, args, set(novel)),
        [_agent.SEARCH_ENGINE_DESTINATION] if name == "web_search" else novel,
    )
    return None


def vouch_hosts(agent_obj: Any, hosts: list[str]) -> None:
    from . import agent as _agent

    if _agent.secrets.personal_unreadable() or _agent.secrets.index_unreadable():
        return
    agent_obj._approved_hosts.update(hosts)
    _agent.vouches.add(list(hosts))
    if agent_obj.state_log is None:
        return
    for host in hosts:
        agent_obj.state_log({"kind": "egress_vouch", "host": host})


# ------------------------------------------------------- browse / mail-link


def note_typed_values(agent_obj: Any, name: str, args: dict) -> None:
    typed = [(target, value) for target, value in browse.typed_values(name, args) if value]
    host = agent_obj._typed_at_host(name, args)
    if host and typed:
        agent_obj._typed_this_task.setdefault(host, []).extend(typed)


def typed_at_host(agent_obj: Any, name: str, args: dict) -> str:
    if name == "browse":
        url = str(args.get("url", "") or "")
    else:
        current = agent_obj._browse_view.shown
        url = current.url if current is not None else ""
    return _exact_host(url)


def driven_host(agent_obj: Any, name: str, args: dict) -> str:
    from . import agent as _agent

    control = agent_obj._submitting_control(name, args)
    if control is None:
        return ""
    return _exact_host(getattr(control, "sends_to", "")) or _agent.UNREADABLE_DESTINATION


def submitting_control(agent_obj: Any, name: str, args: dict):
    if name == "browse_act":
        action = str(args.get("action", "click") or "click")
        if action == "type":
            return agent_obj._browse_target(args) if args.get("submit") else None
        if action != "click":
            return None
        control = agent_obj._browse_target(args)
        return control if control is not None and control.submits else None
    if name == "browse_fill":
        current = agent_obj._browse_view.shown
        if current is None:
            return None
        plan = browse.plan_batch(current.controls, list(args.get("steps") or []))
        if plan.problem:
            return None
        for step in plan.steps:
            if step.do == "click" and step.control is not None and step.control.submits:
                return step.control
    return None


def values_riding_this_press(agent_obj: Any, name: str, args: dict, host: str) -> list:
    return [
        *agent_obj._typed_this_task.get(host, []),
        *agent_obj._typed_carried,
        *[(t, v) for t, v in browse.typed_values(name, args) if v],
    ]


def driven_send(
    agent_obj: Any, name: str, args: dict
) -> tuple[str, list[tuple[str, str]]]:
    from . import agent as _agent

    destination = agent_obj._driven_host(name, args)
    if not destination:
        return "", []
    carried = agent_obj._values_riding_this_press(
        name, args, agent_obj._typed_at_host(name, args)
    )
    if not carried:
        return "", []
    if _agent.secrets.index_unreadable():
        return "could not read your stored-secret index", carried
    for value in (v for _, v in carried):
        if _agent.secrets.contains(value) or _agent.secrets.contains(
            urllib.parse.unquote(value)
        ):
            return "carries one of your stored secrets", carried
    for value in (v for _, v in carried):
        if _addresses_in_text(urllib.parse.unquote(value)):
            return "has a second address written inside it", carried
    attended = agent_obj.origin == "user"
    if attended and destination in agent_obj._approved_hosts:
        return "", []
    template = _agent.DRIVEN_CARRIES if attended else _agent.DRIVEN_UNATTENDED_CARRIES
    return template.format(n=len(carried)), carried


def driven_note(carried: list[tuple[str, str]]) -> str:
    from . import agent as _agent

    return browse.form_note(
        [(target, _agent.secrets.scrub(value)) for target, value in carried],
        header=_agent.DRIVEN_NOTE_HEADER,
    )


def mail_link_url(agent_obj: Any, name: str, args: dict) -> str:
    from . import agent as _agent

    if name not in _agent.EGRESS_TOOLS and name not in _agent.BROWSE_TOOLS:
        return ""
    url = str(args.get("url") or args.get("source") or "").strip()
    return url if url in agent_obj._mail_links else ""


def mail_link_gate(agent_obj: Any, name: str, args: dict) -> str | None:
    from . import agent as _agent

    url = agent_obj._mail_link_url(name, args)
    if not url or url in agent_obj._approved_mail_links:
        return None
    if agent_obj._mail_links.get(url) == provenance.SIGN_IN:
        return _gate_outcome(_agent.MAIL_SIGN_IN_LINK.format(url=url), decision="blocked")
    if agent_obj.approve_tool is None:
        return _gate_outcome(_agent.MAIL_LINK_NO_APPROVER.format(url=url), decision="blocked")
    preview = f"{_agent.MAIL_LINK_HELD}: {url}"
    decision = agent_obj._ask_owner(_agent.ASKED_BY_MAIL_LINK, name, args, preview)
    if isinstance(decision, _agent.Denied):
        agent_obj._arm_stop_gate(decision.comment)
        return _gate_outcome(
            _with_feedback(_agent.MAIL_LINK_DENIED, decision.comment, card_said=preview),
            decision="denied",
            comment=decision.comment,
        )
    if isinstance(decision, _agent.Approved):
        return _gate_outcome(
            _tool_held(name, decision.comment, card_said=preview),
            decision="held",
            comment=decision.comment,
        )
    if decision is None or decision is False:
        return _gate_outcome(_agent.MAIL_LINK_DENIED, decision="denied")
    agent_obj._approved_mail_links.add(url)
    return None


def grant_site(agent_obj: Any, host: str) -> None:
    agent_obj._approved_sites.add(host)
    if agent_obj.state_log is not None:
        agent_obj.state_log({"kind": "site_grant", "host": host})


def site_granted(agent_obj: Any, host: str) -> bool:
    if not host:
        return False
    return any(
        host == granted or host.endswith("." + granted)
        for granted in agent_obj._approved_sites
    )


def browse_host(agent_obj: Any, name: str, args: dict) -> str:
    from . import agent as _agent

    if name == "browse":
        return _agent.browser.host_of(str(args.get("url", "")))
    current = agent_obj._browse_view.shown
    return _agent.browser.host_of(current.url) if current is not None else ""


def never_typed(agent_obj: Any, name: str, args: dict, host: str) -> str | None:
    from . import agent as _agent

    for said, value in browse.typed_values(name, args):
        if refused := browse.refuses_to_type(value):
            return _gate_outcome(
                _agent.NEVER_TYPED[refused].format(n=repr(said), host=host or "the site"),
                decision="blocked",
            )
    return None


def personal_pending(agent_obj: Any, name: str, args: dict, host: str) -> list[str]:
    from . import agent as _agent

    key = _ledger_host(host)
    riding = agent_obj._values_riding_this_press(
        name, args, agent_obj._typed_at_host(name, args)
    )
    typed = [value for _, value in riding]
    found: list[str] = []
    for said in [
        *(
            found_in
            for haystack in [*typed, "".join(typed)]
            for found_in in _agent.secrets.personal_matches(haystack)
        ),
        *_agent.secrets.personal_tiled(typed),
    ]:
        if said not in found and (said, key) not in agent_obj._personal_granted:
            found.append(said)
    return found


def personal_in_url(agent_obj: Any, url: str, hosts: set[str]) -> list[str]:
    from . import agent as _agent

    wanted = {_ledger_host(h) for h in hosts} or {""}
    found: list[str] = []
    for text in (url, urllib.parse.unquote(url)):
        for said in _agent.secrets.personal_matches(text):
            if said in found:
                continue
            if not all((said, host) in agent_obj._personal_granted for host in wanted):
                found.append(said)
    return found


def personal_outbound(agent_obj: Any, name: str, args: dict, hosts: set[str]) -> list[str]:
    from . import agent as _agent

    if name == "web_search":
        wanted = {_agent.SEARCH_ENGINE_DESTINATION}
        return [
            said
            for said in _agent.secrets.personal_matches(str(args.get("query", "") or ""))
            if not all((said, host) in agent_obj._personal_granted for host in wanted)
        ]
    return agent_obj._personal_in_url(str(args.get("url") or args.get("source") or ""), hosts)


def grant_personal(agent_obj: Any, classes: list[str], hosts: list[str]) -> None:
    for said in classes:
        for host in hosts:
            if key := _ledger_host(host):
                agent_obj._personal_granted.add((said, key))


def personal_refused(agent_obj: Any, name: str, args: dict, host: str) -> str | None:
    from . import agent as _agent

    if (unreadable := _agent.secrets.personal_unreadable()) and any(
        value for _, value in browse.typed_values(name, args)
    ):
        return _gate_outcome(
            _agent.PERSONAL_INDEX_UNREADABLE
            if _agent.secrets.INDEX_UNREADABLE in unreadable
            else _agent.PERSONAL_UNREADABLE.format(
                what=_agent._personal_words(sorted(unreadable))
            ),
            decision="blocked",
        )
    classes = agent_obj._personal_pending(name, args, host)
    if not classes:
        return None
    what = _agent._personal_words(classes)
    if not host:
        return _gate_outcome(_agent.PERSONAL_NO_HOST.format(what=what), decision="blocked")
    if agent_obj.origin != "user":
        return _gate_outcome(
            _agent.PERSONAL_UNATTENDED.format(what=what, host=host), decision="blocked"
        )
    return None


def irreversible_step(agent_obj: Any, plan: browse.Batch, host: str) -> str | None:
    from . import agent as _agent

    for step in plan.steps:
        said = step.control.address if step.control is not None else step.target
        if claimed := browse.irreversible(said):
            return _gate_outcome(
                _agent.BROWSE_IRREVERSIBLE.format(
                    what=browse.IRREVERSIBLE[claimed],
                    n=repr(said),
                    host=host or "the site",
                ),
                decision="blocked",
            )
    return None


def commits_here(agent_obj: Any, control: Any, args: dict, host: str) -> str | None:
    from . import agent as _agent

    asked = str(args.get("target") if args.get("target") is not None else "")
    said = (control.name or control.address) if control is not None else asked
    claimed = browse.commits(said, navigates=bool(control is not None and control.navigates))
    if not claimed:
        return None
    return _gate_outcome(
        _agent.BROWSE_COMMITS.format(
            what=browse.COMMITS[claimed],
            n=repr(control.address if control is not None else asked),
            host=host or "the site",
        ),
        decision="blocked",
    )


def committing_step(agent_obj: Any, plan: browse.Batch, host: str) -> str | None:
    for step in plan.steps:
        refusal = agent_obj._commits_here(step.control, {"target": step.target}, host)
        if refusal is not None:
            return refusal
    return None


def browse_gate(agent_obj: Any, name: str, args: dict) -> str | None:
    from . import agent as _agent

    if name not in _agent.BROWSE_TOOLS:
        return None
    host = agent_obj._browse_host(name, args)
    refusal = agent_obj._never_typed(name, args, host)
    if refusal is not None:
        return refusal
    refusal = agent_obj._personal_refused(name, args, host)
    if refusal is not None:
        return refusal
    pausing = name == "browse_act" and str(args.get("action", "")) == "pause"
    reading = name == "browse" or (
        name == "browse_act" and str(args.get("action", "")) in ("read", "sections")
    )
    if name == "browse_fill":
        return agent_obj._browse_batch_gate(args, host)
    if name == "browse_act" and not reading and not pausing:
        current = agent_obj._browse_view.shown
        if current is None:
            return _gate_outcome(_agent.BROWSE_NO_PAGE, decision="blocked")
        control = agent_obj._browse_target(args)
        if control is not None and control.kind == browse.PASSWORD:
            return _gate_outcome(
                _agent.BROWSE_NO_PASSWORDS.format(
                    n=repr(control.address), host=host or "the site"
                ),
                decision="blocked",
            )
        if control is not None and (
            claimed := browse.irreversible(control.address or control.name)
        ):
            return _gate_outcome(
                _agent.BROWSE_IRREVERSIBLE.format(
                    what=browse.IRREVERSIBLE[claimed],
                    n=repr(control.address),
                    host=host or "the site",
                ),
                decision="blocked",
            )
        if refusal := agent_obj._commits_here(control, args, host):
            return refusal
    if name == "browse_act" and (reading or pausing) and agent_obj._browse_view.shown is None:
        return _gate_outcome(_agent.BROWSE_NO_PAGE, decision="blocked")
    if not host or reading or pausing:
        return None
    if agent_obj.approve_tool is None:
        return _gate_outcome(_agent.BROWSE_NO_APPROVER.format(host=host), decision="blocked")
    control = agent_obj._browse_target(args) if name == "browse_act" else None
    own = control is not None and agent_obj._needs_its_own_card(control)
    due = agent_obj._grant_is_due(
        own or agent_obj._press_changes_something(name, args, control)
    )
    if control is None or not (own or (due and not agent_obj._site_granted(host))):
        return agent_obj._press_card(name, args, host, grant_due=due)
    what = f"{args.get('action', 'click')} {control.kind} {control.address!r}"
    if said := control.row_note():
        what += f" ({said})"
    what += f" on {host}"
    if held := agent_obj._form_note(control):
        what += f"\n{held}"
    return agent_obj._press_card(name, args, host, what, grant_due=due)


def press_changes_something(agent_obj: Any, name: str, args: dict, control: Any) -> bool:
    if control is not None and control.mutating:
        return True
    if name != "browse_act" or not args.get("submit"):
        return False
    if str(args.get("action", "click") or "click") != "type":
        return False
    shown = agent_obj._browse_view.shown
    if shown is None or control is None:
        return True
    form = getattr(control, "form", "")
    if not form:
        return True
    sends = [o for o in shown.controls if o.submits and o.form == form]
    return not sends or any(o.mutating for o in sends)


def press_card(
    agent_obj: Any,
    name: str,
    args: dict,
    host: str,
    what: str = "",
    *,
    grant_due: bool = True,
) -> str | None:
    from . import agent as _agent

    granted = agent_obj._site_granted(host)
    sending, sent_values = agent_obj._driven_send(name, args)
    send_host = agent_obj._driven_host(name, args)
    asking = not granted and grant_due
    typing = agent_obj._personal_pending(name, args, host)
    if not asking and not what and not sending and not typing:
        return None
    clauses = [what] if what else []
    if asking:
        clauses.append(
            _agent.SITE_GRANT_RIDER.format(host=host)
            if clauses
            else _agent.SITE_GRANT.format(host=host)
        )
    if sending:
        clauses.append(
            (_agent.SEND_GRANT_RIDER if clauses else _agent.SEND_GRANT).format(
                host=send_host, finding=sending
            )
        )
        if note := agent_obj._driven_note(sent_values):
            clauses.append(note)
    if typing:
        clauses.append(
            (_agent.PERSONAL_GRANT_RIDER if clauses else _agent.PERSONAL_GRANT).format(
                what=_agent._personal_words(typing), host=host
            )
        )
    preview = clauses[0]
    for clause in clauses[1:]:
        preview += ("\n" if "\n" in preview or "\n" in clause else " — ") + clause
    if what and asking:
        denial = _agent.BROWSE_ACTION_AND_SITE_DENIED.format(what=what, host=host)
    elif what:
        denial = _agent.BROWSE_ACTION_DENIED.format(what=what)
    elif asking:
        denial = _agent.BROWSE_DENIED.format(host=host)
    else:
        denial = ""
    if sending:
        denial = (denial + " " if denial else "") + _agent.SEND_DENIED.format(host=send_host)
    if typing:
        denial = (denial + " " if denial else "") + _agent.PERSONAL_DENIED.format(
            what=_agent._personal_words(typing)
        )
    refusal = agent_obj._browse_approval(name, args, preview, denial)
    if refusal is not None:
        return refusal
    if asking:
        agent_obj._grant_site(host)
    if sending:
        agent_obj._vouch_hosts(
            [] if send_host == _agent.UNREADABLE_DESTINATION else [send_host]
        )
    if typing:
        agent_obj._grant_personal(typing, [host])
    return None


def form_note(agent_obj: Any, control: Any) -> str:
    from . import agent as _agent

    if not getattr(control, "form", ""):
        return ""
    live = _agent.browser.browse_fields(key=agent_obj._browse_view.key)
    if live:
        fresh = browse.resolve(live, control.address).control
        if fresh is not None:
            return browse.form_note(browse.form_values(live, fresh))
    shown = agent_obj._browse_view.shown
    if shown is None:
        return ""
    note = browse.form_note(browse.form_values(shown.controls, control))
    return note and note.replace(
        "this form currently holds:",
        "this form held, when aish last looked (it could not re-read it now):",
    )


def needs_its_own_card(agent_obj: Any, control: Any) -> bool:
    if control.worded:
        return True
    if (
        browse.shows_or_hides(
            browse.discloses(control.declares),
            submits=control.submits,
            in_modal=control.in_modal,
        )
        and browse.matched_words(control.name)
        and agent_obj._browse_view.commit_evidence()
    ):
        return True
    if not control.mutating:
        return False
    return bool(agent_obj._browse_view.commit_evidence())


def browse_batch_gate(agent_obj: Any, args: dict, host: str) -> str | None:
    from . import agent as _agent

    current = agent_obj._browse_view.shown
    if current is None:
        return _gate_outcome(_agent.BROWSE_NO_PAGE, decision="blocked")
    plan = browse.plan_batch(current.controls, list(args.get("steps") or []))
    if plan.problem:
        return _gate_outcome(f"NOT EXECUTED: {plan.problem}", decision="blocked")
    if refusal := agent_obj._irreversible_step(plan, host):
        return refusal
    if refusal := agent_obj._committing_step(plan, host):
        return refusal
    if not host:
        return None
    if agent_obj.approve_tool is None:
        return _gate_outcome(_agent.BROWSE_NO_APPROVER.format(host=host), decision="blocked")
    own = any(
        step.control is not None and agent_obj._needs_its_own_card(step.control)
        for step in plan.steps
    )
    due = agent_obj._grant_is_due(own or browse.batch_is_mutating(plan))
    if not own and not (due and not agent_obj._site_granted(host)):
        return agent_obj._press_card("browse_fill", args, host, grant_due=due)
    what = plan.card(host)
    committing = next(
        (
            step.control
            for step in reversed(plan.steps)
            if step.control is not None and step.control.mutating
        ),
        None,
    )
    if committing is not None and (held := agent_obj._form_note(committing)):
        what += f"\n{held}"
    if (
        what in agent_obj._approved_batches
        and agent_obj._site_granted(host)
        and not agent_obj._driven_finding("browse_fill", args)
        and not agent_obj._personal_pending("browse_fill", args, host)
    ):
        return None
    refusal = agent_obj._press_card("browse_fill", args, host, what, grant_due=due)
    if refusal is None:
        agent_obj._approved_batches.add(what)
    return refusal


def browse_target(agent_obj: Any, args: dict):
    current = agent_obj._browse_view.shown
    if current is None:
        return None
    return browse.resolve_ref_or_name(
        current.controls,
        getattr(current, "revealable", None),
        args.get("target"),
        getattr(agent_obj._browse_view, "refs", None),
    ).control


def browse_approval(agent_obj: Any, name: str, args: dict, preview: str, denial: str) -> str | None:
    from . import agent as _agent

    gate = _agent.ASKED_BY_BATCH if name == "browse_fill" else _agent.ASKED_BY_PRESS
    decision = agent_obj._ask_owner(gate, name, args, preview)
    if isinstance(decision, _agent.Denied):
        agent_obj._arm_stop_gate(decision.comment)
        return _gate_outcome(
            _with_feedback(denial, decision.comment, card_said=preview),
            decision="denied",
            comment=decision.comment,
        )
    if isinstance(decision, _agent.Approved):
        return _gate_outcome(
            _tool_held(name, decision.comment, card_said=preview),
            decision="held",
            comment=decision.comment,
        )
    if decision is None or decision is False:
        return _gate_outcome(denial, decision="denied")
    return None


def knowledge_gate(agent_obj: Any, name: str, args: dict) -> str | None:
    from . import agent as _agent

    tainted_attended = agent_obj.origin == "user" and agent_obj._tainted
    if (agent_obj.origin == "user" and not agent_obj._tainted) or (
        name not in _agent.KNOWLEDGE_WRITE_TOOLS
    ):
        return None
    slug = str(args.get("name", "") or "").strip() or "(unnamed)"
    if agent_obj.approve_tool is None:
        return _gate_outcome(_agent.REMEMBER_NO_APPROVER, decision="blocked")
    what = "save the memory" if name == "remember" else "delete the memory"
    who = (
        f"this turn has read {agent_obj._what_the_turn_read()}, and now wants to"
        if tainted_attended
        else f"automated session ({agent_obj.origin}) wants to"
    )
    preview = (
        f"{who} {what} {slug} — a memory persists into every future "
        "session and is retrieved automatically"
    )
    decision = agent_obj._ask_owner(_agent.ASKED_BY_KNOWLEDGE, name, args, preview)
    if isinstance(decision, _agent.Denied):
        agent_obj._arm_stop_gate(decision.comment)
        return _gate_outcome(
            _with_feedback(_agent.REMEMBER_DENIED, decision.comment, card_said=preview),
            decision="denied",
            comment=decision.comment,
        )
    if isinstance(decision, _agent.Approved):
        return _gate_outcome(
            _tool_held(name, decision.comment, card_said=preview),
            decision="held",
            comment=decision.comment,
        )
    if decision is None or decision is False:
        return _gate_outcome(_agent.REMEMBER_DENIED, decision="denied")
    return None
