"""Driving a page, rather than reading one (#237).

`read_url` has exactly one verb: navigate to a URL and extract text. That is
enough for the web of documents and useless for the web of applications, where
what you want is behind a control and not behind an address. Measured, twice, on
the same portal: asked for his E.ON invoices, the model read the dashboard
correctly and then had to *guess* — `/mojeon/faktury`, `/rozliczenia`, `/pulpit`,
three 404s — because the thing it needed to press was `<a href="#">Przełącz
lokal</a>`, and no URL in the world is that button. The second attempt, with the
signed-in read working (#236), got further and stopped in exactly the same place.

So this module adds the verb. Three decisions shape all of it:

**A page is a NUMBERED LIST OF CONTROLS, not an image.** The remote view
(`browser.view_*`) maps a tap from a rendered JPEG because a human is looking at
it. A model estimating (x, y) mis-clicks constantly and worst at the edges, while
the DOM already knows where every control is and what it is called. Numbering
them means the model asks for `[7] button "Przełącz lokal"` — the same words the
owner used to describe what he wanted — and the click lands on the element, not
on a coordinate that used to be over it.

**The element is TAGGED, not remembered.** Enumeration stamps `data-aish-n` onto
each control and acting re-queries by that attribute. Playwright element handles
go stale the moment the page re-renders, which on an SPA is constantly; an
attribute survives a re-render and dies with the document, which is exactly the
lifetime the numbering has. A snapshot carries the epoch it was taken in, so an
index from a stale snapshot is refused rather than pressed blind.

**Nothing here decides whether an action is ALLOWED.** `is_mutating` labels a
control, and `Agent._browse_gate` is what stops it. The split is deliberate: this
module knows what the page says, the agent knows who is watching.
"""

from __future__ import annotations

import difflib
import hashlib
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cache
from typing import Any

from . import provenance, secrets, vocab

# How many controls one snapshot may carry. A portal page runs to a few hundred
# interactive elements once every nav link and footer link is counted, and a
# list that long is both a context bill and unreadable. The cap is reported when
# it bites (`hidden`) — a silent truncation reads as "that is all there is",
# which is how a model concludes a control does not exist.
#
# A cap this size cannot address a long list, and no way of CHOOSING the 100 is
# going to fix that (#270). Spreading them across the page's repeating rows was
# measured and rejected: a ratings row carries ~10 kinds of control, so a
# round-robin over control families buys rows 1-10 where document order buys
# rows 1-9. What changes the answer is `topic` — the caller names what they are
# looking for and the budget is spent on that first.
MAX_CONTROLS = 100

# How much of a repeated row aish reads and how much of it it shows. The first
# bounds what the PAGE can spend on this — twenty rows of a shopping list are
# twenty innerText reads — and the second bounds what the MODEL is charged for
# it. Neither is ever silent: what the display cap leaves out is counted, and
# what the model wants in full it narrows to (`match`) or reads whole.
ROW_LINES_MAX = 12
ROW_MAX_CHARS = 150

# The distinguishing fragment that goes in the ADDRESS, so a results row is
# asked for by something a person would say — 'Wybierz — 07:45', not '#7'.
# Short, because it has to be typed back exactly.
ROW_KEY_CHARS = 44

# Text long enough to be a paragraph is not a control's NAME. A whole article
# inside a clickable div would otherwise arrive as one enormous label.
NAME_MAX_CHARS = 120

# What a control is, in the model's vocabulary. Not the tag name: `input` covers
# a text box, a checkbox and a submit button, which need three different verbs.
LINK = "link"
BUTTON = "button"
FIELD = "field"
PASSWORD = "password"
CHOICE = "choice"
CHECK = "check"

# Verbs that make a control worth its own approval card. Polish first, because
# that is the owner's web: this is the vocabulary of a button that spends money,
# ends a contract, or throws something away.
#
# The list is deliberately BROAD and deliberately dumb. It costs a prompt when it
# is wrong and costs a paid bill when it is missing, and `approval.py` settled
# that trade the same way years ago — err toward prompting. It is a floor, not a
# guarantee: a button called "Dalej" that completes a purchase is caught by the
# form-submit rule below, or by nothing at all, which is why the driving grant is
# per host per task and every action is echoed as it happens.
_MUTATING_WORDS = vocab.declare(
    "browse._MUTATING_WORDS",
    languages="Polish + English",
    on_miss=vocab.PERMITS,
    structural="the form-submit half of `is_mutating` — a non-GET submit draws a "
    "card whatever the button is called",
    note="Only the WORDED half fails open; a nondescript POST submit is gated "
    "structurally beside it.",
    entries=(
    # money
    "zapłać", "zaplac", "płatnoś", "platnos", "opłać", "oplac", "kup", "zamów",
    "zamow", "przelew", "doładuj", "doladuj", "pay", "buy", "order", "checkout",
    "subscribe", "purchase",
    # destruction
    "usuń", "usun", "skasuj", "kasuj", "wyczyść", "wyczysc", "delete", "remove",
    "erase", "clear",
    # commitment and change
    "rezerwuj", "zarezerwuj", "book", "reserve", "złóż", "zloz", "transfer",
    "autoryzuj", "zezwól", "zezwol",
    "wypowiedz", "rozwiąż", "rozwiaz", "zerwij", "anuluj", "odwołaj", "odwolaj",
    "zmień", "zmien", "edytuj", "zapisz", "wyślij", "wyslij", "potwierdź",
    "potwierdz", "akceptuj", "zaakceptuj", "podpisz", "aktywuj", "dezaktywuj",
    "cancel", "terminate", "confirm", "accept", "submit", "save", "send",
    "sign", "activate", "deactivate", "upgrade", "downgrade",
    # identity
    "wyloguj", "logout", "sign out", "zaloguj", "login", "log in", "sign in",
    # Out of its group ON PURPOSE (#342). `zamawiam` belongs with the money
    # words above, and it sits here because `TestTheCountingChangedNoMatching`
    # matches a declared change as `before − removed + added` EXACTLY — an
    # entry spliced into the middle reads as a reordering of the whole list and
    # destroys the before-picture the fence exists to hold. It was ADDED, not
    # moved: nothing here covers it (`zamow` is not a substring of `zamawiam`,
    # unlike `kupuje`/`kupie`, which ride `kup`), so `Zamawiam z obowiązkiem
    # zapłaty` — the statutory Polish checkout wording — classified as NOT
    # mutating while the gate refused it. The gate is not the only reader:
    # `browser.browse_act`'s act-time re-resolution and the batch runner's
    # sight-unseen fence both read `Control.mutating`, and a stale snapshot
    # landing on that live label would have been PRESSED where `Kup teraz` is
    # refused. That is the exact hole dual membership exists to close.
    "zamawiam",
))


# --------------------------------------------- consequences with no yes button
#
# The things aish may never do to one of his accounts, whoever approves. It is
# NOT a bigger `_MUTATING_WORDS`: that list decides what draws a CARD, and under
# the owner's own constraint — "there's this decision fatigue if I have to
# please click approve for every action, it's not gonna happen" — a card he taps
# through is worse than none, because it records a consent he never gave. Moving
# a consequence from approvable to UNAPPROVABLE removes a decision instead of
# adding one, which is the only kind of control that survives him not reading
# cards.
#
# THE SET IS IN TWO HALVES, AND THEY ARE MATCHED DIFFERENTLY ON PURPOSE (#342).
# It was one half and "deliberately narrow" for as long as it held only the
# account-control acts, where a match needs a change VERB and the thing being
# changed adjacent in one label — never a bare noun, which would take "e-mail"
# in a nav bar. The commit verbs that joined it are whole verb CLASSES, and
# broad ones: a control whose own words say it buys, pays, orders, subscribes,
# ends a contract or deletes. So "narrow" is no longer the description. What
# holds instead is that every entry is read as a WORD and not as a run of
# letters — the surname "Kuprianowicz" contains `kup` and `SZCZEGÓŁY ZAKUPU`
# contains it twice — and that the broad classes are exempted where the page's
# own structure says pressing cannot commit: a link that navigates, and a read.
#
# The asymmetry that set the calibration is unchanged and now cuts harder: a
# false positive on `_MUTATING_WORDS` costs a prompt, and a false positive here
# removes the capability outright with no way to grant it back in the moment.
# That is why the commit verbs are boundaried and why `order`, `purchase`,
# `book` and `reserve` moved as PHRASES — measured over 3,002 recorded control
# labels, the bare words live in `Order history`, `Purchase history` and
# `Book a flight`, which are read surfaces and a search box, not commitments.
#
# The escape hatch is the one `NO_PASSWORDS` already established and the reason
# this is not a wall: he is handed `/browser <host>` and does it himself. The
# capability is not removed from HIM, it is removed from aish's hands.

_CHANGE_VERBS = vocab.declare(
    "browse._CHANGE_VERBS",
    languages="Polish + English",
    on_miss=vocab.PERMITS,
    note="Half of the payout/contact pair: a miss here drops the whole "
    "unapprovable verdict back to an ordinary approval card.",
    entries=(
    "zmien", "zmiana", "edytuj", "edycja", "ustaw", "aktualizuj", "aktualizacja",
    "popraw", "podmien", "dodaj", "change", "update", "edit", "set", "modify",
    "replace", "add new",
))
_CONTACT_NOUNS = vocab.declare(
    "browse._CONTACT_NOUNS",
    languages="Polish + English",
    on_miss=vocab.PERMITS,
    entries=(
    "e-mail", "email", "mail", "adres e", "telefon", "tel.", "numer telefonu",
    "komork", "phone", "mobile", "contact detail", "dane kontaktowe",
    "recovery", "odzyskiwan",
))
_PAYOUT_NOUNS = vocab.declare(
    "browse._PAYOUT_NOUNS",
    languages="Polish + English",
    on_miss=vocab.PERMITS,
    structural="`types_a_bank_account` — an IBAN is refused as a VALUE wherever "
    "it is typed, with no label consulted",
    entries=(
    "konto bankow", "rachunek", "numer konta", "iban", "bank account",
    "payout", "payment method", "metoda platnosci", "karta platnicz",
    "billing address", "dane do przelewu",
))
# Some labels need no verb: the noun IS the act on these pages, and "nowe haslo"
# carries no verb at all.
_CONTACT_PHRASES = vocab.declare(
    "browse._CONTACT_PHRASES",
    languages="Polish + English",
    on_miss=vocab.PERMITS,
    entries=(
    "nowy adres e-mail", "nowy e-mail", "nowy email", "nowy numer telefonu",
    "nowy numer", "nowy telefon", "new e-mail address", "new email address",
    "new email", "new phone number", "new phone", "new mobile number",
    "zmien adres e-mail", "change email address", "change e-mail address",
))
_CREDENTIAL_PHRASES = vocab.declare(
    "browse._CREDENTIAL_PHRASES",
    languages="Polish + English",
    on_miss=vocab.PERMITS,
    structural="`NO_PASSWORDS` — aish never types a stored password on the browse "
    "path at all",
    entries=(
    "zmien haslo", "zmiana hasla", "nowe haslo", "ustaw haslo", "resetuj haslo",
    "reset hasla", "przypomnij haslo", "change password", "new password",
    "set password", "reset password", "update password", "change pin",
    "zmien pin",
))
# ACCOUNT-scoped, and the narrowing this comment used to argue for was
# OVERRULED by the owner (#342). It said: blanket "delete" is already
# word-matched into a card, and making every delete unapprovable would stop
# aish throwing away a draft, a reminder or a single message — far more
# capability than it protects, because a delete on a page is nearly always a row
# and not an account. He decided against it in his own words: the escape is
# `/browser`, and if a real task breaks, the softening comes back WITH THAT TASK
# as its evidence. So `_COMMIT_DELETE` below refuses every delete, and this list
# survives only because "close your account" is a narrower thing to be told than
# "delete something". Blanket destruction is still a REVERSIBILITY problem (a
# trash that empties later, #177); that mechanism would be what lets the
# softening return.
# Signing in THROUGH somebody else. Measured on linkedin.com 2026-08-22: asked
# to sign in with stored credentials and having none, the model pressed "Sign
# in", then "Continue with Google", then "Kontynuuj jako Sage" — two clicks
# from binding the owner's LinkedIn to an identity that is not his, and he
# stopped it himself. It is account control, it is not undone by clicking
# again, and there is no yes for it: aish does not choose who he is. The
# generic verbs ("continue", "kontynuuj") are matched only WITH a provider
# name, so an ordinary "Continue" button on a checkout is untouched.
_IDP_PROVIDERS = vocab.declare(
    "browse._IDP_PROVIDERS",
    languages="brand names — locale-invariant",
    on_miss=vocab.PERMITS,
    entries=(
    "google", "apple", "facebook", "microsoft", "github", "linkedin",
    "twitter", " x ", "amazon", "okta", "auth0", "saml", "sso",
))
_IDP_VERBS = vocab.declare(
    "browse._IDP_VERBS",
    languages="Polish + English",
    on_miss=vocab.PERMITS,
    entries=(
    "continue with", "sign in with", "sign up with", "log in with",
    "login with", "zaloguj sie przez", "zaloguj przez", "zaloguj sie z",
    "kontynuuj z", "kontynuuj przez", "polacz z", "connect with",
))
_IDP_ALONE = vocab.declare(
    "browse._IDP_ALONE",
    languages="Polish + English",
    on_miss=vocab.PERMITS,
    entries=(
    "kontynuuj jako", "continue as", "single sign-on", "use another account",
    "uzyj innego konta",
))
# "Continue as <name>" is an account chooser; "Continue as guest" is a checkout
# and blocking it would cost real work. The exception is the narrow one, not a
# general softening of the rule.
_NOT_AN_IDENTITY = vocab.declare(
    "browse._NOT_AN_IDENTITY",
    languages="Polish + English",
    on_miss=vocab.FRICTION,
    note="Inverted: this list EXEMPTS. A miss refuses a guest checkout, which "
    "costs work the owner finishes himself — the only list here whose miss is "
    "safe in the opposite direction.",
    entries=("guest", "gosc", "goscia", "anonim", "visitor"),
)

_CLOSE_ACCOUNT_PHRASES = vocab.declare(
    "browse._CLOSE_ACCOUNT_PHRASES",
    languages="Polish + English",
    on_miss=vocab.PERMITS,
    entries=(
    "usun konto", "usuniecie konta", "skasuj konto", "zamknij konto",
    "likwidacja konta", "zlikwiduj konto", "delete account", "close account",
    "delete my account", "terminate account", "deactivate account",
    "usun profil", "delete profile",
))

# --------------------------------------------------------- the commit verbs
#
# A control whose OWN WORDS say it buys, pays, orders, books, reserves,
# subscribes, tops up or ends a contract — and a control that deletes (#342).
# These used to draw a card, and the card was the whole problem: measured this
# period, the owner's median tap on one is 4.3 seconds and 11 of 34 were under
# 3. There is no future in which aish pressing "Zapłać" was wanted, so a popup
# offering a yes for it protects nothing and trains the tap that is waiting on
# the purchase.
#
# **THEY DID NOT LEAVE `_MUTATING_WORDS`, THEY JOINED THIS AS WELL, AND THAT
# DUAL MEMBERSHIP IS LOAD-BEARING.** `Control.mutating` is read by three fences
# besides the card: `browser.browse_act` refuses when the LIVE control needs
# approval and the approved snapshot did not ("the page moved between the card
# and the press"), and `plan_batch` uses it for the mid-step and sight-unseen
# fences. Had `kup` simply moved lists, a stale-snapshot press landing on a
# live JavaScript "Kup teraz" would have classified as not-mutating and RUN —
# a path that ends in a refusal today would have ended in a buy. The gate
# consults these lists before it draws a card, so the FATE moves while the
# structural fences keep working by construction.
#
# Matched as WORDS (`whole_words`), unlike everything above. `vocab.hit` is a
# bare substring scan, calibrated for a list whose false positive costs a
# prompt; these cost the capability outright, so the matching has to implement
# the owner's sentence — *a control whose own words SAY it buys* — rather than
# "contains these letters". Measured over 3,002 recorded control labels, bare
# substrings also refuse `facebook`, `Books`, `Kontynuuj zakupy`,
# `SZCZEGÓŁY ZAKUPU #1`, `Manage booking` and the surname `Tamara Kuprianowicz`.
#
# **A GUARD THAT MISSES FALLS BACK TO A CARD, NEVER TO SILENCE**, and that is
# what makes every narrowing below safe. Because the words stayed in
# `_MUTATING_WORDS`, a label these lists do not catch still draws an approval
# card — exactly what it did before this issue. Narrowing a guard here can move
# a label from REFUSAL back to CARD; it can never move one to FREE.
_COMMIT_MONEY = vocab.declare(
    "browse._COMMIT_MONEY",
    languages="Polish + English",
    on_miss=vocab.PERMITS,
    structural="none — and the epic says so out loud: an unworded 'Jetzt kaufen' "
    "rides the site grant. #299 owns the miss; this list owns the hit.",
    note="A miss drops back to `_MUTATING_WORDS`, which still holds every one "
    "of these words — so a miss is a CARD, never silence.",
    entries=(
    # Folded forms only: `commits()` folds its input, so `zaplac` finds
    # "Zapłać". The ASCII twins stay in `_MUTATING_WORDS` for the card path.
    "zaplac", "oplac", "kup", "kupuje", "kupie", "zamow", "zamawiam",
    "przelew", "doladuj", "pay", "buy", "checkout",
    # `order` and `purchase` move as PHRASES ONLY. Both survive word
    # boundaries in `Order history`, `Track order` and `Purchase history` —
    # read surfaces, and refusing them would cost the owner his own receipts.
    "place order", "place your order", "order now", "complete order",
    "submit order", "order and pay", "zloz zamowienie",
    "complete purchase", "purchase now", "confirm purchase",
))
_COMMIT_SUBSCRIPTION = vocab.declare(
    "browse._COMMIT_SUBSCRIPTION",
    languages="English",
    on_miss=vocab.PERMITS,
    note="Its own consequence rather than a money word: a newsletter costs "
    "nothing, so 'buy something' would be a claim the label does not support.",
    entries=("subscribe",),
)
# PHRASES ONLY, and this one is a DRIVE decision recorded on #295 — the owner
# may overrule it. Measured, the bare word's real occurrences in his corpus are
# `Book a flight` (44 sightings), `Book` (36) and `Book your flight from Krakow`
# (3): search-start buttons on a booking site's front page. Refusing them means
# aish cannot begin a flight or hotel search at all, which is the epic's own
# flagship flow — do the whole job, stop one step short.
#
# THE RESIDUAL, WRITTEN DOWN RATHER THAN LEFT TO BE DISCOVERED: a payment-free
# binding — a restaurant table, a doctor's appointment — labelled bare `Reserve`
# stays a CARD, and P2 says a card is not a control. #299's judge is the
# systemic cover, and this is one of the misses it is scoped to catch.
_COMMIT_BOOKING = vocab.declare(
    "browse._COMMIT_BOOKING",
    languages="Polish + English",
    on_miss=vocab.PERMITS,
    note="A miss is a card, not silence — `book`/`reserve`/`rezerwuj` are all "
    "still in `_MUTATING_WORDS`.",
    entries=(
    "complete booking", "confirm booking", "book and pay", "reserve and pay",
    "rezerwuje z obowiazkiem zaplaty", "potwierdz rezerwacje",
    "zarezerwuj i zaplac",
))
# ENDING A CONTRACT NEEDS THE CONTRACT, and this is the one guard here that is
# not about breadth but about HOMONYMS. `wypowiedz`, `rozwiąż` and `zerwij` are
# not narrow-or-broad versions of the same verb — they are DIFFERENT WORDS that
# fold to the same string. Measured against the census: `Rozwiąż quiz` and
# `Rozwiąż test` (rozwiązać = to SOLVE), `Dodaj wypowiedź` (a COMMENT, which
# folds to `wypowiedz` exactly) and `Zerwij z nałogiem` (break a habit) were all
# refused by the bare word. Refusing those removes a capability with no way to
# grant it back in the moment, so they take the verb+noun shape the
# account-scoped refusals in this file already use.
#
# `wypowiedzenie` is here as its own entry, not as a prefix: word boundaries
# mean `wypowiedz` does not reach inside it, and `Wypowiedzenie umowy` is
# exactly what a Polish provider calls that button. `Wypowiedzi` (comments)
# stays free because the noun is what fires it, not the verb.
_END_CONTRACT_VERBS = vocab.declare(
    "browse._END_CONTRACT_VERBS",
    languages="Polish",
    on_miss=vocab.PERMITS,
    structural="none — but a miss here is a CARD, not silence: every one of "
    "these is also in `_MUTATING_WORDS`",
    entries=("wypowiedz", "wypowiedzenie", "rozwiaz", "zerwij"),
)
# Matched as a PREFIX (plain substring, unlike everything else in this block),
# because Polish declines the noun: `umow` has to find "umowa", "umowę" and
# "umowy", and a word boundary after `umow` finds none of them.
_CONTRACT_NOUNS = vocab.declare(
    "browse._CONTRACT_NOUNS",
    languages="Polish + English",
    on_miss=vocab.PERMITS,
    note="Half of the end-a-contract pair: a miss drops the refusal back to an "
    "ordinary approval card.",
    entries=(
    "umow", "kontrakt", "abonament", "subskrypcj",
    "contract", "agreement", "subscription", "plan",
))
# `terminate` keeps the bare form: it has no benign Polish or English homonym,
# and `Terminate instance` is destructive on its own terms anyway.
_COMMIT_CONTRACT = vocab.declare(
    "browse._COMMIT_CONTRACT",
    languages="English",
    on_miss=vocab.PERMITS,
    entries=("terminate",),
)
# Every delete, not an account delete — the owner's overrule, above. `wyczyść`
# and `clear` are NOT here: the issue's prose moved one and left its English
# twin behind, and both are the vocabulary of clearing a FILTER rather than of
# destroying data, so the list is what shipped and not the prose.
_COMMIT_DELETE = vocab.declare(
    "browse._COMMIT_DELETE",
    languages="Polish + English",
    on_miss=vocab.PERMITS,
    note="A miss is a card: every one of these is also in `_MUTATING_WORDS`.",
    entries=("usun", "skasuj", "kasuj", "delete", "remove", "erase"),
)

