"""Does the shipped `CONTROLS_JS` report what a page DECLARES about a control?

`tests/` can only read the enumeration's source; whether `declaresOf` reads the
live attributes is settled here, in real Chrome, on a page shaped like the one
that drew four cards for one show/hide link.

    uv run --with playwright python scripts/verify_declares.py

It also checks which of those controls still draw a card of their own: only a
declared disclosure is freed. Exit 0 when everything is as expected, else 1.
"""

from __future__ import annotations

import asyncio
import sys

from aish import browse

ORIGIN = "https://portal.test/faktury"

PAGE = """<!doctype html><html lang="pl"><head><meta charset="utf-8"></head><body>
  <a href="#" aria-expanded="false" aria-controls="dane">Dane do przelewu</a>
  <div id="dane" hidden>Nr rachunku</div>
  <a href="javascript:void(0)">Szczegóły płatności</a>
  <a onclick="void 0">Historia przelewów</a>
  <a href="/faktury/2026-12">Faktury i płatności</a>
  <button aria-pressed="true">Pokaż faktury z terminem płatności</button>
  <button aria-haspopup="dialog">Zmień dane</button>
  <button aria-haspopup="<b>anything</b>" aria-expanded="maybe">Wyślij</button>
  <details><summary>Więcej o płatności</summary>tekst</details>
  <button>Dalej</button>
</body></html>
"""

EXPECTED = {
    "Dane do przelewu": {"expanded": "false", "controls": True, "href": "fragment"},
    "Szczegóły płatności": {"href": "javascript"},
    "Historia przelewów": {"href": "absent"},
    "Faktury i płatności": {"href": "address"},
    "Pokaż faktury z terminem płatności": {"pressed": "true"},
    "Zmień dane": {"haspopup": "dialog"},
    "Wyślij": {"haspopup": "other", "expanded": "other"},
    "Więcej o płatności": {"summary": True},
    "Dalej": {},
}


#: Whether each worded control still draws a card of its own. The declared
#: disclosures do not; everything else the page says frees nothing.
CARDED = {
    "Dane do przelewu": False,
    "Więcej o płatności": False,
    "Szczegóły płatności": True,
    "Historia przelewów": True,
    "Faktury i płatności": False,   # a link with a real destination, as before
    "Pokaż faktury z terminem płatności": True,
    "Zmień dane": True,
    "Wyślij": True,
}


async def main() -> int:
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome", headless=True)
        page = await browser.new_page()
        await page.route(
            "**/*",
            lambda route: route.fulfill(
                status=200, content_type="text/html", body=PAGE
            ),
        )
        await page.goto(ORIGIN)
        raw = await page.evaluate(
            browse.CONTROLS_JS,
            {
                "max": browse.MAX_CONTROLS,
                "nameMax": browse.NAME_MAX_CHARS,
                "inlineChoices": 8,
                "offset": 0,
                "match": "",
            },
        )
        await browser.close()

    controls = {c.name: c for c in browse.controls_from(raw["controls"])}
    failures = 0
    for name, want in EXPECTED.items():
        control = controls.get(name)
        got = control.declares if control is not None else "NOT LISTED"
        ok = got == want
        failures += not ok
        print(f"  {'ok  ' if ok else 'FAIL'}  {name!r}: {got!r}")
        if control is not None and name in CARDED:
            carded = control.worded
            ok = carded is CARDED[name]
            failures += not ok
            print(f"  {'ok  ' if ok else 'FAIL'}    draws its own card: {carded}")
        if control is not None:
            print(f"        pressed record: {browse.pressed_record(control)!r}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
