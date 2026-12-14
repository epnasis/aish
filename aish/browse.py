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

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cache
from typing import Any

from . import provenance, secrets, vocab
from .browse_dates import (
    _DAY as _DAY,
)
from .browse_dates import (
    _DMY as _DMY,
)
from .browse_dates import (
    _HUNK_START_RE as _HUNK_START_RE,
)
from .browse_dates import (
    _ISO as _ISO,
)
from .browse_dates import (
    _LOADING as _LOADING,
)
from .browse_dates import (
    _YEAR as _YEAR,
)
from .browse_dates import (
    CANDIDATES_SHOWN as CANDIDATES_SHOWN,
)
from .browse_dates import (
    DELTA_CONTEXT_LINES as DELTA_CONTEXT_LINES,
)
from .browse_dates import (
    DELTA_CONTROLS_MAX as DELTA_CONTROLS_MAX,
)
from .browse_dates import (
    DELTA_MAX_CHARS as DELTA_MAX_CHARS,
)
from .browse_dates import (
    FORM_FIELDS_MAX as FORM_FIELDS_MAX,
)
from .browse_dates import (
    FORM_VALUE_CHARS as FORM_VALUE_CHARS,
)
from .browse_dates import (
    HELD as HELD,
)
from .browse_dates import (
    LOADING_LOOK_CHARS as LOADING_LOOK_CHARS,
)
from .browse_dates import (
    MONTH_HOPS as MONTH_HOPS,
)
from .browse_dates import (
    NOT_TYPED as NOT_TYPED,
)
from .browse_dates import (
    STEM_MAX as STEM_MAX,
)
from .browse_dates import (
    STEM_MIN as STEM_MIN,
)
from .browse_dates import (
    Cell as Cell,
)
from .browse_dates import (
    Choice as Choice,
)
from .browse_dates import (
    Day as Day,
)
from .browse_dates import (
    Delta as Delta,
)
from .browse_dates import (
    Months as Months,
)
from .browse_dates import (
    Pick as Pick,
)
from .browse_dates import (
    _candidates as _candidates,
)
from .browse_dates import (
    _control_state as _control_state,
)
from .browse_dates import (
    _month_by as _month_by,
)
from .browse_dates import (
    _text_delta as _text_delta,
)
from .browse_dates import (
    choose_arrow as choose_arrow,
)
from .browse_dates import (
    diff_snapshots as diff_snapshots,
)
from .browse_dates import (
    fold as fold,
)
from .browse_dates import (
    form_note as form_note,
)
from .browse_dates import (
    form_values as form_values,
)
from .browse_dates import (
    match_option as match_option,
)
from .browse_dates import (
    month_arrow as month_arrow,
)
from .browse_dates import (
    month_of as month_of,
)
from .browse_dates import (
    month_stems as month_stems,
)
from .browse_dates import (
    month_step as month_step,
)
from .browse_dates import (
    month_table as month_table,
)
from .browse_dates import (
    months_on_show as months_on_show,
)
from .browse_dates import (
    pick_day as pick_day,
)
from .browse_dates import (
    read_date as read_date,
)
from .browse_dates import (
    read_month as read_month,
)
from .browse_dates import (
    still_loading as still_loading,
)
from .browse_scripts import (
    CALENDAR_JS as CALENDAR_JS,
)
from .browse_scripts import (
    CENTRE_JS as CENTRE_JS,
)
from .browse_scripts import (
    CONTROLS_JS as CONTROLS_JS,
)
from .browse_scripts import (
    DEEP_JS as DEEP_JS,
)
from .browse_scripts import (
    FLOOD_JS as FLOOD_JS,
)
from .browse_scripts import (
    NAME_JS as NAME_JS,
)
from .browse_scripts import (
    OPTIONS_JS as OPTIONS_JS,
)
from .browse_scripts import (
    REACH_JS as REACH_JS,
)
from .browse_scripts import (
    REACHABLE_JS as REACHABLE_JS,
)
from .browse_scripts import (
    REVEAL_JS as REVEAL_JS,
)
from .browse_scripts import (
    REVEALER_ELEMENT_JS as REVEALER_ELEMENT_JS,
)
from .browse_scripts import (
    SCROLL_JS as SCROLL_JS,
)
from .browse_scripts import (
    SECTIONS_JS as SECTIONS_JS,
)
from .browse_scripts import (
    STRUCT_JS as STRUCT_JS,
)
from .browse_scripts import (
    STRUCT_PAGE_JS as STRUCT_PAGE_JS,
)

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




# A dropdown's options are not the page. An airport picker is 312 of them and a
# country-code picker is 250, and inlining that spends the control budget on
# data the model does not need until the moment it chooses — on qatarairways.com
# it pushed 51 real controls off the end of the list (#245). Up to this many are
# shown, because a yes/no/maybe select is better read than counted.
CHOICE_INLINE_MAX = 8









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
_MONTH_STEMS = (
    ("sty", "jan"), ("lut", "feb"), ("mar",), ("kwi", "apr"), ("maj", "may"),
    ("cze", "jun"), ("lip", "jul"), ("sie", "aug"), ("wrz", "sep"),
    ("paz", "oct"), ("lis", "nov"), ("gru", "dec"),
)

_FORWARD = vocab.declare(
    "browse._FORWARD",
    demanded=True,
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
    demanded=True,
    languages="Polish + English + arrow glyphs",
    on_miss=vocab.BREAKS,
    structural="`month_arrow` — see `browse._FORWARD`",
    entries=(
    "previous month", "previous", "prev", "previous dates", "earlier",
    "earlier dates", "back", "calendar page back", "poprzedni miesiac",
    "poprzedni", "wczesniejsze daty", "←", "‹", "«", "◀",
))