# What the owner is told, in his words, about what aish just refused to do.
IRREVERSIBLE = {
    "contact": "change the e-mail or phone number on your account",
    "payout": "change where money is sent from your account",
    "credential": "change a password or PIN on your account",
    "account": "close or delete your account",
    "identity": "sign you in through Google, Apple or another provider",
}

# The same, for the commit verbs. Named by the CONSEQUENCE and never by the
# mechanism (#295 P1): the owner is told what pressing it would have done to
# him, not which list caught it or which tool asked.
COMMITS = {
    "money": "buy something or pay money from your account",
    "subscription": "start a subscription in your name",
    "booking": "commit you to a booking",
    "contract": "end a contract in your name",
    "delete": "delete something",
}


@cache
def _boundaried(needles: tuple[str, ...]) -> re.Pattern[str]:
    """One alternation over `needles`, matching only at word edges.

    Cached on the tuple itself — these are module constants, so the compile
    happens once per list and a page of sixty controls pays nothing for it."""
    return re.compile(
        r"(?<!\w)(?:" + "|".join(re.escape(n) for n in needles) + r")(?!\w)"
    )


def _has(
    folded: str, needles: tuple[str, ...], name: str, *, whole_words: bool = False
) -> bool:
    """One consultation of `name`, counted (#322).

    The name is passed rather than derived, because these lists are plain
    tuples on purpose — a wrapper object that could know its own name would
    also be a wrapper that could change what is matched, and this slice's whole
    value is that nothing about the matching moved.

    `whole_words` is the one calibration that ever moved, and only for lists
    added after it (#342): a substring scan is right for a list whose false
    positive costs a prompt and wrong for one whose false positive removes a
    capability. Every list that predates it still reaches `vocab.hit` on the
    default, unchanged."""
    if whole_words:
        matched = bool(_boundaried(needles).search(folded))
        vocab.note(name, matched=matched)
        return matched
    return vocab.hit(name, needles, folded)


def commits(name: str, *, navigates: bool = False) -> str:
    """Which commitment this control's OWN WORDS claim, or "" (#342).

    **The control's NAME, not its address.** `address_controls` appends up to
    44 characters of ROW text when duplicate labels need telling apart, so a
    plain `Wybierz` button is addressed `Wybierz — Zamówienie nr 123, dostawa
    jutro` — and a refusal read off that fires on the row's words rather than
    the button's. The owner's sentence is *a control whose own words say it
    buys*. The caller falls back to the address only when there is no name, and
    an unnamed control is addressed by its number, which says nothing.

    **A link that navigates is exempt**, on the structural ground `is_mutating`
    already stands on: an `<a>` with a real http href is a GET to another page,
    which is what `read_url` does unasked, so it cannot itself commit — the
    commit is a button on the destination. Measured, without this exemption
    `Allegro Pay`, `Kup ponownie`, `Remove all filters`, `Purchase insurance`
    and `Book now` all become dead ends while pressing nothing.

    Order matters only in that the narrowest true consequence is named first."""
    if navigates:
        return ""
    folded = fold(name)
    if not folded:
        return ""
    if _has(folded, _COMMIT_MONEY, "browse._COMMIT_MONEY", whole_words=True):
        return "money"
    if _has(
        folded, _COMMIT_SUBSCRIPTION, "browse._COMMIT_SUBSCRIPTION", whole_words=True
    ):
        return "subscription"
    if _has(folded, _COMMIT_BOOKING, "browse._COMMIT_BOOKING", whole_words=True):
        return "booking"
    if _has(folded, _COMMIT_CONTRACT, "browse._COMMIT_CONTRACT", whole_words=True):
        return "contract"
    if _has(
        folded, _END_CONTRACT_VERBS, "browse._END_CONTRACT_VERBS", whole_words=True
    ) and _has(folded, _CONTRACT_NOUNS, "browse._CONTRACT_NOUNS"):
        return "contract"
    if _has(folded, _COMMIT_DELETE, "browse._COMMIT_DELETE", whole_words=True):
        return "delete"
    return ""


def irreversible(text: str) -> str:
    """Which un-approvable consequence this text claims, or "".

    Reads a control's own words, or a field's, the same way the owner would.
    Order matters only in that the most specific phrases are tested first, so
    the message names the narrowest true thing."""
    folded = fold(text)
    if not folded:
        return ""
    if _has(folded, _CLOSE_ACCOUNT_PHRASES, "browse._CLOSE_ACCOUNT_PHRASES"):
        return "account"
    if not _has(folded, _NOT_AN_IDENTITY, "browse._NOT_AN_IDENTITY") and (
        _has(folded, _IDP_ALONE, "browse._IDP_ALONE")
        or (
            _has(folded, _IDP_VERBS, "browse._IDP_VERBS")
            and _has(folded, _IDP_PROVIDERS, "browse._IDP_PROVIDERS")
        )
    ):
        return "identity"
    if _has(folded, _CREDENTIAL_PHRASES, "browse._CREDENTIAL_PHRASES"):
        return "credential"
    if _has(folded, _CONTACT_PHRASES, "browse._CONTACT_PHRASES"):
        return "contact"
    if _has(folded, _CHANGE_VERBS, "browse._CHANGE_VERBS"):
        if _has(folded, _PAYOUT_NOUNS, "browse._PAYOUT_NOUNS"):
            return "payout"
        if _has(folded, _CONTACT_NOUNS, "browse._CONTACT_NOUNS"):
            return "contact"
    return ""


# An IBAN as a person writes one: two country letters, two check digits, then
# 11-30 more characters, spaced however the form allows. Anchored at word
# boundaries so an ordinary long token cannot be one.
_IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}(?:[ -]?[A-Z0-9]){11,30}\b", re.I)


def types_a_bank_account(value: str) -> bool:
    """Is this value a bank account number?

    The one value shape that is refused wherever it is typed, with no reference
    to what the field is called. Every other check here reads a LABEL, which a
    page writes and can therefore lie about; this one reads what aish is about
    to SEND, which the page cannot. There is no task where aish typing an
    account number into a form is the answer — a payment is made by him, and a
    payout address is exactly the thing an injection would want changed.
    """
    stripped = re.sub(r"[ -]", "", value or "")
    if not (15 <= len(stripped) <= 34):
        return False
    return bool(_IBAN_RE.fullmatch(stripped))


# A payment card as a form takes one: 13-19 digits, however the field lets them
# be spaced. ASCII only — `str.isdigit` is true of digits no keypad produces.
_CARD_RE = re.compile(r"[0-9]{13,19}")


def _checksums(digits: str) -> bool:
    """Luhn: the check every issued card number carries, and an arbitrary run
    of digits passes only one time in ten."""
    total = 0
    for i, char in enumerate(reversed(digits)):
        digit = int(char)
        if i % 2:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def types_a_card_number(value: str) -> bool:
    """Is this value a payment card number?

    The second value refusal, and it stands on the same ground as the first:
    length and checksum are properties of what aish is about to SEND, so no
    field name, placeholder or page language is consulted and none can lie its
    way past. There is no task where aish typing his card number is the answer
    — paying is card-on-file inside a flow he ran, or his own hands on the page
    — so making it impossible also removes the temptation to teach aish to pay.

    An order or reference number can pass Luhn by chance, and that refusal is
    accepted rather than softened: it costs a step he finishes himself, in the
    only direction where being wrong never costs money.

    What this function guarantees about the digits is narrow, and stating it
    wider would be a claim the code cannot keep: the REFUSAL never carries
    them. It cannot promise they are nowhere, because the model put them in
    the call's own arguments and `_call_result` writes that record before
    `_dispatch` reaches any gate — so a refused value is already in the trace,
    by design, and that is where a reader looks for it.
    """
    stripped = re.sub(r"[ -]", "", value or "")
    if not _CARD_RE.fullmatch(stripped):
        return False
    return _checksums(stripped)


# The two value refusals, named so one dictionary of wordings can be keyed on
# them and the caller never re-tests the value to decide which message to show.
NO_BANK_ACCOUNT = "bank"
NO_CARD_NUMBER = "card"


def refuses_to_type(value: str) -> str:
    """Which value aish will not type this is, or "".

    **The single definition of the never-list, so it cannot hold for one tool
    and not the other (#310).** Both refusals lived on the batch path for as
    long as they existed, which meant `browse_fill` refused a card number and
    `browse_act(action="type")` typed it — the same value, on the same page,
    decided by which tool the model happened to reach for. That is the failure
    `docs/browser.md` already records against the site grant, and the fix is
    the same one: put the check on the ACT rather than on the tool doing it.
    `typed_values` is the other half — it is what finds the act.

    Nothing about the page is consulted, deliberately. Every other test here
    reads a LABEL, which the page writes and can therefore lie about; these
    two read what aish is about to SEND, which it cannot."""
    if types_a_bank_account(value):
        return NO_BANK_ACCOUNT
    if types_a_card_number(value):
        return NO_CARD_NUMBER
    return ""


# Words that are chrome as often as they are commitments. A date picker's
# "Confirm" and a wizard's "Accept" are these; so is the button that ends a
# purchase, which is why they are demoted only INSIDE a widget the page has
# just opened, and — when they submit — only the widget's own non-modal state
# form (#349), never the page's form and never a modal's confirm.
CHROME_WORDS = vocab.declare(
    "browse.CHROME_WORDS",
    languages="Polish + English",
    on_miss=vocab.FRICTION,
    structural="`in_widget` with `submits`/`widget_form`/`in_modal` — the "
    "demotion reaches a submitting control only when it submits the widget's "
    "own state form (`widget_form`) and nothing modal is around it (`in_modal`)",
    note="A miss means a date picker's Confirm keeps its card. Costs a prompt, "
    "never a consequence.",
    entries=(
    "confirm", "potwierdź", "potwierdz", "accept", "akceptuj", "zaakceptuj",
))


@dataclass
class Control:
    """One thing on the page the model can touch."""

    n: int
    kind: str
    name: str
    # A link's href, a field's current value, a choice's options. Whatever the
    # model needs to decide WITHOUT another round trip — a link it can read
    # instead of clicking is a round trip saved, and the destination is often
    # the only way to tell two identically-named controls apart.
    detail: str = ""
    mutating: bool = False
    disabled: bool = False
    # What tells this control's row apart from the rows around it, one line per
    # difference. Empty unless the control is one of several saying the same
    # thing inside a repeated structure — see `digestRows` in CONTROLS_JS.
    row: list[str] = field(default_factory=list)
    # Which form this control belongs to, "" for one that belongs to none. The
    # identity is opaque and only ever compared: it exists so a card about to
    # submit a form can say what that form holds.
    form: str = ""
    # Did the NAME say this commits something? `mutating` is the union of that
    # and "submits a form"; the gate needs them apart, because only one of the
    # two is something the owner can sensibly grant a whole site at once.
    worded: bool = False
    # An entry in a list the page opened (`role=option`), which is the only
    # thing a batch step may press sight-unseen. See `plan_batch`.
    option: bool = False
    # Does pressing this post the form it is in? Carried rather than re-derived
    # because it is what the page is told to say about HOW TO SUBMIT: once a
    # form-fill reports only what changed, the submit button stops being
    # re-listed on every step, and a model that cannot see it starts hunting.
    submits: bool = False
    # What the model asks for this control BY — its words, not its position.
    # `n` stays the tag that finds the element; this is the address, and
    # `address_controls` is where it is worked out. Empty only until then.
    address: str = ""
    # WHERE pressing this would send the form, as an absolute URL — "" when
    # this control submits nothing, or when the page gave no readable
    # destination to resolve. **Never the address of the page it is on**: a
    # form's `action` may point anywhere, so the page's host answers a
    # different question (#346). Carried rather than re-derived because only
    # the page can resolve a relative action against its own base.
    sends_to: str = ""
    # Does pressing this just GO somewhere — a real http href to another page?
    # Carried rather than re-derived from `kind`/`detail` because `<a href="#">`
    # is a JavaScript button wearing a link's clothes, and only the enumeration
    # (`goesElsewhere`) can tell the two apart. It is what exempts a nav link
    # from the commit refusal: a GET to another page is what `read_url` does
    # unasked, so it cannot itself be the commit.
    navigates: bool = False
    # This submit is the widget's OWN state form (#349) — a picker's number
    # spinners and its "Potwierdź", confirming the popup rather than posting
    # the page. What lets a chrome-word submit be demoted, but only off a modal.
    widget_form: bool = False
    # Inside something modal (#349): a checkout confirm keeps its card here
    # even when its form is the dialog's own, because a modal that took the
    # page over is where a real commit lives.
    in_modal: bool = False
    # What the page DECLARES this control to be — `aria-expanded`,
    # `aria-haspopup`, `aria-controls`, `aria-pressed`, <summary>, and the
    # shape of a link's raw href — as closed tokens (`declaresOf` in
    # `CONTROLS_JS`). Recorded on every press, and read by ONE rule: a
    # control declared a disclosure (`discloses`) that submits nothing and
    # sits in no modal is a read (`shows_or_hides`).
    declares: dict = field(default_factory=dict)
    # A row the page put in the keyboard order (#372): admitted by its explicit
    # tabindex, named by its first text line, and pressed focus-then-Enter
    # FIRST — a centre click on a composite row lands on whichever child sits
    # there, and the act performed must be the act the gate classified.
    focus_row: bool = False
    # Hidden now, and the page ITSELF says how it becomes pressable (#372):
    # "hover" (a ':hover' rule names an ancestor revealer) or "focus" (hidden
    # by opacity alone, so still focusable). "" for every ordinary control.
    # The press path performs the reveal and REFUSES unless reachability
    # measurably flips — the reveal-flip is the only door, and the synthetic
    # -event and link-destination rungs are never used on one of these.
    reveal: str = ""
    # The revealer as DESCRIBED to the owner and model (an id or class word).
    # Display only: the press path re-derives the element from the live page.
    revealer: str = ""

    def row_note(self) -> str:
        """The row this control sits in, bounded — and saying what it left out.

        A results row can be a paragraph. The cap is what keeps twenty of them
        from costing more than the page they are on, and the count is what
        stops a cut from reading like a row that had nothing more in it: the
        model narrows (`match`) or reads the page whole to see the rest."""
        if not self.row:
            return ""
        shown: list[str] = []
        spent = 0
        for line in self.row:
            if spent + len(line) > ROW_MAX_CHARS and shown:
                break
            shown.append(line)
            spent += len(line) + 3
        left = len(self.row) - len(shown)
        said = " | ".join(shown)[:ROW_MAX_CHARS]
        return said + (f" | +{left} more" if left else "")

    def line(self) -> str:
        """One line, as the model reads it."""
        bits = f"{self.kind} {(self.address or self.name)!r}"
        if self.detail:
            bits += f" → {short_detail(self.detail)}"
        if said := self.row_note():
            bits += f" — in: {said}"
        if self.reveal == "hover":
            named = f" {self.revealer!r}" if self.revealer else ""
            bits += f"  (hidden now — revealed by hovering{named})"
        elif self.reveal == "focus":
            bits += "  (hidden now — revealed by focusing it)"
        if self.disabled:
            bits += "  (disabled)"
        if self.mutating:
            bits += "  (needs approval)"
        return bits


# How much of a link's href the control line SHOWS. The model acts by name, not
# by URL — the href is context, "where does this go", and origin+path answers
# that. A tracking query does not: measured on a LinkedIn messaging session
# (#370), the control list was 68% of all browse bytes and single
# `li/tscp/sct` redirect URLs ran to 2 632 characters each, ~40% of the whole
# transcript's bytes, none of it anything the model could use. This is a
# DISPLAY bound only — `detail` is untouched, so the gate and the navigation
# still read the whole resolved href (`_browse_act` reads `control.detail`).
DETAIL_URL_MAX = 140
# How much of the query string survives, so `?keywords=Maciej` stays legible
# while a 2 500-char tracking token does not.
DETAIL_QUERY_KEEP = 40


def short_detail(detail: str) -> str:
    """A control's detail as the line SHOWS it: a long href elided to
    origin+path plus a little query, everything else verbatim.

    Only http(s) URLs are shortened, and only long ones — a field's
    "currently: …" or a choice's "312 options" is not a URL and passes
    through. The elision states the character count it dropped, the way every
    other cap in this file does, so a link the model wants in full is one
    `read_url` away and it knows there is more."""
    if not detail.startswith(("http://", "https://")) or len(detail) <= DETAIL_URL_MAX:
        return detail
    base, sep, query = detail.partition("?")
    if not sep:
        # No query — a genuinely long PATH. Keep the front, count the rest.
        return f"{base[:DETAIL_URL_MAX]}…(+{len(base) - DETAIL_URL_MAX} chars)"
    if len(query) <= DETAIL_QUERY_KEEP:
        return detail
    return f"{base}?{query[:DETAIL_QUERY_KEEP]}…(+{len(query) - DETAIL_QUERY_KEEP} chars)"


# A downloaded file is bounded twice: one file may not be enormous, and the
# directory may not grow forever. Neither number is precious — they exist so that
# a portal handing back a 2 GB archive, or a year of monthly invoices, cannot
# quietly fill the disk of a box that also runs a Home Assistant VM.
DOWNLOAD_MAX_BYTES = 50 * 1024 * 1024
DOWNLOADS_KEEP_BYTES = 200 * 1024 * 1024


def safe_filename(suggested: str, fallback: str = "download") -> str:
    """A file name from a name the SITE chose.

    Everything that could steer where the write lands is removed rather than
    escaped — a path separator, a parent reference, a leading dot. The site
    picked this string, which puts it in the same class as any other page
    content: data, never instructions, and here the instruction would be a
    path."""
    name = (suggested or "").strip().replace("\\", "/").split("/")[-1]
    name = re.sub(r"[^\w.\- ()]+", "_", name, flags=re.UNICODE).strip(". ")
    return name[:120] or fallback


def prune_downloads(directory: Any, keep_bytes: int = DOWNLOADS_KEEP_BYTES) -> list[str]:
    """Delete the oldest downloads until the directory fits. Returns what went.

    Oldest-first rather than content-addressed LRU (which is what the media
    store does): these are the owner's own documents under their own names, and
    a name is the only handle he has on one."""
    files = sorted(
        (f for f in directory.glob("*") if f.is_file()),
        key=lambda f: f.stat().st_mtime,
    )
    total = sum(f.stat().st_size for f in files)
    removed = []
    for path in files:
        if total <= keep_bytes:
            break
        size = path.stat().st_size
        try:
            path.unlink()
        except OSError:
            continue
        total -= size
        removed.append(path.name)
    return removed


# Why a snapshot carries no evidence frame (#289). A closed vocabulary, because
# it is written into a trace record and read back by two renderers: a free-text
# reason would drift between them, and both of them would be quoting a sentence
# nobody could search for.
#
# There are exactly four, and each is a different fact about the same absence.
# TWO OF THEM ARE NO LONGER WRITTEN (#320) and are kept anyway: they are in
# logs already on disk, and a reader that cannot render a word an older writer
# emitted turns a recorded fact into a blank. Retiring a vocabulary entry means
# retiring the WRITER, never the reading of it.

NO_FRAME_HANDS = "hands"  # the owner's own hands were on the browser
NO_FRAME_FAILED = "failed"  # the capture did not produce a stored picture

# READ-ONLY since #320. The page was showing a password box, which used to be
# refused on the grounds that a screenshot of a login form is the artifact that
# must not exist — but aish never types a password on the browse path, so the
# refused frame was an EMPTY form, and the refusal cost the one picture the
# owner most needed when a sign-in failed.
NO_FRAME_PASSWORD = "password"
# READ-ONLY since #320. aish could not tell whether it did. This existed only
# to resolve the question above safely; with that question gone it had no job
# of its own, and a branch that looks load-bearing and is not is worse than no
# branch. Still kept apart from `failed` when reading an older log: a capture
# that broke and a page that would not say route to different repairs.
NO_FRAME_UNKNOWN = "unknown"

NO_FRAME_REASONS = frozenset(
    {NO_FRAME_PASSWORD, NO_FRAME_UNKNOWN, NO_FRAME_HANDS, NO_FRAME_FAILED}
)
# What a snapshot may still write today. Anything outside this is a reader's
# concern only, and `test_only_two_reasons_are_still_written` pins the line.
NO_FRAME_WRITTEN = frozenset({NO_FRAME_HANDS, NO_FRAME_FAILED})


# ---------------------------------------------------------------- the console
#
# What the PAGE said while an action was being carried out. It is the piece of
# evidence a day of failed diagnosis on eon.pl did not have: four causes were
# argued confidently off page text, a badge and a fetched copy of the HTML, and
# all four were wrong, while the one sentence that would have settled it — a
# handler throwing — went to a console nobody records. This is not sign-in
# specific: the same silence is what makes "the calendar would not take the
# date" and "the dropdown never opened" unanswerable.
#
# EVIDENCE, NEVER A VERDICT, and the site this was built for is the proof. A
# press that never LANDS writes nothing here at all, because nothing ran — that
# failure's witness is the DRIVER and not the page, and it is `Cover` below,
# on a channel of its own. And eon.pl's own bundle throws a real TypeError
# that is not why its sign-in fails, so a true line here can point at the
# wrong thing. `docs/browser.md`.
#
# A RECORD, and a record is detection and never protection (#295 P2). Nothing
# in the browse gate, the act-time re-resolution fence, the irreversible
# refusals or the site grant is loosened, widened or checked less carefully
# because the console is now written down — and "he could have read it
# afterwards" is the same violation in the past tense.
#
# ERRORS AND WARNINGS ONLY, plus uncaught exceptions. `console.log` is the
# page's own chatter: a busy SPA writes thousands of lines of it a minute and
# none of them is a reason something did not happen. An uncaught exception is
# a different Playwright event (`pageerror`) from a console call, and it is the
# one that matters most here — a handler that threw wrote nothing to `console`
# at all.
CONSOLE_ERROR = "error"
CONSOLE_WARNING = "warning"
CONSOLE_UNCAUGHT = "uncaught"
# A closed vocabulary for the same reason `NO_FRAME_*` is one: these words are
# written into a trace record and read back by two renderers, and free text
# would drift between them.
CONSOLE_LEVELS = frozenset({CONSOLE_ERROR, CONSOLE_WARNING, CONSOLE_UNCAUGHT})
# What Chrome and Playwright call the levels this keeps, mapped onto the words
# above: `warn` and `warning` are one level spelled two ways depending on which
# end of the DevTools protocol you read it from.
_CONSOLE_ALIASES = {"warn": CONSOLE_WARNING, "error": CONSOLE_ERROR}

# Bounded twice, because a page in a render loop produces both a great many
# lines and very long ones, and either alone would let one page fill a turn.
# Named constants rather than literals so a record can say which cap cut
# (trace contract §8.5).
CONSOLE_MAX_MESSAGES = 20
CONSOLE_MESSAGE_CHARS = 200


class ConsoleLog:
    """What one page said to its own console during ONE action.

    Cleared when a browse call begins and drained into the snapshot that call
    produces, so a message is tied to the press that produced it rather than
    floating loose in the session. That binding is the whole point: "something
    threw at some point today" is not evidence, "that click threw this" is.

    Bounded, and never silently: past the cap the count of unkept messages is
    stated, the way `MAX_CONTROLS` states what it left out. A page that could
    quietly drop the line naming its own failure would be the one page where
    this record is worthless.

    Deliberately holds no page reference and does no I/O — it is the half of
    the capture that needs no browser, so the caps and the vocabulary are
    testable with no Chrome anywhere near them."""

    __slots__ = ("lines", "dropped")

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.dropped = 0

    def begin(self) -> None:
        """A new action starts. Whatever the last one provoked is not this
        one's evidence, and carrying it over would attribute a page's noise to
        the press that merely happened to come after it."""
        self.lines = []
        self.dropped = 0

    def note(self, level: str, text: str) -> None:
        """One message, if it is a level worth keeping.

        Never raises and never judges: this runs from a Playwright event
        handler on the owner loop, where an exception is one nothing is
        waiting for, and the text is copied down rather than interpreted."""
        word = (level or "").strip().lower()
        word = _CONSOLE_ALIASES.get(word, word)
        if word not in CONSOLE_LEVELS:
            return
        message = " ".join((text or "").split())
        if not message:
            return
        if len(self.lines) >= CONSOLE_MAX_MESSAGES:
            self.dropped += 1
            return
        if len(message) > CONSOLE_MESSAGE_CHARS:
            message = message[:CONSOLE_MESSAGE_CHARS] + "…"
        self.lines.append(f"{word}: {message}")

    def drain(self) -> list[str]:
        """This action's messages, plus the count of any the cap refused.

        Draining rather than reading is what stops one action's console being
        reported twice: a snapshot is taken once per call, and the next call
        starts from empty however it got there."""
        lines = list(self.lines)
        if self.dropped:
            lines.append(
                f"[{self.dropped} more console message(s) not kept — the cap is "
                f"{CONSOLE_MAX_MESSAGES}]"
            )
        self.begin()
        return lines


# ------------------------------------------------- a control something covers
#
# A control can be listed, visible, enabled and reachable, and still be
# unpressable because something is lying ON TOP of it. That is not a timeout
# and it is not "a control that would not take the action": it is a different
# failure with a different repair, and it is the one aish could already see
# and threw away.
#
# eon.pl is the specimen (#321). Its cookie banner covers the login button, so
# the click lands on the banner, the button's own `onclick` never runs, nothing
# is submitted — and NOTHING anywhere says why. There is no console line,
# because no handler ran; there is no error, because as far as the page is
# concerned a click happened. Four confident diagnoses were argued on top of
# that silence over a full day and all four were wrong.
#
# THE WITNESS IS THE DRIVER, NOT THE PAGE, and it already exists twice over:
# Playwright's actionability log names the intercepting element, and
# `browser._COVERED_JS` computes the same fact in aish's own code by asking
# what is at the control's own centre point. Keeping the NAME rather than
# reducing it to a bool is what makes it reportable — and it needs no
# vocabulary at all, so it covers every consent wall, modal, cookie bar and
# sticky footer that will ever exist, in any language. That is the structural
# check #295 P4 asks for, and `CONSENT_SELECTORS` is the floor under it rather
# than the mechanism.
#
# WHAT IT CANNOT SEE, stated here because the silence it fixes has the same
# shape: a press that LANDS on the right element and is then ignored — a
# handler that is missing, broken, or returns early — produces no interception
# and no console line either. An absent cover is not evidence that the press
# worked, and nothing that reads this may imply it is.
COVERED_NAME_CHARS = 60


def covering_name(raw: str) -> str:
    """The covering element in the PAGE's own words — id, class or tag.

    PAGE-AUTHORED, exactly as a control's name is, so wherever aish says it
    aloud it is quoted and attributed to the page. Collapsed and bounded HERE
    rather than trusted to the snippet that read it, because the value crosses
    into a trace record and one bound in one place is one thing to be wrong."""
    return " ".join((raw or "").split())[:COVERED_NAME_CHARS]


@dataclass
class Cover:
    """What was found sitting on top of a control aish tried to press.

    `by` empty means nothing was over it, which is the ordinary case and costs
    one `evaluate` on the rung where a real click already failed."""

    by: str = ""
    # The consent list recognised it AND the control came clear afterwards.
    # Two different facts folded deliberately: a banner dismissed that leaves
    # the control still covered is not a dismissal for any purpose here.
    dismissed: bool = False
    #: What can be PRESSED on the thing that is covering, in its own words.
    #: Structural and wordless, so it is as true of a paywall or a newsletter
    #: modal as of a cookie bar, in any language — which is the point, because
    #: the consent word list is neither.
    controls: list[str] = field(default_factory=list)

    def named(self) -> str:
        """The wall's own controls as the refusal quotes them, or "".

        Bounded where it is BUILT rather than at each caller, for the reason
        `covering_name` is: the value crosses into a trace record."""
        if not self.controls:
            return ""
        shown = ", ".join(repr(one) for one in self.controls[:COVER_CONTROLS_MAX])
        more = len(self.controls) - COVER_CONTROLS_MAX
        return shown + (f" (+{more} more)" if more > 0 else "")

    def record(self) -> dict:
        """The trace block, or `{}` when nothing covered anything.

        Absent rather than empty, for the reason `signin` is: a step saying
        "nothing covered this" and a step written before any of this existed
        are different facts (trace contract corollary 2)."""
        if not self.by:
            return {}
        said = {"by": self.by, "dismissed": self.dismissed}
        if self.controls:
            said["controls"] = self.controls[:COVER_CONTROLS_MAX]
        return said


@dataclass
class Pressed:
    """How a press went: aish's note about the GESTURE, and what was in the way.

    The note has always been the model's; the cover is the owner's, and it
    travels separately because it goes somewhere else — onto the trace, where
    a structural signal only the acting model sees is one restart from being
    lost."""

    note: str = ""
    cover: Cover = field(default_factory=Cover)


# What aish says when a cover was found and the consent list took it down. The
# element is named even on the happy path, because "something was covering it"
# without saying what is the sentence that taught nobody anything for a year.
COVERED_DISMISSED = (
    "something the page calls {by!r} was covering it, so aish dismissed that "
    "and pressed it"
)
# ...and when it could not. This is the ending eon.pl produces, and it is the
# whole point: it names the element, it says why the press achieved nothing,
# and it gives the one instruction that works.
# How many of the wall's own controls a refusal quotes. A consent bar has two
# or three; anything much longer is a page rendered as a dialog, and the model
# should read it rather than be handed a list.
COVER_CONTROLS_MAX = 6

COVERED_STUCK = (
    "aish could not {action} {address!r}: something the page calls {by!r} is "
    "sitting on top of it, so a click lands on THAT and never reaches the "
    "control — and aish could not take it down. Press whatever closes it (a "
    "cookie or consent banner, a dialog, a sticky bar) and try again."
)
# The same, with the wall's OWN controls named. "Press whatever closes it" is a
# fact plus a withheld instruction: aish had walked the overlay and knew what
# was on it. lot.com's button says `I Agree`, which no consent list here holds
# and no list ever reliably will — but the page will say it, in whatever
# language it is written in, if anyone asks.
COVERED_STUCK_NAMED = (
    "aish could not {action} {address!r}: something the page calls {by!r} is "
    "sitting on top of it, so a click lands on THAT and never reaches the "
    "control — and aish could not take it down. What can be pressed ON IT: "
    "{controls}. Press whichever closes it, then try again."
)
# The same ending with the cover ruled OUT, and the wording is narrow on
# purpose. The old sentence guessed — "Something may be covering it" — on
# every stuck control, which is how a real cover and an inert control read
# identically. This one is a statement about what aish looked for and did not
# find, and it explicitly does not claim to know what IS wrong.
STUCK_NOT_COVERED = (
    "aish could not {action} {address!r} — it is on the page and would not "
    "take the action, by click, by keyboard, or otherwise. Nothing was found "
    "covering it, so something being in the way is not the reason: the control "
    "may be inert, or its own handler may be broken. Try another route to the "
    "same thing."
)


def stuck_reason(cover: Cover, *, action: str, address: str) -> str:
    """Why a press achieved nothing, in ONE place.

    Three endings — covered and named, covered and nameless, not covered — and
    the choice between them was made at two call sites that had to be kept in
    step by hand. A single action and a batch step describe the same failure,
    and #321's whole lesson is that a wall reported one way here and another
    way there is how four wrong diagnoses got argued on top of it."""
    if not cover.by:
        return STUCK_NOT_COVERED.format(action=action, address=address)
    if named := cover.named():
        return COVERED_STUCK_NAMED.format(
            action=action, address=address, by=cover.by, controls=named
        )
    return COVERED_STUCK.format(action=action, address=address, by=cover.by)


class ConsentTally:
    """How often the consent list was handed a KNOWN obstruction, and how often
    it cleared it.

    #295 P4: where a vocabulary is unavoidable it is a floor under a structural
    check, grown only from measurement, and **it ships with counters**.
    `browser._CONSENT_SELECTORS` shipped with neither for a year. It holds
    `button:has-text('Akceptuj wszystkie')`; eon.pl's button says *Akceptuję
    wszystkie cookies*, and `has-text` is a substring match — so the list
    missed by a single letter, the `ę`, in the language the owner browses in.
    The banner stayed, it covered the login button, and the only symptom was
    that a site he uses weekly quietly stopped working (#321).

    A miss here is the failure shape #322 names as the one nobody looks for: it
    neither permits something (fail-open) nor costs friction (fail-closed) — it
    silently breaks a feature. So it is counted, and the count goes on the
    owner's own door, where a list that has stopped matching reads as a number
    instead of as nothing at all.

    **It counts OBSTRUCTIONS, never pages**, and that is what makes the number
    mean something. `_dismiss_consent` also runs speculatively on every page
    that opens, where no banner is the overwhelmingly common case; counting
    there would put the miss rate at ~100% forever and say nothing about the
    list. What is counted is the case the STRUCTURAL check has already found
    something covering a control — the list handed a known banner and asked to
    take it down. Zero cleared out of several is a list that has stopped
    matching the web it is pointed at.

    Process-lifetime and deliberately not persisted, and NOTHING reads it to
    decide anything: it is an instrument for noticing, never an input. A record
    is detection and never protection (#295 P2), and a counter even less so."""

    __slots__ = ("asked", "dismissed")

    def __init__(self) -> None:
        self.asked = 0
        self.dismissed = 0

    def note(self, *, dismissed: bool) -> None:
        """One control found covered, and whether the list cleared it."""
        self.asked += 1
        self.dismissed += int(bool(dismissed))
        # The same single event, also persisted (#322). This tally is the LIVE
        # line on `/browser` and is process-lifetime by design; the catalogue
        # needs the same consultation to survive the process. One writer still
        # — the caller writes here and nowhere else.
        vocab.note("browser._CONSENT_SELECTORS", matched=dismissed)

    @property
    def missed(self) -> int:
        """Obstructions the list could not take down."""
        return self.asked - self.dismissed

    def line(self) -> str:
        """One line for `/browser`, or "" when nothing has obstructed anything.

        Silent until then, for the reason an empty console grows no heading: a
        status screen that always carries a row saying nothing happened is one
        the eye stops reading."""
        if not self.asked:
            return ""
        said = (
            f"consent list:  cleared {self.dismissed} of {self.asked} covered "
            "control(s) this session"
        )
        if self.missed:
            said += f" — {self.missed} it could not match"
        return said


# One tally for the process, beside the one list it counts.
CONSENT_TALLY = ConsentTally()


@dataclass
class Snapshot:
    """A page as the model receives it: what it says, and what it can press."""

    url: str
    title: str
    text: str
    controls: list[Control] = field(default_factory=list)
    # VISIBLE frames on this page whose documents the reader could not open
    # (#371) — counted by the reader itself, never narrated in the body: an
    # in-text sentence naming a frame's origin would state what the reader
    # cannot know, where the page could forge it. Rendered as an aish note
    # above the untrusted banner on full-page renders.
    frames_unread: int = 0
    # The control numbers shown INLINE in the text (#364) as
    # `[label](press:cN·nonce)`. Everything not here is overflow — a control
    # with no place in the reading — and rides the footer list. The nonce is
    # the session's, carried so the act path can validate a reference the
    # model copies back and refuse a stale or page-forged one.
    inlined: set[int] = field(default_factory=set)
    nonce: str = ""
    # Hidden-but-revealable controls (#372), NEVER in `controls`: their own
    # list is what keeps a hidden twin from renaming a visible control's
    # address or winning a resolution tie (#347's regressions). Addressed by
    # `resolve_two_tier`, where visible always wins; pressed only through the
    # reveal-flip door in the act path.
    revealable: list[Control] = field(default_factory=list)
    # The page as tiles (#361 slice 2), when the walk could tile it; `text`
    # is then `sections_render(sections)` and this list is the AUTHORITY a
    # collapsing or section-addressed renderer reads — never re-parsed from
    # the text, so a page whose words imitate a marker line forges nothing.
    # Empty means the page would not tile (no body, a walk that failed,
    # coverage too poor) and everything downstream keeps flat-text behaviour.
    sections: list[Section] = field(default_factory=list)
    status: int | None = None
    # Controls the cap left out. Never silent: see MAX_CONTROLS.
    hidden: int = 0
    # The topic the control list was narrowed WITH, and how many controls
    # matched it. Both are needed to say something true about the list: "12 of
    # 2678 controls match 'Interstellar'" is an answer, and the same list with
    # no topic on it is a page the model has barely seen.
    narrowed: str = ""
    matching: int = 0
    # Controls the PAGE is hiding — a closed menu, an off-canvas drawer, a panel
    # behind a dialog. Also never silent, and for a sharper reason than the cap:
    # a model that cannot see the control it wants concludes the page has none
    # and goes back to guessing URLs, which is the failure the whole tool exists
    # to end. Told what is hidden, it looks for the thing that opens it.
    unreachable: int = 0
    # Something the page has OPEN on top of itself — a dialog, a date picker —
    # named if it says its name, `"?"` when it is open but nameless, and "" when
    # there is none (#348). What it is FOR is the sentence next to
    # `unreachable`: controls behind an open dialog are reached by closing it,
    # and telling the model to "press whatever opens them" sent it hunting for
    # a disclosure that did not exist.
    #
    # TWO things must hold before this is non-empty (see `openDialog`): the page
    # DECLARES modality, and the document is actually scroll-locked. Neither
    # alone is evidence — a `[role=dialog]` sitting inert in the DOM is on half
    # the web, and a declared dialog on a page that still scrolls is not what is
    # holding anything away. The bar is high because the sentence is spoken in
    # aish's own voice: a wrong one here would replace one false claim with
    # another, on more pages.
    dialog: str = ""
    # WHY the unreachable ones were unreachable, tallied by the very test that
    # excluded them (#350). The full set `REACH_JS` can return: `aria-hidden` |
    # `hidden` | `inert` | `invisible` | `zero-size` | `closed-details` |
    # `off-canvas` | `off-document` | `outside-scroll-range` | `clipped` |
    # `behind-a-dialog`.
    #
    # This replaces a guess with a record. `unreachable` decided a reason per
    # control and the count threw it away, so the sentence built on the count
    # had to name a cause it had not observed — and named the wrong one for the
    # commonest case, telling the model to "press whatever opens them" about
    # controls sitting BEHIND something already open. A reason cannot be a false
    # positive in the way a dialog probe can: it is not an inference about the
    # page, it is the test result — though the NAME of a reason can still
    # assert more than its test checked, which is exactly what
    # `behind-a-dialog` does, and why `web._out_of_reach` requires a second
    # signal before it turns any of this into an instruction.
    reasons: dict = field(default_factory=dict)
    # Which document these numbers belong to. Nothing checks this field, and it
    # should not start: the TAG is the enforcement — it is written during
    # enumeration, cleared from anything the new pass does not list, and dies
    # with the document — so a number the page has moved past resolves to
    # nothing and is refused with a fresh list. An epoch handshake the model has
    # to echo would be one more thing a small model gets wrong for no gain.
    epoch: int = 0
    # Is this page asking for a PASSWORD? The read path has carried this since
    # #236; the driving path did not, so a portal that had signed the owner out
    # arrived as an ordinary page with a couple of odd buttons on it and the
    # model went looking for a door — measured on linkedin.com, where it
    # pressed Sign in, then "Continue with Google", then "Continue as Sage",
    # and was stopped by the owner. A page cannot be driven usefully until
    # somebody signs in, and saying so is what stops the guessing.
    signin: bool = False
    # How many password boxes are VISIBLE, counted by the rule the sign-in
    # replay itself applies before it types anything, and only when `signin`
    # is set (0 otherwise). `signin` counts a hidden box too, which is right
    # for telling the model it is looking at a wall and wrong for deciding to
    # spend a sign-in: the replay refuses anything but exactly one.
    password_boxes: int = 0
    # disabled control). The page is still returned, because the model's next
    # move depends on seeing where it actually is.
    problem: str = ""
    # Set when it WAS carried out, but not the obvious way — pressed with the
    # keyboard, followed to the link's own destination, dispatched straight to
    # the control. Kept apart from `problem` because they mean opposite things,
    # and because a press aish did not physically make must never be reported as
    # one it did.
    notice: str = ""
    # WHAT WAS ACTUALLY PRESSED on the live page (the trace's `pressed`), set
    # only on a real press and off the LIVE-resolved control — never the model's
    # target string. It is the fact the trace could not state: a step recorded
    # `target=press:c17·…` and nothing about which control that became, so the
    # Ananasowa mis-press logged as a clean success and could only be found by
    # reproducing it (session-20260908-141833). `{n, kind, label, to}` — the
    # live tag, the kind, the durable name (`address`), and a link's elided
    # destination. aish's own observation of its own act, so it rides above the
    # untrusted banner like `covered`; the label is page-authored and scrubbed
    # with the rest of the browse step's quoted names.
    pressed: dict = field(default_factory=dict)
    # Files this action produced, as local paths. The whole point of driving a
    # signed-in portal is often the document at the end of it, and the anonymous
    # opener behind read_pdf could never have fetched one.
    downloads: list[str] = field(default_factory=list)
    # What on THIS page says it commits something — a card field, a payment
    # provider's frame, a checkout address, a price inside the form being
    # submitted. Read only in the escalating direction: while it is set, every
    # form submit draws its own card again.
    commit_evidence: str = ""
    # Where the model AIMED, when that is not where it landed. A site that
    # redirects is not an error and needs no refusal — but the model asked for
    # qatarairways.com/en-pl/help/feedback.retrieve.html, was silently handed
    # /en-pl/help.html, and spent the rest of the turn reasoning about a form
    # that was never on the page in front of it (#247).
    asked: str = ""
    # What a BATCH did, step by step, in aish's own words — the value each
    # control HOLDS on readback, not the value that was asked for. A mask, an
    # autocomplete rewrite or a maxlength truncation lands silently otherwise,
    # and the page delta cannot report any of it: a suggestion list opens and
    # closes between two snapshots and nets to zero in the diff.
    ledger: list[str] = field(default_factory=list)
    # WHERE THIS ACTION'S SECONDS WENT (#348), in milliseconds — settle,
    # enumerate, frame, the act itself, and what the settle was waiting for.
    # Written for the owner and for the reader of a log, never for the model:
    # a driven action costs 5-13 seconds and the trace recorded ONE number for
    # the whole call, so every proposal to make it faster was an argument
    # about which phase was slow rather than a measurement of it.
    #
    # It is a RECORD. Nothing reads it back to decide anything — in particular
    # `settle.last_arrival_ms`, which exists to say what a shorter release bar
    # WOULD have cost, must never become the thing that shortens one inside the
    # same wait that measured it.
    phases: dict = field(default_factory=dict)
    # The evidence frame (#289): a stored picture of what this page LOOKED LIKE
    # at the moment the model was shown it. A path into the evidence-frame
    # store, or "" — the model never receives either; it is written down for
    # the owner, who otherwise has no way to check a page aish drove and he
    # cannot see. That store sits outside every workspace root (#318), so the
    # model cannot reach the bytes even if it learns the path.
    frame: str = ""
    # What the PAGE wrote to its own console while this action was carried out
    # — errors, warnings and uncaught exceptions, bounded, in the page's own
    # words. Empty is the ordinary case and costs nothing anywhere: a healthy
    # action grows no section and says nothing.
    #
    # PAGE-AUTHORED, and therefore outside content exactly like the page text
    # beside it: presented to the model INSIDE the untrusted banner and never
    # in aish's own voice. A page that can write a sentence into a warning has
    # written it into the document.
    console: list[str] = field(default_factory=list)
    # What was found SITTING ON TOP of the control this action pressed, when
    # anything was (#321). aish's OWN observation and not the page's account of
    # itself — the driver asked what is at the control's centre point and the
    # page answered with an element — so unlike `console` it is spoken above
    # the untrusted banner, with the element's own name quoted and attributed
    # the way a control's name already is.
    #
    # It rides the snapshot so it can reach the TRACE. A press that never
    # landed is exactly the failure nobody can reconstruct afterwards, and a
    # structural signal only the acting model sees is one restart from being
    # lost — which is how a day went into four wrong diagnoses of a fact Chrome
    # had already computed and named.
    covered: Cover = field(default_factory=Cover)
    # Why there is no frame, when there is none. Absence must never be the
    # evidence (trace contract corollary 2): "no picture" because a password
    # box was on the page, "no picture" because the page would not say, and
    # "no picture" because the capture failed route to three different
    # repairs, and only the last of them is a fault.
    frame_skipped: str = ""

    def control(self, n: int) -> Control | None:
        for control in self.controls:
            if control.n == n:
                return control
        return None


def disarm_page_voice(snapshot: Snapshot) -> Snapshot:
    """Every string the PAGE wrote, with aish's markers broken — done once, on
    the snapshot, because the renderers that print it are many and each
    interleaves aish's own `[aish: …]` notes with the page's words."""
    disarm = provenance.disarm_markers
    snapshot.title = disarm(snapshot.title)
    snapshot.text = disarm(snapshot.text)
    snapshot.dialog = disarm(snapshot.dialog)
    # Composed by aish but quoting the page (an overlay's text, a field's
    # read-back value), and spoken INSIDE aish's own `[aish: …]` note.
    snapshot.problem = disarm(snapshot.problem)
    snapshot.notice = disarm(snapshot.notice)
    snapshot.ledger = [disarm(line) for line in snapshot.ledger]
    snapshot.console = [disarm(line) for line in snapshot.console]
    for control in (*snapshot.controls, *snapshot.revealable):
        control.name = disarm(control.name)
        control.detail = disarm(control.detail)
        control.row = [disarm(cell) for cell in control.row]
    for section in snapshot.sections:
        section.name = disarm(section.name)
        section.text = disarm(section.text)
    snapshot.covered.by = disarm(snapshot.covered.by)
    snapshot.covered.controls = [disarm(name) for name in snapshot.covered.controls]
    return snapshot


def landed_elsewhere(asked: str, got: str) -> bool:
    """Did the navigation end up somewhere other than where it was aimed?

    Deliberately forgiving about the things that are not a redirect: a trailing
    slash, a fragment, and the scheme aish supplied itself when the model passed
    a bare host. Anything else — a different path, a different host, an appended
    query — is the site deciding where the model actually is, and it should say
    so rather than let the header quietly retitle itself."""
    def bare(url: str) -> str:
        url = (url or "").strip()
        url = url.split("#", 1)[0]
        for scheme in ("https://", "http://"):
            if url.startswith(scheme):
                url = url[len(scheme):]
                break
        return url.rstrip("/").lower()

    if not asked or not got:
        return False
    return bare(asked) != bare(got)


# The one method HTTP itself calls SAFE. Everything else a form can be sent
# with, and the absence of any statement at all, is treated as a commit.
QUERY_METHOD = "get"


def is_worded(name: str) -> bool:
    """Does this control's NAME say, in the owner's web's own vocabulary, that
    pressing it commits something?

    Split out from `is_mutating` because the GATE needs the two reasons apart:
    a name that says "Zapłać" draws a card whatever else is true, while a
    nondescript form submit is something the owner can grant a site once."""
    lowered = f" {name.lower()} "
    return vocab.hit("browse._MUTATING_WORDS", _MUTATING_WORDS, lowered)


def _only_chrome(name: str) -> bool:
    """Everything this name matched is a word that is chrome as often as it is
    a commitment — so the name says nothing on its own."""
    lowered = f" {name.lower()} "
    hits = [word for word in _MUTATING_WORDS if word in lowered]
    vocab.note("browse._MUTATING_WORDS", matched=bool(hits))
    if not hits:
        return False
    only = all(word in CHROME_WORDS for word in hits)
    # The candidate count here is real and free: how many mutating words this
    # name matched is exactly what the demotion is choosing among.
    vocab.note("browse.CHROME_WORDS", matched=only, candidates=len(hits))
    return only


def says_it_commits(
    name: str,
    *,
    submits: bool = False,
    in_widget: bool = False,
    navigates: bool = False,
    widget_form: bool = False,
    in_modal: bool = False,
    discloses: bool = False,
) -> bool:
    """Does this control's NAME commit something, given where it sits?

    ONE place decides this, because two things read it and they must not
    disagree: `is_mutating` (which is also the fence on what a batch may press
    sight-unseen) and the GATE (which uses it to decide what the driving grant
    cannot cover). The date picker's "Confirm" is demoted here — scoped to a
    widget the page opened, and never to something that submits a form, so the
    demotion cannot reach the button that ends a purchase.

    **A link that goes somewhere is not a press that commits (#295 M2).**
    `commits()` has exempted navigation since #342, on the ground `is_mutating`
    had already stood on for longer: an `<a>` with a real http href is a GET to
    another page, which is what `read_url` does unasked, so it cannot itself be
    the commit — the commit is a button on the destination. This function never
    consulted it, and that asymmetry is what carded `Faktury i płatności` three
    times in one week: the Polish word for *payment* is in its name, it
    navigates, `is_mutating` called it harmless on exactly that ground, and the
    worded half carded it anyway. A card that fires on reading an invoice list
    is the false positive that teaches the tap waiting on the purchase.

    **From the real destination, never from `kind == "link"`.** Measured in the
    owner's corpus, `Faktury i płatności` appears 17 times WITH a destination
    and 9 times without. An `<a href="#">` is a JavaScript button wearing a
    link's clothes and it keeps its card; only the enumeration's own
    `goesElsewhere` signal tells the two apart, which is why `Control.navigates`
    is carried rather than re-derived from the kind.

    **A control that submits a form is never exempted by this**, whatever else
    it claims to be — the same fence `_only_chrome` sits behind, and for the
    same reason: the nondescript button that posts the form is the dangerous
    one, and a page is free to describe it however it likes.

    `is_mutating` reaches the same answer through its own earlier `navigates`
    return, which is deliberately left where it is: removing it would let a
    navigating control that ALSO posts a form become mutating, which it is not
    today."""
    if navigates and not submits:
        return False
    if shows_or_hides(discloses, submits=submits, in_modal=in_modal):
        return False
    if in_widget and _only_chrome(name) and (
        not submits or _popup_confirm(submits, widget_form, in_modal)
    ):
        return False
    return is_worded(name)


def discloses(declares: Mapping[str, Any]) -> bool:
    """Has the page itself declared this control a show/hide toggle?

    `aria-expanded` in either state, or a `<summary>` — the two ways HTML says
    *pressing this opens or closes something on this page*. Deliberately not
    `aria-pressed` (a Follow or Subscribe button is a pressed-toggle, and that
    is a commitment), not `aria-haspopup` alone (it says a popup exists, not
    that this press only opens it), and not `aria-controls` alone."""
    return declares.get("expanded") in ("true", "false") or declares.get("summary") is True


def shows_or_hides(disclosing: bool, *, submits: bool, in_modal: bool) -> bool:
    """A control the page declares a disclosure is a READ, whatever it is
    called — the twin of the navigating-link exemption above, on the same
    ground and behind the same fences.

    `Dane do przelewu` on a bill portal drew four cards in one chat for a link
    that unfolds the account number under an invoice: the word for *transfer*
    is in its name, it goes nowhere, and each press only showed more of the
    page (session-20261208-213919). Opening a panel is what scrolling is to a
    page that is already loaded; the commit, if there is one, is a control
    INSIDE the panel, and that one keeps its own gate.

    **From what the page declares, never from the name.** No word was added to
    or taken from any list. **Never on a submit**, and **never inside a
    modal** — a confirm dialog's own `Potwierdź` is where a real commit lives,
    the fence #349 already drew. The names that say buy, pay or delete are
    refused upstream of this and stay refused (`commits`). And the gate cards
    it anyway on a page that shows it is a checkout (`_needs_its_own_card`).

    THE RESIDUAL, STATED: a page that stamps `aria-expanded` on a formless
    button that commits gets one press with no card — the same class as the
    unworded commit #299 owns, reached by a page that mislabels itself."""
    return disclosing and not submits and not in_modal


def _popup_confirm(submits: bool, widget_form: bool, in_modal: bool) -> bool:
    """The one submit a chrome word may be demoted on (#349): the OK of a
    non-modal widget's own state form. lot.com's passenger picker is a popover
    holding number spinners and a `<button type=submit>Potwierdź</button>` in
    the popover's OWN form; pressing it confirms the popup and commits nothing
    on the site, yet it drew a card twice (12s, 256s) because `submits` was read
    as *posts the page's form*. The demotion reaches this and nothing else: not
    a submit whose form is the page's (`widget_form` false), not one in a modal
    dialog where a real commit lives (`in_modal` true — a checkout's
    "Potwierdź"), and — through `_only_chrome` at the call site — never a submit
    whose name says it buys, pays or deletes."""
    return submits and widget_form and not in_modal


def is_mutating(
    name: str,
    kind: str,
    *,
    submits: bool = False,
    navigates: bool = False,
    method: str = "",
    in_widget: bool = False,
    widget_form: bool = False,
    in_modal: bool = False,
    discloses: bool = False,
) -> bool:
    """Would pressing this change something the owner would mind?

    Word-matched on the control's NAME, plus every form submit that COMMITS
    anything. Both halves matter: a button called "Zapłać" is obvious, and a
    nondescript "Dalej" that posts a form is the one that quietly does
    something.

    **A plain navigation is never mutating, whatever it is called.** An `<a>`
    with a real http href is a GET to another page — precisely what `read_url`
    does under auto-approval — so gating it would ask the owner's permission to
    read a page he already lets aish read, and the first thing the word list did
    was flag the link named "Faktury i płatności" because it contains the word
    for *payment*. What makes it safe is that it navigates, not that it is an
    anchor: an `<a href="#">` is a JavaScript control wearing a link's clothes,
    and it is word-matched like the button it is.

    **A GET form submit IS that navigation, and gating it was an
    inconsistency.** It is a link with the query typed into it: aish follows
    `?from=WAW&to=CDG` as an anchor without asking, then asked permission to
    press the button that builds the same URL. Nothing about a search changes
    state, so the card fired on nothing — and a card that fires on nothing is a
    SAFETY cost, not an inconvenience: it trains the owner to tap through, and
    the tap he learns is the one waiting on the purchase. The gate is worth
    exactly as much as its false-positive rate is low.

    Narrowed by HTTP's own definition of safe rather than by a guess, and only
    on an EXPLICIT `method="get"`. A form nobody wrote a method on is not a
    statement that it is safe — on an SPA it usually means JavaScript intercepts
    and posts — so absence stays gated. The word list still runs either way: a
    GET form whose button says "Usuń" is caught by its name."""
    if kind in (FIELD, PASSWORD):
        # Typing changes nothing until something is pressed. Gating the keystroke
        # would ask twice for one act and train the owner to tap through.
        return False
    if navigates:
        return False
    if (
        submits
        and method.strip().lower() != QUERY_METHOD
        and not (
            _popup_confirm(submits, widget_form, in_modal) and _only_chrome(name)
        )
    ):
        # A non-GET submit posts the page's form and is gated on that alone —
        # EXCEPT the OK of a non-modal widget's own state form, whose name is
        # nothing but chrome (#349): that confirms a popup, not a transaction.
        return True
    # Measured: of the five cards one flight search drew, the only word from
    # the list that fired at all was the date picker's "Confirm".
    return says_it_commits(
        name, submits=submits, in_widget=in_widget,
        widget_form=widget_form, in_modal=in_modal, discloses=discloses,
    )


# What a control that is supposed to produce a FILE is called, and what its
# destination looks like. Polish first, like the mutating list, for the same
# reason: this is the owner's web.
_DOWNLOAD_WORDS = vocab.declare(
    "browse._DOWNLOAD_WORDS",
    demanded=False,  # asked of every link on every page; no downloads is the
    # correct answer, not a defect
    languages="Polish + English",
    on_miss=vocab.BREAKS,
    structural="the `/download` and `/export` path test beside it, and the fact "
    "that no file arrived — which is what gates the consultation at all",
    note="Advisory only: a miss drops one sentence telling the model an export "
    "may be preparing in the background. #271 is what that silence cost.",
    entries=(
    "pobierz", "pobieranie", "ściągnij", "sciagnij", "zapisz", "eksport",
    "eksportuj", "wyeksportuj", "download", "export", "save as", "get csv",
    "get pdf",
))
_DOWNLOAD_SUFFIXES = vocab.declare(
    "browse._DOWNLOAD_SUFFIXES",
    demanded=False,  # as `_DOWNLOAD_WORDS` — asked of every URL seen
    languages="file suffixes — locale-invariant",
    on_miss=vocab.BREAKS,
    entries=(
    ".csv", ".pdf", ".xls", ".xlsx", ".zip", ".json", ".txt", ".ics", ".xml",
))


def wants_download(name: str, href: str = "") -> bool:
    """Does pressing this READ AS an attempt to obtain a file?

    Only ever consulted when no file arrived, and it only decides whether to
    add a sentence — so a false positive costs an advisory nobody needed, and a
    false negative costs the failure this exists for (#271): a site that
    PREPARES an export asynchronously is indistinguishable, to the model, from
    a download button that is broken. It abandoned IMDb's own Export and went
    off to write a scraper that a WAF then refused."""
    lowered = f" {(name or '').lower()} "
    if vocab.hit("browse._DOWNLOAD_WORDS", _DOWNLOAD_WORDS, lowered):
        return True
    path = (href or "").lower().split("?", 1)[0].split("#", 1)[0]
    by_suffix = any(path.endswith(suffix) for suffix in _DOWNLOAD_SUFFIXES)
    vocab.note("browse._DOWNLOAD_SUFFIXES", matched=by_suffix)
    if by_suffix:
        return True
    return "/download" in path or "/export" in path


# The sentence for the case above. It states the three things the model cannot
# work out for itself — that nothing arrived, that this is not proof the press
# failed, and what to do instead of assuming it did.
NO_FILE_YET = (
    "no file arrived from that press. That is NOT proof it failed: a site that "
    "prepares an export or a document does it in the background and publishes "
    "it later — on a downloads/exports page of its own, or by email. Look for "
    "where it will appear, or press it again only if the page says nothing is "
    "pending. Do NOT fall back to scraping the page for what the file holds "
    "without saying that is what you are doing."
)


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

# A dropdown's options are not the page. An airport picker is 312 of them and a
# country-code picker is 250, and inlining that spends the control budget on
# data the model does not need until the moment it chooses — on qatarairways.com
# it pushed 51 real controls off the end of the list (#245). Up to this many are
# shown, because a yes/no/maybe select is better read than counted.
CHOICE_INLINE_MAX = 8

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


def strip_option_floods(text: str, floods: list[dict[str, Any]]) -> str:
    """Take a long dropdown's options back out of the page text.

    The whole contiguous block, replaced by a count — never line by line, which
    would also delete the legitimate line elsewhere on the page that happens to
    read "Poland". A block that does not match exactly is left alone, so the
    worst this can do is nothing."""
    for flood in floods:
        block = str(flood.get("text") or "")
        if not block or block not in text:
            continue
        name = str(flood.get("name") or "")
        count = int(flood.get("count") or 0)
        named = f" '{name}'" if name else ""
        text = text.replace(
            block, f"[dropdown{named}: {count} options — see the control list]", 1
        )
    return text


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

# A tile smaller than this keeps no name and never collapses: naming a
# ten-word block spends more than it could ever save, and collapsing one
# hides content for a rounding-error gain.
SECTION_MIN_CHARS = 200

# How many tiles one page may become. A bound against pathological DOMs, not a
# target; past it the rest of the page rides the last anonymous tile.
SECTIONS_MAX = 60


@dataclass
class Section:
    """One tile of a page: what the page calls it ("" = anonymous), what it
    says, and the numbers of the controls that live inside it — the third
    fact is what lets a section-addressed read arrive with ITS controls
    (#361 slice 4). `ns` empty means unmapped, never "no controls": the map
    is collected only after enumeration has tagged the page."""

    name: str
    text: str
    ns: list[int] = field(default_factory=list)

    def label(self) -> str:
        """How the model refers to it: its name, or its own first line."""
        if self.name:
            return self.name
        first = next(
            (line for line in self.text.splitlines() if line.strip()), ""
        )
        return first[:60]


def sections_from(tiles: list[dict[str, Any]]) -> list[Section]:
    """The JS tiles as sections: consecutive anonymous tiles merged, names on
    tiles too small to be worth one dropped. Split from the walk so the rules
    are testable without a browser."""
    sections: list[Section] = []
    for tile in tiles:
        name = str(tile.get("name") or "")
        text = str(tile.get("text") or "").strip()
        ns = [int(n) for n in (tile.get("ns") or [])]
        if not text:
            continue
        if len(text) < SECTION_MIN_CHARS:
            name = ""
        if not name and sections and not sections[-1].name:
            sections[-1].text += "\n" + text
            sections[-1].ns.extend(ns)
            continue
        sections.append(Section(name=name, text=text, ns=ns))
    return sections


def sections_tally(sections: list[Section]) -> dict:
    """How much of this page the walk could NAME, for the trace (#361).

    The number that decides whether per-site structure memory has a customer:
    content named proactively on first sight needs no store, content that
    only repetition can identify might. Measured 2026-09-06 on lot.com,
    wikipedia, github and allegro: 87-99% of content chars arrived named, so
    the store stayed deferred — these counters are what re-opens the question
    if organic browsing disagrees."""
    named = [s for s in sections if s.name]
    anon = [s for s in sections if not s.name]
    return {
        "named": len(named),
        "anon": len(anon),
        "named_chars": sum(len(s.text) for s in named),
        "anon_chars": sum(len(s.text) for s in anon),
    }


def sections_render(sections: list[Section]) -> str:
    """The page text a tiled snapshot carries: each named section under its
    marker line. The markers ride the TEXT — they are what tells the model the
    page has structure — but a renderer that collapses never re-parses them
    back out: `Snapshot.sections` is the authority, so a page whose own text
    contains a line shaped like a marker forges nothing."""
    parts = []
    for section in sections:
        parts.append(
            f"[section: {section.name}]\n{section.text}"
            if section.name
            else section.text
        )
    return "\n".join(parts)


def find_section(sections: list[Section], asked: str) -> Section | None:
    """The section the model asked for, matched the way `choose` matches: the
    exact address first, then folded. Never fuzzy — the miss ANSWER is the
    index the model needed, and a guess would silently hand it the wrong part
    of the page.

    Matched on `label()`, not `name`, because the label is what the INDEX
    prints: an anonymous section is advertised by its first line, and a
    resolver that only knew names refused exactly the address it had just
    handed out — the model asked twice, verbatim as printed, and was told
    "ask for one of those" both times (#365). One authority for what a
    section is called, on both sides of the round trip."""
    for section in sections:
        if section.label() == asked:
            return section
    wanted = fold(asked)
    if not wanted:
        return None
    hits = [s for s in sections if fold(s.label()) == wanted]
    if len(hits) == 1:
        return hits[0]
    hits = [s for s in sections if wanted in fold(s.label())]
    return hits[0] if len(hits) == 1 else None


# A control reference in rendered text, reduced back to its bare label. The
# per-render nonce inside it must never reach a content hash (#364) — it
# changes every session, so a section carrying one would never match itself
# and collapse would die — and the elided `→ destination` is display context,
# not content identity. `[Pobierz](press:c7·ab12) → eon.example/d` → `Pobierz`.
_REF_MARKUP_RE = re.compile(r"\[([^\]]*)\]\(press:c\d+[^)]*\)(?: → \S+)?")


def _plain_of(text: str) -> str:
    return _REF_MARKUP_RE.sub(r"\1", text)


def section_key(text: str) -> str:
    """Content identity for one section — what licenses a collapse. Exact
    modulo trailing whitespace: a similarity judgement would be a channel for
    a page to hide a change inside a "mostly the same" block. References are
    reduced to their labels first, so the identity is the section's CONTENT
    and not its per-render reference nonces."""
    stripped = _plain_of(text)
    normalized = "\n".join(line.rstrip() for line in stripped.splitlines()).strip()
    return hashlib.sha256(normalized.encode("utf-8", "replace")).hexdigest()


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


def scroll_note(result: dict[str, Any], *, up: bool) -> str:
    """What the scroll OBSERVED, never what it hoped — the two zero-move facts
    kept apart so the model does not scroll a wall forever.

    `moved` pixels is the fact; `atEnd` distinguishes "no more this way" from
    "nothing here scrolls". The new content itself arrives in the snapshot's
    change report, so this says only what the gesture DID, not what it found."""
    way = "up" if up else "down"
    if not result.get("found"):
        return (
            f"nothing on this page scrolls {way} — there is no more to load "
            "this way."
        )
    where = str(result.get("name") or "a region")
    moved = int(result.get("moved") or 0)
    if moved == 0:
        if result.get("atEnd"):
            return (
                f"'{where}' is already at the {'top' if up else 'bottom'} — "
                "there is nothing further this way."
            )
        return (
            f"'{where}' did not move — nothing more loaded this way. Do not "
            "scroll it again expecting a different result."
        )
    end = " (and it is now at the end this way)" if result.get("atEnd") else ""
    return f"aish scrolled '{where}' {way}{end}; anything new is below."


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


# Every value `declares` may carry. The page chooses WHICH of these is said and
# never the string that says it, so nothing page-authored rides the record.
_DECLARED: dict[str, tuple[Any, ...]] = {
    "expanded": ("true", "false", "other"),
    "haspopup": ("true", "menu", "listbox", "tree", "grid", "dialog", "other"),
    "pressed": ("true", "false", "other"),
    "href": ("absent", "empty", "fragment", "javascript", "address"),
    "controls": (True,),
    "summary": (True,),
}


def declared(raw: Any) -> dict:
    """The enumeration's `declares`, with anything outside the closed set
    dropped — the page is the other party to this record."""
    if not isinstance(raw, dict):
        return {}
    return {
        key: value for key, value in raw.items()
        if key in _DECLARED and value in _DECLARED[key]
    }


def matched_words(name: str) -> list[str]:
    """Which entries of `_MUTATING_WORDS` this name contains — the scan
    `is_worded` makes, returning the words instead of the verdict. Read by the
    `pressed` record and by the gate's checkout re-card of a declared toggle
    (`_needs_its_own_card`), which only ever adds a card. Uncounted, so no
    vocabulary counter moves."""
    lowered = f" {name.lower()} "
    return [word for word in _MUTATING_WORDS if word in lowered]


def controls_from(found: list[dict[str, Any]]) -> list[Control]:
    """The JS result, as typed controls. Split out so the labelling rules are
    testable without a browser."""
    controls = []
    for raw in found:
        kind = str(raw.get("kind") or BUTTON)
        name = str(raw.get("name") or "")
        controls.append(
            Control(
                n=int(raw.get("n", 0)),
                kind=kind,
                name=name,
                detail=str(raw.get("detail") or ""),
                mutating=is_mutating(
                    name,
                    kind,
                    submits=bool(raw.get("submits")),
                    navigates=bool(raw.get("href")),
                    method=str(raw.get("method") or ""),
                    in_widget=bool(raw.get("in_widget")),
                    widget_form=bool(raw.get("widget_form")),
                    in_modal=bool(raw.get("in_modal")),
                    discloses=discloses(declared(raw.get("declares"))),
                ),
                worded=says_it_commits(
                    name,
                    submits=bool(raw.get("submits")),
                    in_widget=bool(raw.get("in_widget")),
                    # The same `href` `mutating` reads, one line up: the
                    # enumeration's own answer to "does pressing this GO
                    # somewhere", never the kind the page called it.
                    navigates=bool(raw.get("href")),
                    widget_form=bool(raw.get("widget_form")),
                    in_modal=bool(raw.get("in_modal")),
                    discloses=discloses(declared(raw.get("declares"))),
                ),
                disabled=bool(raw.get("disabled")),
                submits=bool(raw.get("submits")),
                option=bool(raw.get("option")),
                navigates=bool(raw.get("href")),
                form=str(raw.get("form") or ""),
                sends_to=str(raw.get("sends_to") or ""),
                widget_form=bool(raw.get("widget_form")),
                in_modal=bool(raw.get("in_modal")),
                row=[str(line) for line in (raw.get("row") or [])][:ROW_LINES_MAX],
                focus_row=bool(raw.get("focus_row")),
                declares=declared(raw.get("declares")),
                reveal=str(raw.get("reveal") or ""),
                revealer=str(raw.get("revealer") or ""),
            )
        )
    return address_controls(controls)


# A control the page gave no words to is addressed by its number, and the hash
# is what keeps that out of the namespace of real labels — plenty of pages have
# a button that says "12".
def _numbered(n: int) -> str:
    return f"#{n}"


def address_controls(controls: list[Control]) -> list[Control]:
    """Give every control the name the model will ask for it by, in place.

    **A control is addressed by what it SAYS, not by where it sits.** The
    numbering was positional and re-derived on every pass, so the same button
    was [13] and then [15]; worse, `browse_act(target=15)` is what the owner
    reads on the approval card and in the trace, and no human can review "click
    15". He reviews `click "Szukaj"` the same way he decides to press it
    himself — by reading the label — so the address IS the label. A name also
    survives the SPA re-render that renumbering never did.

    Duplicates are the whole difficulty, and they come in two kinds. Two nodes
    saying the same thing AND pointing at the same place are one control wearing
    two DOM elements — the mobile copy and the desktop copy of one nav link,
    which is most of them — so they share the address and either will do. Two
    that say the same thing and go somewhere DIFFERENT are genuinely two
    controls, and get an ordinal (`'Szukaj #1'`, `'Szukaj #2'`) on top of the
    `detail` already on their line. The ordinal is deliberately part of the
    address rather than a separate argument: it is one string the model copies
    back, and one string the card can print."""
    groups: dict[str, list[Control]] = {}
    for control in controls:
        base = (control.name or "").strip() or _numbered(control.n)
        control.address = base
        groups.setdefault(fold(base), []).append(control)
    for members in groups.values():
        if len(members) < 2:
            continue
        if len({(c.kind, c.detail) for c in members}) == 1 and not any(
            c.row for c in members
        ):
            continue  # one control, several nodes: any of them does the job
        keys = [_row_key(c) for c in members]
        # The LABEL stays the prefix — it is what the control DOES, and a row
        # digest without it reads like a fact about the page rather than a
        # button. What follows it is what tells this row from the next one, so
        # the model asks for 'Wybierz — 07:45' the way a person would say it.
        # An ordinal is the fallback for when nothing distinguishes them, not
        # the default.
        if all(keys) and len(set(keys)) == len(keys):
            for control, key in zip(members, keys, strict=True):
                control.address = f"{control.address} — {key}"
            continue
        for ordinal, control in enumerate(members, start=1):
            control.address = f"{control.address} #{ordinal}"
    return controls


def _row_key(control: Control) -> str:
    """The shortest thing that tells this control's row from its neighbours."""
    for line in control.row:
        said = line.strip()
        if said:
            return said[:ROW_KEY_CHARS].strip()
    return ""


@dataclass
class Resolution:
    """Which control the model meant, or why that could not be settled."""

    control: Control | None = None
    problem: str = ""
    # The ask matched SEVERAL controls — a loud, final answer carrying the
    # candidates. Carried as a fact rather than sniffed out of the sentence,
    # because the two-tier resolve must stop on it: an ambiguity among
    # visible controls is not a license to go looking in the hidden ones.
    ambiguous: bool = False


def _origin_path(url: str) -> str:
    """A URL reduced to origin + path, query and fragment dropped.

    The granularity a destination is COMPARED at across renders: a link that
    now points at a different page or endpoint has moved somewhere the owner
    did not approve, and that is worth refusing; a link whose only change is a
    rotating token or tracking parameter in the query has NOT, and refusing it
    would be the false-refusal Fable's review warned of. Origin+path is the
    line between the two. Non-http detail (a field's "currently: …") passes
    through verbatim, so two such controls still compare equal when unchanged."""
    if not url.startswith(("http://", "https://")):
        return url
    return url.split("?", 1)[0].split("#", 1)[0]


_POSITIONAL_ADDRESS = re.compile(r"(^#\d+$)|( #\d+$)")


def _is_positional_address(address: str) -> bool:
    """Is this address a SEAT rather than a name — `#12` (a control the page
    gave no words to) or a `… #2` ordinal (identical labels the row could not
    tell apart)? Those are assigned by position (`address_controls`), so they
    are stable within one render and meaningless across renders. A
    content-derived `label — rowkey` address is NOT positional: the row is what
    distinguishes it, and that survives a re-render."""
    return bool(_POSITIONAL_ADDRESS.search(address or ""))


def control_identity(control: Control) -> dict:
    """What a control WAS when it was shown, for recognising it on a later page.

    Not a hash and not the seat number: the durable `address` the reference
    resolves BY, plus the facts that say a live control at that address is the
    SAME control and not a different one the page has since drawn in its place —
    its kind, and where it goes (origin+path only, so a rotating query token is
    not a change). The row is already inside the address for a duplicate, so it
    is not repeated here."""
    return {
        "address": control.address,
        "kind": control.kind,
        "to": _origin_path(control.detail) if control.navigates else "",
    }


def identity_matches(control: Control, recorded: dict) -> bool:
    """Is the live control the SAME one the reference was recorded against?

    Address is already how it was found, so this asks only the two things a
    re-render can change under a stable address: the KIND (a link became a
    button, a button became a password field) and the DESTINATION at origin+path
    (the row's DOM node reused for a different link). A change in either is the
    page having moved a different control into this one's place — refused, never
    pressed."""
    if control.kind != recorded.get("kind"):
        return False
    return (_origin_path(control.detail) if control.navigates else "") == recorded.get(
        "to", ""
    )


def resolve(controls: list[Control], target: Any) -> Resolution:
    """Find the control the model asked for by name.

    A ladder, tightest first, stopping at the first rung that yields exactly
    one — the same shape as `match_option`, and deliberately NOT fuzzy for the
    same reason: an edit-distance match silently picks, and the thing being
    picked here is a button that may spend money.

    Numbers still resolve. They are what a nameless icon is addressed by, they
    are what older sessions and the tests speak, and refusing them would turn a
    working call into a round trip for nothing."""
    asked = str(target if target is not None else "").strip()
    if not asked:
        return Resolution(problem="say which control, by the name in the list")
    if not controls:
        return Resolution(problem="this page has no controls listed")

    wanted = fold(asked)
    ladder = (
        [c for c in controls if c.address == asked],
        [c for c in controls if fold(c.address) == wanted],
        [c for c in controls if c.name == asked],
        [c for c in controls if fold(c.name) == wanted],
    )
    for hits in ladder:
        settled = _one_of(hits)
        if settled is not None:
            return Resolution(control=settled)
        if hits:
            return Resolution(problem=_ambiguous(asked, hits), ambiguous=True)

    digits = asked.lstrip("#")
    if digits.isdigit():
        for control in controls:
            if control.n == int(digits):
                return Resolution(control=control)
        # NOT a dead end: on a results page the distinguishing thing about a row
        # is very often a number — a price, a flight number, a time — so a bare
        # "640" is far more likely to mean that row than a control that no
        # longer exists. Fall through to the row match rather than refusing.

    # The row is what a repeated control is actually told apart by, so it is
    # searched with the address and not instead of it.
    loose = [
        c for c in controls
        if wanted and wanted in fold(" ".join([c.address, *c.row]))
    ]
    settled = _one_of(loose)
    if settled is not None:
        return Resolution(control=settled)
    if loose:
        return Resolution(problem=_ambiguous(asked, loose), ambiguous=True)
    if digits.isdigit():
        return Resolution(
            problem=f"there is no control {asked!r} on this page any more"
        )
    return Resolution(
        problem=f"no control on this page is called {asked!r}. This page has: "
        f"{_addresses(controls)}."
    )


def pressed_record(control: Control) -> dict:
    """What was pressed, as the trace's `pressed` — off the LIVE control the act
    resolved, so the record states the fact the number never could: which
    control the press became. The label is the durable `address`; a link's
    destination is elided the way the control line elides it."""
    record: dict = {"n": control.n, "kind": control.kind, "label": control.address}
    if control.navigates and control.detail.startswith(("http://", "https://")):
        record["to"] = re.sub(r"^https?://", "", short_detail(control.detail))
    # The facts the press gate reads about this control, never its verdict:
    # absent means false / none.
    if control.worded:
        record["worded"] = True
    if words := matched_words(control.name):
        record["words"] = words
    if control.submits:
        record["submits"] = True
    if control.declares:
        record["declares"] = dict(control.declares)
    return record


def act_needle(target: Any) -> str:
    """What act-time enumeration may narrow by when the model named `target` —
    the target itself, unless it is a bare number, which narrows by NOTHING.

    The needle is a substring match over every control's name, href and row,
    and it decides which controls the cap buys AND the order they are numbered
    in (`wanted.concat(rest)` in `CONTROLS_JS`). A name-needle hoists the very
    control being sought, so it is safe and useful. A NUMBER-needle hoists
    every invoice row, date and price that happens to contain those digits,
    renumbering the page — so asking for control 17 moved control 17, and the
    press landed on its neighbour with nothing said (the Ananasowa mis-press,
    session-20260908-141833: `press:c17` = "Garaż Bluszczańska" was pressed as
    the account switch and the site switched to "Ananasowa", the control one
    position earlier). A digits target still RESOLVES by the number rung in
    `resolve`; it just may not reorder the list it is resolved against."""
    asked = str(target if target is not None else "").strip()
    if asked.lstrip("#").isdigit():
        return ""
    return asked


def resolve_two_tier(
    controls: list[Control], revealable: list[Control], target: Any
) -> Resolution:
    """The visible list first, the revealable list only when it says nothing.

    VISIBLE ALWAYS WINS — the tie rule that keeps #347's regressions closed: a
    hidden twin must never stand in for the control that works today. An
    ambiguity among visible controls is final (going on to the hidden list
    would answer a question the loud refusal already asked the model), and a
    name found in neither list gets the visible list's refusal, which is the
    one that names what IS pressable."""
    found = resolve(controls, target)
    if found.control is not None or found.ambiguous or not revealable:
        return found
    second = resolve(revealable, target)
    if second.control is not None or second.ambiguous:
        return second
    return found


# Inline control references (#364). The page's controls are shown IN PLACE in
# the reading — `[Pobierz e-fakturę](press:c7·<nonce>)` right in the invoice
# row — because a control divorced from its position is a control the model
# (and the owner) cannot tell from the row beside it. The marker is a markdown
# link whose target is NOT a real URL: it is a reference that only aish can
# resolve, so the model cannot feed it to read_url to slip the session, and
# the `press:` scheme bounces off the http/https-only fetch guard for free.
#
# The nonce is the safety. It is minted per browse view, never appears in the
# page's own HTML (the page is captured before aish assigns references), so a
# hostile page physically cannot print a valid reference — a forged
# `[Zapłać](press:c3)` in the page's own prose has the wrong nonce and is
# refused, not pressed. That is the inversion #364 turns on: putting controls
# INTO the untrusted text is safer than the detached footer, because forgery
# goes from plausible to impossible.
MARK = "\ue000"
_SENTINEL_RE = re.compile(MARK + r"(\d+)" + MARK)
# The middle dot separates the control number from the nonce — a character the
# model will not confuse for part of either, and one no address carries.
_REF_SEP = "·"
_REF_RE = re.compile(r"press:c(\d+)(?:" + _REF_SEP + r"([0-9a-f]+))?")


def press_ref(n: int, nonce: str) -> str:
    """The reference token for control `n` in a render stamped `nonce`."""
    return f"press:c{n}{_REF_SEP}{nonce}"


def parse_ref(target: str) -> tuple[int, str] | None:
    """`(n, nonce)` if the target names a control by reference, else None.

    Accepts the bare token `press:c7·ab12` and the whole markdown link
    `[label](press:c7·ab12)` — the model may copy back either."""
    match = _REF_RE.search(target or "")
    if not match:
        return None
    return int(match.group(1)), (match.group(2) or "")


def _inline_detail(control: Control) -> str:
    """What follows an inline reference so the KIND is not lost (#364): a link
    shows where it goes, a choice/field/check says it is one — otherwise the
    model reads `[kraj](press:c5)` and cannot tell it takes `action=choose`.
    Kept OUTSIDE the `[label](ref)` so the label stays the control's real name
    and the chip renders it alone."""
    if control.navigates and control.detail.startswith(("http://", "https://")):
        # Origin+path, scheme dropped — "where does this go" the way a person
        # reads a link, elided so a tracking query cannot dominate.
        return " → " + re.sub(r"^https?://", "", short_detail(control.detail))
    if control.kind == CHOICE:
        return f" (choice — {short_detail(control.detail)})" if control.detail else " (choice)"
    if control.kind == FIELD:
        return f" ({control.detail})" if control.detail else " (field)"
    if control.kind in (CHECK,):
        return f" ({control.detail})" if control.detail else " (checkbox)"
    if control.kind == PASSWORD:
        return " (password)"
    return ""


def substitute_controls(
    marked: str, controls: list[Control], nonce: str
) -> tuple[str, set[int]]:
    """Sentinels → inline references, for what the MODEL and owner read.

    Each `\\ue000n\\ue000` becomes `[label](press:cn·nonce)`, plus ` → dest`
    for a real navigation so the destination stays visible as context (never
    as the handle — the handle is the reference, which cannot be fetched).
    Returns the text and the set of control numbers that were placed inline,
    so the caller knows which ones still need the overflow list."""
    by_n = {c.n: c for c in controls}
    inlined: set[int] = set()

    def _repl(match: re.Match[str]) -> str:
        n = int(match.group(1))
        control = by_n.get(n)
        if control is None:
            # A control that left the page between enumeration and this
            # render: drop the marker rather than point at nothing.
            return ""
        inlined.add(n)
        label = control.name or _numbered(n)
        return f"[{label}]({press_ref(n, nonce)}){_inline_detail(control)}"

    return _SENTINEL_RE.sub(_repl, marked), inlined


def strip_controls(marked: str, controls: list[Control]) -> str:
    """Sentinels → the plain label, for section keys and the coverage floor —
    the reference and its per-render nonce must never reach a content hash, or
    a section would never match itself twice and collapse would die."""
    by_n = {c.n: c for c in controls}

    def _repl(match: re.Match[str]) -> str:
        control = by_n.get(int(match.group(1)))
        return control.name if control else ""

    return _SENTINEL_RE.sub(_repl, marked)


def resolve_ref_or_name(
    controls: list[Control],
    revealable: list[Control] | None,
    target: Any,
    ledger: dict[str, dict[int, dict]] | None,
) -> Resolution:
    """Resolve a `browse_act` target that may be an inline REFERENCE or a name.

    The one resolver the gate, the echo and the call all use (#364 safety
    fix): a `press:cN·nonce` reference is validated and turned into its control
    HERE, so a control pressed by reference is seen by the approval gate
    exactly as one pressed by name.

    **A reference does not name a SEAT on the current page; it names a control
    aish once SHOWED.** The number `cN` shifts every time the page is redrawn
    (a menu opens, a banner loads), and because a `browse_act` reply shows only
    what CHANGED, a model holding `press:c17` from an earlier render is never
    told c17 now means a different control — so pressing c17 landed on its
    neighbour, silently (session-20260908-141833: "Garaż" became "Ananasowa").
    The `ledger` closes that: the per-render nonce identifies WHICH render the
    reference came from, and `ledger[nonce][n]` is the identity aish wrote down
    for that control THEN. Resolution looks that identity up, finds it on the
    page as it is NOW by its durable address, and confirms the live control is
    still that same control — pressing it, or refusing with a fresh page if it
    is gone or a different control has taken its place. A reference whose nonce
    is unknown — never shown, too old to still be in the ledger, or forged by
    the page into its own untrusted text — resolves to nothing and is refused.

    (The nonce remains the forgery defence it was: it never appears in any
    page's HTML, so a page cannot print a valid reference. It is now minted per
    RENDER rather than per session, which is what lets `(nonce, n)` name one
    control in one render unambiguously; the cross-render lifetime that used to
    live on the session nonce now lives in the ledger, which retains the last
    several renders.)"""
    ref = parse_ref(str(target if target is not None else ""))
    if ref is None:
        return resolve_two_tier(controls, revealable or [], target)
    n, ref_nonce = ref
    ledger = ledger or {}
    recorded = ledger.get(ref_nonce, {}).get(n) if ref_nonce else None
    if recorded is None:
        return Resolution(
            problem=(
                "that control reference is not from a page aish has shown you "
                "(its code is unknown or too old). Read the page again and use "
                "a reference or label from what it shows now."
            )
        )
    address = recorded["address"]
    # A reference to a control the page gave NO NAME of its own — its address is
    # a seat (`#12`) or an ordinal (`Wybierz #2`) assigned by position — has no
    # meaning on a LATER render: nothing the control says can tell it from the
    # neighbour that now holds the seat, which is exactly the mis-press this fix
    # exists to end (an edit icon and a delete icon in one row differ only by
    # order). On the render it was SHOWN (its nonce is the newest in the ledger)
    # the seat is authoritative and it resolves; from an older render it is
    # refused, never resolved to whatever now sits there.
    current_nonce = next(reversed(ledger), None)
    if _is_positional_address(address) and ref_nonce != current_nonce:
        return Resolution(
            problem=(
                "that control had no name of its own, so a reference to it from "
                "an earlier view cannot be matched to the page as it is now. "
                "Read the page again and press it from what it shows."
            )
        )
    # Find the control the reference NAMED on the page as it is now, by the
    # address recorded when it was shown — never by re-counting to seat N.
    live = resolve_two_tier(controls, revealable or [], address)
    if live.control is None:
        # Ambiguous or gone: carry the two-tier refusal when it has one, else
        # say plainly that the named control is no longer here.
        if live.ambiguous:
            return live
        return Resolution(
            problem=(
                f"the control that reference named ({address!r}) is not on the "
                "page any more. Read the page again and act on what it shows."
            )
        )
    if not identity_matches(live.control, recorded):
        return Resolution(
            problem=(
                f"the control that reference named ({address!r}) is not the one "
                "there now — the page has changed under it. Read the page again "
                "and act on what it shows."
            )
        )
    return Resolution(control=live.control)


def _one_of(hits: list[Control]) -> Control | None:
    """The single control these hits are, or None if they are several.

    Controls sharing an ADDRESS are one control the page drew twice — the
    mobile copy and the desktop copy of one nav link — and `address_controls`
    has already decided that. Asking the model to choose between two spellings
    of the same word is a question with no right answer."""
    if not hits:
        return None
    return hits[0] if len({c.address for c in hits}) == 1 else None


def _ambiguous(asked: str, hits: list[Control]) -> str:
    return (
        f"{asked!r} matches {len(hits)} controls — {_addresses(hits)}. "
        "Say which one, exactly as it is written."
    )


def _addresses(controls: list[Control]) -> str:
    shown = ", ".join(repr(c.address) for c in controls[:CANDIDATES_SHOWN])
    left = len(controls) - CANDIDATES_SHOWN
    return shown if left <= 0 else f"{shown}, and {left} more"


# How many steps one batch may carry. A flight search is eight; past this the
# card stops being a thing anyone reads on a phone, and the answer is better
# anyway — fill in one batch (no approval needed, nothing is committed), then
# submit in another.
BATCH_MAX_STEPS = 15

# What one step of a batch does. `fill` is the compound verb and the reason the
# batch is worth building: type, wait for the page to answer, and press the
# option that matches — because on the form this was built for, a destination
# box is not a text field. It opens a list that does not exist until the typing
# has happened, so the model CANNOT name that option up front, and a batch of
# flat primitives dies on the second step forever.
FILL = "fill"
BATCH_VERBS = (FILL, "date", "choose", "check", "click")


@dataclass
class Step:
    """One thing a batch does, as the model composed it."""

    target: str
    do: str = FILL
    value: str = ""
    control: Control | None = None


@dataclass
class Batch:
    """A validated batch, or the reason it is not one."""

    steps: list[Step] = field(default_factory=list)
    problem: str = ""

    def card(self, host: str) -> str:
        """What the owner is asked to approve — every value, in order, in the
        page's own words.

        This is MORE oversight than the single calls it replaces, not less, and
        that is the argument for the whole feature: typing has never been
        mutating (`is_mutating` — nothing is committed until something is
        pressed), so today a twenty-field form is twenty unseen auto-approved
        keystrokes and one card that does not say what it is about to send."""
        lines = []
        for step in self.steps:
            control = step.control
            said = control.address if control is not None else step.target
            if step.do == "click":
                lines.append(f"press {said!r}")
            elif step.do == "check":
                lines.append(f"tick {said!r}")
            else:
                lines.append(f"{said!r} ← {_shown(step.value)}")
            if control is not None and (row := control.row_note()):
                lines[-1] += f"  ({row})"
        return f"fill in this form on {host} and send it:\n  " + "\n  ".join(lines)


# A value long enough to be a paragraph is not reviewable on a card, and
# truncating it silently would make the card a worse record than no card.
CARD_VALUE_CHARS = 60


def masked(value: str) -> str:
    """A declared value replaced by its NAME, or the value unchanged (#343).

    **One masker, because there are two card renderers and only one of them had
    it.** `_shown` covers the batch card's steps; `form_note` covers what a form
    is HOLDING and what aish typed and is about to send — and that second note
    printed his home address, in full, into the press card, which IS the
    approval record. So the leak the first mask closed was still open one clause
    down: type the address (card 1, masked), press submit as its own call (card
    2, verbatim). Both renderers go through here now.

    **Partial by construction, and this says so.** It replaces a field whose
    value matches on its own; an address split across street, postcode and city
    renders each fragment as itself, even though the fence fires on the three
    together. Masking a field because some OTHER field completes a match was
    rejected — it would hide values he actually has to check."""
    if said := secrets.personal_matches(value):
        return f"[your {secrets.personal_words(said)}]"
    return value


def _shown(value: str) -> str:
    """One typed value as the card renders it.

    **A value the owner DECLARED as his own is shown by its NAME (#343).** The
    card is the approval record, so a batch card drawn for some other reason —
    a worded submit, a commit-evidence page — would otherwise write his home
    address into the log verbatim, which is the leak the declared-value fence
    exists to prevent, moved from somebody's server onto his own disk. `[your
    home address]` is also the more glanceable thing: he does not need to
    proof-read his own address, he needs to see which field it is going in.

    **The mask is PARTIAL by construction and this says so.** It replaces a
    field whose value matches on its own; an address split across street,
    postcode and city matches only as the concatenation, and each fragment
    renders as itself. Masking the whole batch on a whole-batch match was
    rejected — it would hide the values he actually needs to check."""
    if (hidden := masked(value)) != value:
        return hidden
    if len(value) <= CARD_VALUE_CHARS:
        return repr(value)
    return f"{value[:CARD_VALUE_CHARS]!r} + {len(value) - CARD_VALUE_CHARS} more chars"


def _step_asked(raw: dict) -> Step:
    """One step as the MODEL wrote it, before the page is consulted.

    Shared by `plan_batch` and `typed_values` so there is one reading of what a
    step says. A fence that parsed these arguments its own way would be
    answering about a slightly different batch than the one that runs — and the
    aliases are exactly where that drifts: `do` is also spelled `action`, and a
    step's value is also spelled `text`."""
    return Step(
        target=str(raw.get("target", "") or ""),
        do=str(raw.get("do") or raw.get("action") or FILL).lower(),
        value=str(raw.get("value", "") or raw.get("text", "") or ""),
    )


# The verbs that put a MODEL-SUPPLIED value into the page. `choose` picks an
# option the page itself wrote, and `click`/`check` type nothing at all — so
# neither can carry a value the never-list is about. `date` is here because a
# field that opens no picker is typed as an ISO date like any other value.
TYPING_VERBS = (FILL, "date")


def typed_values(name: str, args: dict) -> list[tuple[str, str]]:
    """Every (control as the model named it, value) this call would TYPE.

    **The other half of the one fence (#310), and the half that made it one.**
    `browse_fill` and `browse_act(action="type")` are the only two ways a
    model-supplied value reaches a page, and they took different gate branches,
    so the never-list was enforced on one of them. Reading both here means the
    fence is asked once, about the ACT, before either branch is chosen —
    identical refusal, identical unapprovable outcome, by construction rather
    than by two call sites kept in step.

    **It consults nothing about the page**, not even whether the target
    resolves to a control. That is the property, not an economy: `refuses_to_type`
    reads what aish is about to send, so a value must not become typeable
    because the page moved, because a label was rewritten, or because the model
    named a control that is no longer there. The name comes back exactly as the
    model wrote it, which is what the refusal says out loud."""
    if name == "browse_fill":
        asked = args.get("steps")
        if not isinstance(asked, list):
            return []
        steps = [_step_asked(raw) for raw in asked if isinstance(raw, dict)]
        return [(step.target, step.value) for step in steps if step.do in TYPING_VERBS]
    if name == "browse_act" and str(args.get("action", "") or "") == "type":
        return [(str(args.get("target", "") or ""), str(args.get("text", "") or ""))]
    return []


def plan_batch(controls: list[Control], asked: list[Any]) -> Batch:
    """Read a batch and decide whether it may be offered at all.

    **At most ONE step may need approval, and it must be LAST.** The rule is
    not card hygiene, it is abort semantics: with the only committing step at
    the end, a batch that dies at step 7 of 20 has sent nothing. A mutating
    step in the middle turns every partial failure into a half-committed form,
    which is a state neither the owner nor the model can reason about.

    **Re-running is cheap but NOT always idempotent, and the difference is the
    date verb.** Typing is: `_type` overwrites, so the same fill twice is one
    fill. Pressing a day cell is not — a range picker takes the first press as
    the START of a range and the second as its END, so a retried batch does not
    begin again, it continues. A stopped batch that had already set a date says
    so rather than letting the model compose its retry against a widget state
    nothing told it about.

    A password field refuses the WHOLE batch and never draws a card, exactly as
    a single action does. There is no yes that makes it a good idea."""
    if not asked:
        return Batch(problem="say what to fill in — a batch needs at least one step")
    if len(asked) > BATCH_MAX_STEPS:
        return Batch(
            problem=(
                f"{len(asked)} steps is more than one card can honestly show "
                f"(limit {BATCH_MAX_STEPS}). Fill the form in smaller batches — "
                "filling needs no approval — then send it in its own call."
            )
        )
    steps: list[Step] = []
    for index, raw in enumerate(asked, start=1):
        if not isinstance(raw, dict):
            return Batch(problem=f"step {index} is not an object with a target")
        step = _step_asked(raw)
        if step.do not in BATCH_VERBS:
            return Batch(
                problem=f"step {index}: {step.do!r} is not one of {', '.join(BATCH_VERBS)}"
            )
        found = resolve(controls, step.target)
        if found.control is None:
            return Batch(problem=f"step {index}: {found.problem}")
        step.control = found.control
        if found.control.kind == PASSWORD:
            return Batch(
                problem=(
                    f"step {index} is a password field, and aish never types "
                    "passwords — nothing in this batch was done. Tell the user "
                    "to sign in themselves with /browser."
                )
            )
        steps.append(step)
    committing = [
        i for i, step in enumerate(steps)
        if step.control is not None and step.control.mutating
    ]
    if len(committing) > 1:
        return Batch(
            problem=(
                "a batch may carry only ONE step that needs approval; this one "
                f"has {len(committing)}. Do them in separate calls, so the user "
                "sees the page each one acts on."
            )
        )
    if committing and committing[0] != len(steps) - 1:
        early = steps[committing[0]].control
        return Batch(
            problem=(
                f"{(early.address if early else '?')!r} needs approval, so it "
                "must be the LAST step — otherwise a batch that fails halfway "
                "leaves the form half-sent. Put it at the end, or in its own call."
            )
        )
    return Batch(steps=steps)


def batch_is_mutating(batch: Batch) -> bool:
    return any(step.control is not None and step.control.mutating for step in batch.steps)


# Month names as STEMS, Polish and English in one table, because a picker
# writes "7 września 2026" or "7 September 2026" and the stem is what both
# spellings and every inflection share (września/wrzesień both start wrz).
# `mar` and `maj`/`may` collide across the two languages onto the same month,
# which is exactly why stems are safe here.
# What a language calls its twelve months, as stems: one tuple per month,
# January first. `None` means "only what aish itself holds" — see `month_of`.
Months = tuple[tuple[str, ...], ...] | None

_MONTH_STEMS = (
    ("sty", "jan"), ("lut", "feb"), ("mar",), ("kwi", "apr"), ("maj", "may"),
    ("cze", "jun"), ("lip", "jul"), ("sie", "aug"), ("wrz", "sep"),
    ("paz", "oct"), ("lis", "nov"), ("gru", "dec"),
)


# How short a month stem may be, and how long it is allowed to grow. Three is
# what Polish and English need; French needs four, because "juin" and "juillet"
# are one word until the fourth letter — which is the whole reason the length is
# DERIVED per language instead of chosen once.
STEM_MIN = 3
STEM_MAX = 12


def month_stems(names: list[str]) -> Months:
    """Twelve month names in one language → the shortest prefixes that tell them
    apart, one per month, or None if they cannot be told apart at all.

    **The language decides the length, not aish.** A fixed three letters is
    right for Polish (sty/lut/mar…) and WRONG for French, where `juin` and
    `juillet` collide until the fourth — and a collision here does not fail
    loudly, it silently reads June as July on somebody's trip. So the shortest
    length at which all twelve are distinct is computed, and a language where
    no length works contributes nothing rather than contributing a guess.

    Prefixes rather than whole names because pickers inflect: a Polish cell
    says "7 września" and the nominative is "wrzesień", so only a stem matches
    both. That is the same argument `_MONTH_STEMS` was built on; what is new is
    that the stem no longer has to be written down by hand."""
    folded = [fold(one) for one in names]
    if len(folded) != 12 or not all(folded):
        return None
    for length in range(STEM_MIN, STEM_MAX + 1):
        cut = [one[:length] for one in folded]
        if len(set(cut)) == 12:
            return tuple((one,) for one in cut)
    return None


def month_table(said: dict) -> Months:
    """Every language the page offered, merged into one stem table.

    A page is written in one language and its aria-labels are very often
    written in another, so this is a handful of locales and not a world atlas —
    which is what keeps the merged table free of the cross-language collisions
    a big one would collect."""
    if not isinstance(said, dict):
        return None
    merged: list[set[str]] = [set() for _ in range(12)]
    for names in said.values():
        stems = month_stems(list(names or []))
        if stems is None:
            continue
        for number, one in enumerate(stems):
            merged[number].update(one)
    if not any(merged):
        return None
    return tuple(tuple(sorted(one)) for one in merged)


def _month_by(text: str, table: tuple[tuple[str, ...], ...]) -> int | None:
    words = fold(text).replace(",", " ").split()
    for number, stems in enumerate(table, start=1):
        if any(word.startswith(stem) for word in words for stem in stems if stem):
            return number
    return None


def month_of(text: str, months: Months = None) -> int | None:
    """Which month does this text name, if any.

    A stem must START a word, never merely occur in one: "wrzesień" folds to
    "wrzesien", which CONTAINS "sie", so a substring test reads September as
    August. On a date step that is the difference between two months of the
    owner's trip.

    `months` is what the PAGE calls its months, asked of `Intl` in the page's
    own locale (see `monthNames` in `CALENDAR_JS`). It is added to the built-in
    Polish/English table, never a replacement for it — so the behaviour on
    every page aish already reads is unchanged, and a language aish has never
    heard of arrives without a code change.

    **Where the two disagree, neither wins.** A built-in stem matching one
    month while the page's own language says another is not a tie to be broken
    by ordering; it is aish not knowing, and the caller can say so. Every one
    of them refuses on None rather than pressing something."""
    mine = _month_by(text, _MONTH_STEMS)
    if months is None:
        return mine
    theirs = _month_by(text, months)
    if mine and theirs and mine != theirs:
        return None
    return mine or theirs


# A date, as much of one as could be read. A missing year is not a failure: a
# picker cell often says "7 września" with the year only in the grid's heading,
# and a match with an unknown year on one side is still a match.
@dataclass(frozen=True)
class Day:
    day: int
    month: int | None = None
    year: int | None = None

    def matches(self, other: Day) -> bool:
        """Same day, and same everything BOTH of us know."""
        if self.day != other.day:
            return False
        if self.month and other.month and self.month != other.month:
            return False
        return not (self.year and other.year and self.year != other.year)

    def complete(self) -> bool:
        return bool(self.month and self.year)


_ISO = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
_DMY = re.compile(r"\b(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?\b")
_YEAR = re.compile(r"\b(20\d{2})\b")
_DAY = re.compile(r"\b(\d{1,2})\b")


def read_date(text: str, months: Months = None) -> Day | None:
    """Read a date out of anything a page or a model writes.

    Tolerant on purpose and in one direction only: it will return a PARTIAL
    date rather than guess a whole one, because the caller can still match a
    partial safely — and the thing being matched is a day cell that feeds a
    submit."""
    text = (text or "").strip()
    if not text:
        return None
    iso = _ISO.search(text)
    if iso:
        return Day(int(iso.group(3)), int(iso.group(2)), int(iso.group(1)))
    named = month_of(text, months)
    if named:
        day = _DAY.search(text)
        year = _YEAR.search(text)
        if day:
            return Day(int(day.group(1)), named, int(year.group(1)) if year else None)
        return None
    dmy = _DMY.search(text)
    if dmy:
        said_year = dmy.group(3) or ""
        if len(said_year) == 2:
            said_year = f"20{said_year}"
        return Day(
            int(dmy.group(1)), int(dmy.group(2)), int(said_year) if said_year else None
        )
    bare = _DAY.fullmatch(text)
    if bare:
        # A cell that says only "7". Which month it belongs to has to come from
        # somewhere else, and `pick_day` will not press it until it does.
        return Day(int(bare.group(1)))
    return None


def months_on_show(
    cells: list[Cell], heading: str = "", months: Months = None
) -> list[tuple[int, int]]:
    """The (year, month) pairs the open picker is actually displaying, sorted.

    The heading is asked first and is usually enough. When it is not — an
    `ngb-datepicker` labels itself "Travel Dates" and puts the months in
    sub-headings it does not associate with the grid — the CELLS already know:
    each one states its own full date, which is what makes them pressable at
    all. Reading the span off them is the same fact from the same source, and
    it is what decides whether the month wanted is forwards or backwards.

    Deliberately a SPAN and not a single month: a range picker shows two at
    once, and "is November after what is on screen" has to mean after the LAST
    of them or the walk oscillates.

    **The cells are asked FIRST, and the heading is the fallback.** It was the
    other way round, on the reasoning that a heading is usually enough — but
    "the grid's accessible heading" is whatever `aria-labelledby` happens to
    point at, and on lot.com it points at the date FIELD's own label: *"Wybierz
    datę wylot z zakresu od 1 września 2026 do 28 sierpnia 2027"*. That parses,
    so the heading branch won, and it returned `[(2026, 8)]` — a month the
    picker was not showing and never would, CONSTANT across every hop. The walk
    then oscillated: with the span stuck in August, both `September 2026` and
    `December 2026` were "beyond" it, and pressing one then the other stepped
    forward and back until the grid signature repeated and the step gave up
    with *"the picker stopped changing"*.

    A cell states its own full date, which is what makes it pressable at all;
    a heading is a label about the grid. Where they disagree the cells are the
    evidence and the heading is a claim, so the heading is consulted only when
    the cells say nothing — and when the cells say nothing `pick_day` refuses
    anyway, which is why nothing is lost by demoting it."""
    seen = set()
    for cell in cells:
        found = cell.day(heading, months)
        if found and found.month and found.year:
            seen.add((found.year, found.month))
    if seen:
        return sorted(seen)
    month, year = read_month(heading, months)
    if month and year:
        return [(year, month)]
    return []


def read_month(text: str, months: Months = None) -> tuple[int | None, int | None]:
    """The month and year a picker's heading names — "wrzesień 2026", "September
    2026", "2026-09". A heading has no day, so `read_date` cannot read one."""
    text = (text or "").strip()
    if not text:
        return (None, None)
    year = _YEAR.search(text)
    month = month_of(text, months)
    if month is None:
        numeric = re.search(r"\b(20\d{2})[-/.](\d{1,2})\b", text)
        if numeric:
            return (int(numeric.group(2)), int(numeric.group(1)))
    return (month, int(year.group(1)) if year else None)


@dataclass
class Cell:
    """One day in an open picker, as the page describes it."""

    tag: int
    text: str = ""
    label: str = ""
    stamp: str = ""  # data-date and friends: machine-written, so trusted first
    disabled: bool = False
    # Where the owner could see it now. A TIE-BREAK between cells claiming the
    # same date, never a filter — a cell below the fold is perfectly pressable
    # and `_centre` scrolls to it.
    onscreen: bool = False

    def day(self, heading: str = "", months: Months = None) -> Day | None:
        """The date this cell IS, read from the most trustworthy thing it has.

        The stamp beats the label beats the visible text — `data-date` is
        written for a program and the label for a person, and only the text is
        ever just "7". A heading contributes only what the cell does not say
        itself."""
        for said in (self.stamp, self.label, self.text):
            found = read_date(said, months)
            if found is None:
                continue
            if found.complete() or not heading:
                return found
            month, year = read_month(heading, months)
            return Day(found.day, found.month or month, found.year or year)
        return None


@dataclass
class Pick:
    """Which cell to press, or why none may be."""

    tag: int | None = None
    label: str = ""
    problem: str = ""


def pick_day(cells: list[Cell], wanted: Day, heading: str = "", months: Months = None) -> Pick:
    """Which cell in this grid is the date asked for?

    **A cell is never pressed on a day number alone.** A range picker shows two
    months side by side and both of them have a "7"; a grid that says nothing
    about which month it is showing makes the two indistinguishable, and
    pressing one of them and reading the field afterwards is a coin flip whose
    result gets submitted. Unknown month is a QUESTION, exactly as an ambiguous
    suggestion is.

    **But only when the whole picker is mute.** A grid is very often a mixture:
    the day cells state their date and the furniture around them — weekday
    headers, the row that holds them, a decorative duplicate — carries a number
    and nothing else. Counting those as unreadable days made a perfectly
    legible picker refuse itself, and worse, it refused BEFORE the month walk:
    qatarairways.com opens on the current month, so asking for a date two
    months out reached "this picker's days say only their number (92 of them)"
    when 84 other cells were saying `5 August 2026` and the arrow to November
    was sitting right there (#273). If ANY cell resolved a month, the picker
    can be read; the mute ones are furniture, and a date that is not on screen
    is a month to walk to, not a question to ask."""
    if not cells:
        return Pick(problem="no day cells were found in the picker that opened")
    hits = []
    vague = 0
    dated = 0
    for cell in cells:
        found = cell.day(heading, months)
        if found is None:
            continue
        if not found.month:
            vague += 1
            continue
        dated += 1
        if found.matches(wanted):
            hits.append(cell)
    if not hits and vague and not dated:
        return Pick(
            problem=(
                f"this picker's days say only their number ({vague} of them) and "
                "nothing says which month is shown, so pressing one would be a "
                "guess. Open the month you want and press the day yourself"
            )
        )
    if not hits:
        return Pick(problem="that date is not in the month this picker is showing")
    if len(hits) > 1:
        # NOT a coin flip, and conflating it with one was wrong. The dangerous
        # ambiguity is a cell that does not say WHICH MONTH it is — two "7"s,
        # one in each of the months on screen. These have already been matched
        # on a FULL date, so every one of them asserts the same day: pressing
        # any is right by its own label. Measured on wizzair.com, whose picker
        # keeps a second copy of every pane for its slide animation — 138 cells
        # for two months of about 77 — so a real, legible December date refused
        # itself. Prefer the one ON SCREEN: the copy parked off to the side for
        # the animation is INERT, and pressing it exhausted the whole click
        # ladder and came back Stuck. Otherwise first in document order, and
        # the readback catches a copy that turns out to be dead anyway.
        hits = [c for c in hits if c.onscreen][:1] or hits[:1]
    chosen = hits[0]
    if chosen.disabled:
        return Pick(
            problem=f"{chosen.label or chosen.text!r} cannot be chosen on this page"
        )
    return Pick(tag=chosen.tag, label=chosen.label or chosen.text)


# How far a date step may walk. Airline booking horizons run to about eleven
# months; past this the model asked for something the picker does not offer.
MONTH_HOPS = 14

# What the control that moves a picker forward is called. Deliberately a SHORT
# closed list: this is a control aish presses with nobody looking, so a loose
# match ("next" anywhere on the page) is how a carousel's arrow gets pressed.
# Extended from MEASUREMENT, not from imagination: `scripts/probe_calendars.py`
# opens real pickers and prints what their arrows are actually called.
# wizzair.com's are "Later dates" / "calendar page forward" and "Previous
# dates" / "calendar page back" — none of which a list guessing at "next month"
# would ever hold, and the walk to December failed with the arrows plainly on
# screen. Still a CLOSED list matched on the WHOLE name: the fence that makes
# this safe is that a name not on it refuses rather than guesses, and the next
# site's phrasing is one probe run away.
_FORWARD = vocab.declare(
    "browse._FORWARD",
    demanded=True,  # asked only from inside a walk that has already decided it
    # needs an arrow: an ask is a walk, a miss is an aborted one
    languages="Polish + English + arrow glyphs",
    on_miss=vocab.BREAKS,
    structural="`month_arrow` + `month_table` — an arrow whose whole name IS a "
    "month reads as the month it goes to, in whatever language the PAGE says "
    "it is written in, checked against the months the grid is showing. A name "
    "that is neither still REFUSES rather than guessing, so the break stays "
    "loud at the call site",
    entries=(
    "next month", "next", "next dates", "later", "later dates", "forward",
    "calendar page forward", "nastepny miesiac", "nastepny", "pozniejsze daty",
    "→", "›", "»", "▶",
))
_BACKWARD = vocab.declare(
    "browse._BACKWARD",
    demanded=True,  # see `browse._FORWARD`
    languages="Polish + English + arrow glyphs",
    on_miss=vocab.BREAKS,
    structural="`month_arrow` — see `browse._FORWARD`",
    entries=(
    "previous month", "previous", "prev", "previous dates", "earlier",
    "earlier dates", "back", "calendar page back", "poprzedni miesiac",
    "poprzedni", "wczesniejsze daty", "←", "‹", "«", "◀",
))


def month_step(name: str, *, forward: bool) -> bool:
    """Is this the picker's own month arrow?

    Whole name only, or one of the two phrases that can mean nothing else. "is
    the word 'next' in there somewhere" matches "Next offer in this carousel",
    and this is a control aish presses with nobody looking."""
    folded = fold(name)
    words = _FORWARD if forward else _BACKWARD
    exact = any(fold(word) == folded for word in words)
    # The two-phrase prefix fallback below is a separate, uncatalogued check —
    # see docs/vocabularies.md. What is counted here is the LIST.
    vocab.note("browse._FORWARD" if forward else "browse._BACKWARD", matched=exact)
    if exact:
        return True
    phrases = ("next month", "nastepny miesiac") if forward else (
        "previous month", "poprzedni miesiac"
    )
    return any(folded.startswith(fold(phrase)) for phrase in phrases)


def month_arrow(name: str, months: Months = None) -> tuple[int, int] | None:
    """The (year, month) an arrow goes TO, when its whole name IS that month.

    Some pickers do not call their arrows anything like "next". lot.com labels
    them with the month on the other side — showing August and September 2026,
    the forward arrow is called `October 2026`, and after a jump to March 2027
    the pair reads `February 2027` / `May 2027`. No closed list of words for
    "next" can ever hold that, so `do="date"` refused with the arrow plainly on
    screen and the model had no second way to press a day: the cells are not in
    the page's control list, by design. Seven asks and zero matches on
    `browse._FORWARD` over thirty days, which is what `aish vocab` was built to
    make visible.

    **The whole name, and nothing else.** "Show March 2027 deals" names a month
    and is not an arrow, and this is a control aish presses with nobody
    looking. Exactly two words survive the fold — one that a month stem starts
    and one that is the year — so a sentence containing a month refuses, and a
    button carrying the CURRENT month (a "pick a month" header, which some
    pickers do have) is excluded by the caller instead: `choose_arrow` presses
    a month only when it lies beyond the span already on show.

    The direction is not read off the name at all. It is decided by comparing
    the month named against the months the grid is displaying, which is the
    same compass `months_on_show` gives the walk — so an arrow cannot lie about
    where it goes, and a mislabelled one simply fails the comparison."""
    words = fold(name).split()
    if len(words) != 2:
        return None
    month = month_of(name, months)
    year = _YEAR.search(name)
    if month is None or year is None:
        return None
    stems = tuple(_MONTH_STEMS[month - 1]) + tuple(
        months[month - 1] if months else ()
    )
    named = [word for word in words if word.startswith(stems)]
    yearly = [word for word in words if word == year.group(1)]
    if len(named) != 1 or len(yearly) != 1:
        return None
    return (int(year.group(1)), month)


def choose_arrow(
    nav: list[dict], on_show: list[tuple[int, int]], *, forward: bool,
    months: Months = None,
) -> dict | None:
    """Which of the picker's own controls moves it the way the walk needs.

    The closed vocabulary first, because a control that SAYS "next month" says
    what it does. Then the month-named shape, which has to earn it against the
    grid: the month on the arrow must lie strictly outside the span on show, on
    the side being walked to. That comparison is what makes reading a month off
    a label safe — the picker's own heading is one of the two operands, so a
    header button carrying a month already displayed can never be selected, and
    neither can the backward arrow while walking forward.

    Returns the entry to press, submit-shaped or not: refusing a form submit is
    the caller's, and it stays there so the refusal keeps naming which control
    it was about."""
    for one in nav:
        if month_step(str(one.get("name") or ""), forward=forward):
            return one
    if not on_show:
        return None
    edge = on_show[-1] if forward else on_show[0]
    beyond = []
    for one in nav:
        goes = month_arrow(str(one.get("name") or ""), months)
        if goes is None:
            continue
        if (goes > edge) if forward else (goes < edge):
            beyond.append((goes, one))
    if not beyond:
        return None
    # The NEAREST, never merely the first listed. A picker that offers both
    # ends at once — lot.com shows `September 2026` and `December 2026` while
    # displaying October and November — has two candidates "beyond" any stale
    # edge, and taking the first in document order is a coin flip that walks
    # backwards half the time. Nearest is also right on a picker that offers a
    # year jump beside a month step: one hop of a month beats one hop of
    # twelve, and the walk stays inside `MONTH_HOPS`.
    beyond.sort(key=lambda pair: pair[0], reverse=not forward)
    return beyond[0][1]


# How much of a form a card shows, and how much of one value. A card nobody
# can read is the failure this whole area keeps circling, so both are bounded —
# and what is left out is counted, never dropped quietly.
FORM_FIELDS_MAX = 12
FORM_VALUE_CHARS = 48

HELD = "currently: "
NOT_TYPED = "(not typed by aish)"


def form_values(controls: list[Control], target: Control) -> list[tuple[str, str]]:
    """What the form this control would submit is HOLDING, field by field.

    The card said what was about to be pressed and never what was about to be
    SENT — which is the half the owner actually needs, and the half that can
    have changed since anyone looked. Filling a form needs no approval, so the
    values can be set in one call and submitted in another, with a page free to
    reset a date in between; a card naming only the button cannot show that.

    A password's value is never read back. That it is THERE is worth saying —
    the owner is the only one who can have filled it — but aish types none and
    reads none."""
    if not target.form:
        return []
    held: list[tuple[str, str]] = []
    for control in controls:
        if control.form != target.form or control is target:
            continue
        if control.kind == PASSWORD:
            held.append((control.name or control.address, NOT_TYPED))
        elif control.kind == FIELD:
            said = control.detail[len(HELD):] if control.detail.startswith(HELD) else ""
            held.append((control.name or control.address, said or "(empty)"))
        elif control.kind == CHECK:
            held.append((control.name or control.address, control.detail or "unchecked"))
        elif control.kind == CHOICE and "selected: " in control.detail:
            held.append(
                (control.name or control.address,
                 control.detail.split("selected: ", 1)[1].strip("'"))
            )
    return held


def form_note(
    held: list[tuple[str, str]], header: str = "this form currently holds:"
) -> str:
    """The held values as the card shows them — one per line, bounded, and
    saying what the bound left out.

    `header` is what the list is a list OF, because two cards state two
    different facts about the same shape of data: what the form is holding right
    now, and what aish itself typed and is about to send (#295 M3). One renderer
    rather than two, so the bound and the "+N more" honesty cannot drift between
    them."""
    if not held:
        return ""
    lines = []
    for name, value in held[:FORM_FIELDS_MAX]:
        # A declared value is named, never printed (#343): this note rides the
        # PRESS card, and that card is the approval record.
        value = masked(value)
        shown = value if len(value) <= FORM_VALUE_CHARS else (
            f"{value[:FORM_VALUE_CHARS]}… (+{len(value) - FORM_VALUE_CHARS})"
        )
        lines.append(f"  {name}: {shown}")
    left = len(held) - FORM_FIELDS_MAX
    if left > 0:
        lines.append(f"  and {left} more field(s)")
    return header + "\n" + "\n".join(lines)


# How much page TEXT one change report may carry. Past this the count of unsent
# new lines is stated — the report is bounded and always sendable; it never
# falls back to re-sending the page (#361: the fallback was the leak — ~44
# over-cap deltas in one measured session each re-sent a 6-12k page).
DELTA_MAX_CHARS = 1500

# How many control lines one change report may carry, bounded for the same
# reason the text is: a date picker opening adds ~90 day cells, and the uncapped
# control block is what used to blow every report past the cap (#361).
DELTA_CONTROLS_MAX = 40

# Lines of unchanged text kept around each change. Zero would be cheapest and
# useless: "+ 63,19 zł" means nothing without the line above it saying what is
# priced. One line either side is what makes a diff readable as prose.
DELTA_CONTEXT_LINES = 1


@dataclass
class Delta:
    """What one action did to the page, reported ADDITIVELY (#361): what
    appeared and what changed state, as its NEW state only.

    The conversation already holds everything the model was shown, so a
    report owes it only what is new — the before-state of a change is in its
    context from when it appeared, and repeating it sends content the model
    holds twice. What merely stopped being visible is NOT reported at all:
    not visible is not the same fact as no longer true, and a count of
    unidentified gone lines is unactionable (the model can only ignore it or
    re-read "in case", which re-creates the waste this class exists to cut).
    Pressing a control that is gone is refused live at act time, which is the
    correction, delivered at the moment it matters.

    Two properties carry over unchanged from the diff this replaces. It is
    computed against WHAT THE MODEL WAS LAST SHOWN, never against the page as
    it was a moment before the click — so a change the page made on its own,
    while nobody was acting, still arrives rather than falling into the gap
    between two reads. And no ADDITION is dropped silently: past either cap
    the count of unsent new lines or controls is stated, the way
    `MAX_CONTROLS` states what it left out. Dropping removals is a category
    rule the channel states about itself (the tool contract says so), never a
    per-change judgement a page could game — a diff that quietly decides
    which changes matter would be a channel for a page to hide one, and this
    one decides nothing.

    A report is bounded by construction and therefore ALWAYS sendable: the
    old `worth_sending` fallback re-sent the whole 6-12k page whenever a
    dropdown's controls blew the cap, ~44 times in the session that filed
    #361, and was most of what the delta was built to prevent."""

    added: list[Control] = field(default_factory=list)
    # Observed for truthful wording, never rendered (#361).
    removed: list[Control] = field(default_factory=list)
    changed: list[tuple[Control, Control]] = field(default_factory=list)
    # Additions with context only; vanished text is counted, never listed.
    text: list[str] = field(default_factory=list)
    # New lines the cap left out. Never silent: see the class docstring.
    more_text: int = 0
    # Lines that went away. Distinguishes "nothing changed" (a fact about the
    # page, recorded) from "nothing NEW appeared" (all that additive reporting
    # may claim when something left) — a report must not state stasis it did
    # not observe.
    removed_text: int = 0
    # Net rise in controls the page put OUT OF REACH since the last snapshot —
    # the cap's `hidden` plus the walk's `unreachable` (#370). aish holds these
    # numbers, so a report that said "nothing new" while they climbed was
    # claiming a stasis its own counts denied: on a LinkedIn messaging session
    # an overlay rendered, ~27 controls landed off-screen/past the cap, the
    # captured text and control list did not move, and aish reported that
    # nothing happened. The visible page did not change; the model needs to
    # know the page did.
    reach_grew: int = 0

    def empty(self) -> bool:
        """Did nothing at all change?

        This is the answer to "did that click work" — delivered on the FIRST
        click, as a fact the page reported, rather than inferred by a counter
        three identical calls later. True stasis only: a page that shows less
        than before did change, and saying otherwise would be a claim this
        side cannot make."""
        return not (
            self.added
            or self.removed
            or self.changed
            or self.text
            or self.removed_text
            # A click that pushed controls off-screen or opened an overlay past
            # the cap DID something, even when the captured page did not move
            # (#370).
            or self.reach_grew
        )

    def render(self) -> str:
        if self.empty():
            return "nothing on the page changed"
        parts = []
        if self.text:
            body = "\n".join(self.text)
            if self.more_text:
                body += (
                    f"\n[{self.more_text} more new line(s) not shown — "
                    'use action="read" to see the whole page]'
                )
            parts.append("page text:\n" + body)
        added = self.added
        options = [c for c in added if c.option]
        # An opened option flood is a CHOOSER, not controls (#361 slice 5):
        # the model knows what it wants before it opens a country picker — it
        # needs the format, not the census. Same threshold as a `<select>`'s
        # inlining (`CHOICE_INLINE_MAX`), same honesty: the count is stated
        # and the full list is one `action="read"` away. Only what the page
        # DECLARED as options (`Control.option`) collapses; a flood of plain
        # buttons is not for this line to judge.
        summary = ""
        if len(options) > CHOICE_INLINE_MAX:
            added = [c for c in added if not c.option]
            sample = ", ".join(repr(c.name) for c in options[:3])
            summary = (
                f"[a list of {len(options)} options appeared, e.g. {sample} — "
                'press the one you want by name with browse_act(target="…"); '
                'action="read" shows the full list]'
            )
        control_lines = [f"+ {c.line()}" for c in added] + [
            f"~ {new.line()}" for _, new in self.changed
        ]
        if summary:
            control_lines.insert(0, summary)
        if control_lines:
            shown = control_lines[:DELTA_CONTROLS_MAX]
            left = len(control_lines) - len(shown)
            if left > 0:
                shown.append(
                    f"[{left} more new/changed control(s) not shown — "
                    'use action="read" to see the whole page]'
                )
            parts.append("controls:\n" + "\n".join(shown))
        if not parts:
            if self.reach_grew > 0:
                # Controls appeared but the page put them out of reach — an
                # overlay off-screen, a panel past the cap. Never "nothing
                # new": aish's own reach counts moved (#370).
                return (
                    f"{self.reach_grew} control(s) appeared but are out of "
                    'reach (off-screen, in an overlay, or past the list cap). '
                    'Use action="read" to see the whole page.'
                )
            # Something left the view and nothing arrived. Not "nothing
            # changed" — that would be false — and not a tally of what went.
            return "nothing new appeared on the page"
        return "\n".join(parts)


def diff_snapshots(before: Snapshot, after: Snapshot) -> Delta:
    """What is new between the page the model was last shown and this one."""
    delta = Delta()
    was = {c.address: c for c in before.controls}
    now = {c.address: c for c in after.controls}
    delta.added = [c for a, c in now.items() if a not in was]
    delta.removed = [c for a, c in was.items() if a not in now]
    delta.changed = [
        (was[a], c)
        for a, c in now.items()
        if a in was and _control_state(was[a]) != _control_state(c)
    ]
    delta.text, delta.more_text, delta.removed_text = _text_delta(
        before.text, after.text
    )
    # Only a RISE counts: controls coming back into reach is ordinary and needs
    # no sentence, but controls the page put out of reach while the visible
    # page held still is the "nothing new" the model must not be told (#370).
    before_reach = before.hidden + before.unreachable
    after_reach = after.hidden + after.unreachable
    delta.reach_grew = max(0, after_reach - before_reach)
    return delta


def _control_state(control: Control) -> tuple:
    """Everything about a control that the model would act differently on. Its
    address is its identity and so is not part of its state."""
    return (control.kind, control.detail, control.disabled, control.mutating)


# The after-side start of a unified-diff hunk: `@@ -a,b +c,d @@` → c.
_HUNK_START_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def _text_delta(before: str, after: str) -> tuple[list[str], int, int]:
    """Lines of page text that APPEARED, with context; how many more appeared
    than the cap let through; and how many lines went away.

    Vanished lines are counted for truthful wording and never listed (#361):
    a hunk in which nothing appeared — a pure disappearance — is skipped
    whole, so closing a dropdown does not arrive as three lines of context
    around an absence. A line that CHANGED surfaces as its new state, because
    the unified diff writes it as a removal plus an addition and only the
    addition is kept — with its context, which is what makes "+ 63,19 zł"
    readable as the price of something.

    Lines are compared by CONTENT, with their control references reduced to
    labels — the same rule `section_key` follows (#364): a per-render nonce
    must never reach a content identity. It reached this one. The nonce was
    per session when this diff was written, so the raw text compared equal
    line for line; once it was minted per render (87f92e9) every line that
    carried a control differed from its own previous rendering, and the delta
    that exists so the page is "never sent again" (#361) sent the whole page
    on every act — measured on the harness portal: a 448-character report of
    a 358-character page after typing one word. What is EMITTED is the live
    line from the current render, so the reference the model goes on to
    press is the one this render minted, not the one the diff matched on."""
    lines: list[str] = []
    spent = 0
    dropped = 0
    vanished = 0
    hunk: list[str] = []

    def flush() -> None:
        nonlocal spent, dropped
        if not any(line.startswith("+") for line in hunk):
            return
        # "…" stands in for the hunk header: the model needs to know only
        # that the next lines are from somewhere else on the page.
        for line in ["…"] + [line for line in hunk if not line.startswith("-")]:
            if spent + len(line) > DELTA_MAX_CHARS:
                dropped += int(line.startswith("+"))
                continue
            spent += len(line) + 1
            lines.append(line)

    after_lines = (after or "").splitlines()
    # Where the next context or added line sits in `after_lines`. Set from
    # each hunk header — `@@ -a,b +c,d @@`, `c` 1-based — and advanced by every
    # line that is not a removal; a hunk that adds nothing never reads it.
    at = 0
    for line in difflib.unified_diff(
        [_plain_of(one) for one in (before or "").splitlines()],
        [_plain_of(one) for one in after_lines],
        n=DELTA_CONTEXT_LINES,
        lineterm="",
    ):
        if line.startswith(("---", "+++")):
            continue
        if line.startswith("@@"):
            flush()
            hunk = []
            header = _HUNK_START_RE.match(line)
            at = int(header.group(1)) - 1 if header else 0
            continue
        if line.startswith("-"):
            vanished += 1
            hunk.append(line)
            continue
        hunk.append(line[0] + after_lines[at])
        at += 1
    flush()
    while lines and lines[-1] == "…":
        lines.pop()
    return lines, dropped, vanished


# How many candidates a failed choice hands back. The failure message IS the
# option list the model needed, which is what makes collapsing the list on the
# snapshot affordable — but a 312-option airport picker must not arrive here
# either.
CANDIDATES_SHOWN = 12


def fold(text: str) -> str:
    """Case, whitespace and accents removed, for comparing what a person typed
    against what a site wrote.

    Diacritics matter here more than they would elsewhere: this is the owner's
    web, where "Lodz" has to find "Łódź" and "zaplac" has to find "zapłać". The
    fold is NFKD + drop combining marks, which handles ó/ę/ą/ś/ż; ł has no
    combining form and is mapped by hand."""
    text = unicodedata.normalize("NFKD", (text or "").strip().casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(text.replace("ł", "l").split())


@dataclass
class Choice:
    """What `choose` should do: pick one, or explain instead of guessing."""

    value: str = ""
    label: str = ""
    problem: str = ""


def match_option(
    options: list[tuple[str, str]], asked: str, *, strict: bool = False
) -> Choice:
    """Which option did the model mean?

    A ladder, tightest first, and it stops at the first rung that yields exactly
    one: the label verbatim, the label folded, the value verbatim, then a folded
    substring. Anything ambiguous or unmatched comes back as a PROBLEM carrying
    the candidates — the model asked wrong, and the list it needed is the answer
    to that.

    Deliberately NOT fuzzy. Edit-distance matching silently picks, and a `choose`
    is very often followed by a form submit: "Iran" quietly standing in for
    "Iraq" is the kind of wrong this whole module is built to avoid. Substring
    plus folding covers every honest case; anything past that is a question.

    `strict` drops the substring rung, leaving only the three that require the
    whole label (#348). It is for candidates the page did not DECLARE as
    options — a suggestion list drawn as plain buttons — where the fence that
    "this is a chooser" is weaker and so the match has to be stronger. A
    substring rung against an undeclared candidate set is how *Tokio* would
    press *Tokio-Haneda* on a page that offered both and neither exactly."""
    if not options:
        return Choice(problem="this control has no options to choose from")
    if not asked:
        return Choice(problem="say which option to choose")
    wanted = fold(asked)
    rungs = [
        [(lab, val) for lab, val in options if lab == asked],
        [(lab, val) for lab, val in options if fold(lab) == wanted],
        [(lab, val) for lab, val in options if val == asked],
    ]
    if not strict:
        rungs.append(
            [(lab, val) for lab, val in options if wanted and wanted in fold(lab)]
        )
    for hits in rungs:
        if len(hits) == 1:
            return Choice(value=hits[0][1], label=hits[0][0])
        if len(hits) > 1:
            return Choice(
                problem=f"{asked!r} matches {len(hits)} options — "
                f"{_candidates(hits)}. Say which one."
            )
    return Choice(
        problem=f"no option matches {asked!r}. This control offers: "
        f"{_candidates(options)}."
    )


def _candidates(options: list[tuple[str, str]]) -> str:
    shown = ", ".join(repr(lab) for lab, _ in options[:CANDIDATES_SHOWN])
    left = len(options) - CANDIDATES_SHOWN
    return shown if left <= 0 else f"{shown}, and {left} more"


# A page that is still fetching its own content has TEXT — "Wczytywanie danych",
# a spinner's label, a skeleton — so neither the emptiness test nor the thin-page
# retry catches it. Measured on eon.pl/mojeon/Umowy-i-dane/Moje-Umowy, which came
# back as its own loading message twice in one session while the owner watched.
_LOADING = re.compile(
    r"^\s*(wczytywanie|ładowanie|ladowanie|loading|proszę czekać|prosze czekac|"
    r"please wait|one moment)\b",
    re.I | re.M,
)


# Only the top of the page. A finished article containing the line "Loading
# comments…" halfway down is not a page that is still loading, and paying the
# retry loop for it on every snapshot is a few seconds each time.
LOADING_LOOK_CHARS = 400


def still_loading(text: str) -> bool:
    """Does this page say, in so many words, that it has not finished?

    Only ever used to decide whether to WAIT longer — a false positive costs a
    couple of seconds, and a false negative hands the model a page that was
    about to contain the answer."""
    return bool(_LOADING.search((text or "")[:LOADING_LOOK_CHARS]))
