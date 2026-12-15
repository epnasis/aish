"""Suite-wide isolation: Agent construction now scans the global skills and
tools dirs (knowledge_index + the plugin-tool rescan run at every run_task),
so tests must never see the developer's real ~/.config/aish — nor reach the
developer's real phone."""

import os
from pathlib import Path

import pytest

from aish import browser as browser_module
from aish import entities as entities_module
from aish import notify as notify_module
from aish import ratelimit as ratelimit_module
from aish import rule_compiler as rule_compiler_module
from aish import rules as rules_module
from aish import sandbox as sandbox_module
from aish import secrets as secrets_module
from aish import signin as signin_module
from aish import skills as skills_module
from aish import token_ratio as token_ratio_module
from aish import tool_plugins as tool_plugins_module
from aish.paths import DEFAULT_CONFIG_HOME, DEFAULT_STATE_HOME, config_home, state_home

# Resolved HERE, at conftest import, and not inside the guard below: this is the
# last moment that is definitively before any fixture has moved AISH_CONFIG_HOME,
# so it is the only reading that is certain to name the owner's real corpus.
# DEFAULT_CONFIG_HOME is watched as well: `no_inherited_aish_env` strips a
# developer's exported AISH_CONFIG_HOME from every test, so the tree a leak
# would reach is the real ~/.config/aish even when the shell said otherwise.
_CORPUS_ROOTS = dict.fromkeys((config_home(), DEFAULT_CONFIG_HOME))  # ordered, deduped
REAL_CORPUS_DIRS = tuple(
    directory
    for root in _CORPUS_ROOTS
    for directory in (
        root,  # the root too: allow.txt, config.toml, skill-sources, any dir a test invents
        *(root / name for name in ("memory", "skills", "vendor-skills", "rules", "tools")),
    )
)

# The entity files (slice 2) live in the STATE tree, which the guard above
# deliberately leaves alone (the owner's server writes there constantly). This
# one subtree is guarded on its own: nothing else writes it but `remember`,
# and it is personal data. Read here, at conftest import, for the reason given
# for `_CORPUS_ROOTS`: before any fixture moved AISH_STATE_DIR.
_STATE_ROOTS = dict.fromkeys((state_home(), DEFAULT_STATE_HOME))
REAL_ENTITY_TREES = tuple(root / "knowledge" for root in _STATE_ROOTS)


def _tree_listing(root: Path) -> set[str]:
    """Every path under `root`, relative, or nothing when it is not there.
    Never creates it."""
    try:
        return {str(path.relative_to(root)) for path in root.rglob("*")}
    except OSError:
        return set()


def _corpus_listing(directory: Path) -> set[str]:
    """Names in `directory`, or nothing at all if it is not there.

    Never creates it: a guard that mkdir'd the thing it is watching would be
    the first writer into the real config tree."""
    try:
        return {entry.name for entry in directory.iterdir()}
    except OSError:  # missing, or unreadable — both are "no files to compare"
        return set()


@pytest.fixture(scope="session", autouse=True)
def no_writes_to_the_real_corpus():
    """The suite must leave the owner's real ~/.config/aish untouched (#381).

    `isolated_global_dirs` below points every knowledge directory at a tmp dir,
    but it does so by rebinding constants that each module bound at IMPORT — so
    any path that captured one earlier, or resolved the config home without the
    fixture in effect, writes to the real corpus and nothing says so. On
    2026-08-24 that happened: 49 fixture files (`f000`-`f019`, `rule-000`-
    `rule-021`, …) landed in `~/.config/aish/memory`, the WatchPaths autocommit
    pushed them to the backup within seconds, and they were live entries in the
    owner's knowledge store for three weeks before a retrieval probe surfaced
    one. A per-test patch cannot cover a path that escaped before the patch;
    only a session-wide before/after comparison can, which is the same argument
    that put `no_real_notifications` here.

    Deletions are compared too, and are the worse half: `forget_memory` on an
    unpatched dir would remove the owner's own memories, and nothing in a test
    run would report it.

    What it does NOT see, stated rather than implied: it compares entry NAMES,
    so a test that OVERWRITES a file already in the corpus — or appends to
    `allow.txt` — passes this guard untouched. Closing that needs content
    hashes, and hashes of the owner's live corpus would then disagree whenever
    he edits a memory while the suite runs. Names are the part that can be
    compared without a false alarm.

    The STATE dir (`~/.local/state/aish`) is deliberately NOT guarded. The
    owner's aish-web server runs on this machine and appends to session logs
    continuously, so any snapshot of it disagrees with itself by the end of a
    suite run — the guard would fail for the owner using his own agent, which
    trains people to ignore it. The config tree has no such background writer:
    it changes only when someone deliberately saves knowledge, so a difference
    there is a real event worth stopping for, whichever side produced it.
    """
    before = {directory: _corpus_listing(directory) for directory in REAL_CORPUS_DIRS}
    yield
    changed = []
    for directory, names in before.items():
        now = _corpus_listing(directory)
        for name in sorted(now - names):
            changed.append(f"{directory / name} (added)")
        for name in sorted(names - now):
            changed.append(f"{directory / name} (deleted)")
    assert not changed, (
        "the test suite changed the owner's real knowledge corpus — a test "
        "escaped `isolated_global_dirs` and wrote outside the tmp config home:\n  "
        + "\n  ".join(changed)
    )


@pytest.fixture(autouse=True)
def no_inherited_aish_env(monkeypatch):
    """Nothing the developer exported reaches a test (#390).

    Every `AISH_*` variable is a knob the code reads at call time — where the
    allowlist, the config file, the state dir and the model live, which
    browser to use, whether to push. The fixtures below set the handful that
    need a value; the rest were inherited from the shell, so a developer with
    `AISH_ALLOWLIST` or `AISH_CONFIG` exported ran a suite that read (and,
    through the always-allow flow, appended to) their real files while every
    tmp-home fixture reported success. The whole prefix goes, with no
    exemption list to keep current: a test that wants a value sets it itself,
    inside the test, where monkeypatch restores it afterwards.

    Ordered before the setters by dependency, not by position in this file.
    `AISH_LIVE_WEB` is unaffected in practice — its one reader is a `skipif`
    evaluated at collection, before any fixture runs.
    """
    for name in list(os.environ):
        if name.startswith("AISH_"):
            monkeypatch.delenv(name)


@pytest.fixture(autouse=True)
def isolated_global_dirs(tmp_path_factory, monkeypatch, no_inherited_aish_env):
    home = tmp_path_factory.mktemp("config-home")
    # The knob itself (#254), for whatever resolves the config home LATER —
    # config.toml, or a subprocess that imports aish. The constants below
    # are bound at import, so they are rebound directly rather than left to it.
    monkeypatch.setenv("AISH_CONFIG_HOME", str(home))
    for module, attr, name in (
        (skills_module, "GLOBAL_SKILLS_DIR", "skills"),
        # The third-party tree (#467): every import installs here, and the
        # index reads it on every task.
        (skills_module, "VENDOR_SKILLS_DIR", "vendor-skills"),
        (skills_module, "GLOBAL_MEMORY_DIR", "memory"),
        (tool_plugins_module, "GLOBAL_TOOLS_DIR", "tools"),
        # Rules (#191) are evaluated at the top of EVERY task, so the
        # developer's own corpus would otherwise start governing the suite the
        # day they write their first rule — a test failing because of a file
        # outside the repo.
        (rules_module, "GLOBAL_RULES_DIR", "rules"),
    ):
        directory = home / name
        directory.mkdir()
        monkeypatch.setattr(module, attr, directory)
    # The owner's approved skill sources (#467): read before every import's
    # clone, and fenced from every writer. Not created — a missing file is
    # "no source approved", which is what an unconfigured suite should see.
    monkeypatch.setattr(skills_module, "SKILL_SOURCES_FILE", home / "skill-sources")
    # The owner's standing "Always for this skill" grants (#467 slice 2c):
    # read before every use_skill card and written on his answer, so an
    # unredirected suite would grant itself cardless runs in his real file.
    monkeypatch.setattr(skills_module, "SKILL_GRANTS_FILE", home / "skill-grants")


@pytest.fixture
def approved_skill_source(monkeypatch, tmp_path):
    """An approved GitHub source whose "clone" copies a local folder (#467).

    The clone is the one network step of an import, so it is replaced at its
    seam, `skill_import._clone`: the test fills `.repo` like a checkout, and
    the import's every other step — the source check included — runs for real.
    `.clones` records each address that was fetched."""
    import shutil
    from types import SimpleNamespace

    from aish import skill_import

    repo = tmp_path / "approved-repo"
    repo.mkdir()
    skills_module.SKILL_SOURCES_FILE.write_text("github.com/acme/skills\n")
    clones: list[str] = []

    def fake_clone(url, dest):
        clones.append(url)
        shutil.copytree(repo, dest, symlinks=True, dirs_exist_ok=True)

    monkeypatch.setattr(skill_import, "_clone", fake_clone)
    return SimpleNamespace(repo=repo, url="https://github.com/acme/skills", clones=clones)


@pytest.fixture
def project_scope(monkeypatch):
    """Explicit opt-in to project-scope .aish discovery (#178 P0-1).

    OFF by default everywhere — a cloned repo's .aish/{skills,memory,tools}
    must never reach the model's prompt or execute. Tests that exercise the
    project-scope MECHANICS (shadowing, project-wins ordering, project tool
    dirs) request this fixture; the default-off security property itself is
    pinned in test_skills.py / test_tool_plugins.py / test_agent.py.
    """
    monkeypatch.setattr(skills_module, "INCLUDE_PROJECT_DIRS", True)
    monkeypatch.setattr(tool_plugins_module, "INCLUDE_PROJECT_DIRS", True)


@pytest.fixture(autouse=True)
def no_real_bank_sync(monkeypatch):
    """Never run the owner's bank plugin. `mailbank.plugin_sync` reaches the
    live Keychain and the bank itself, and `aish-mailreport` calls it on every
    run that is not a dry run — a guard for the whole suite, not per-test
    discipline. The tests of the function itself (`TestThePluginSync`) call
    the real one with its discovery and runner replaced."""
    from aish import mailbank

    def refuse(_limit_s: float) -> mailbank.SyncOutcome:
        raise AssertionError("a test reached the real bank sync")

    monkeypatch.setattr(mailbank, "plugin_sync", refuse)


@pytest.fixture(autouse=True)
def no_real_name_lookups(monkeypatch):
    """A host NAME never reaches a real resolver.

    `web._require_public` resolves every address it guards, and the guard now
    also stands in front of the reads that go straight to Chrome — so tests
    that stub the fetch and the browser were still asking the network where
    `eon.pl` lives. A name answers with one fixed public address; an IP literal
    and localhost keep the real call, which never leaves the machine. A test
    about resolution patches `web.socket.getaddrinfo` itself and overrides this.
    """
    import ipaddress
    import socket

    real = socket.getaddrinfo

    def lookup(host, *args, **kwargs):
        name = host.decode() if isinstance(host, bytes) else host
        if name is None or name == "localhost":
            return real(host, *args, **kwargs)
        try:
            ipaddress.ip_address(str(name).split("%")[0])
        except ValueError:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]
        return real(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", lookup)


@pytest.fixture(autouse=True)
def no_real_notifications(monkeypatch, no_inherited_aish_env):
    """Never push to the developer's real phone.

    `notify.configured()` reads the live macOS Keychain, so any test that runs
    a triggered session to completion with no viewer — the restart-recovery
    tests do exactly that — sent a REAL Pushover notification on every suite
    run. The kill switch short-circuits `pushover()` before it touches
    credentials or the network. Tests that assert on notification behaviour
    still monkeypatch `notify.pushover`/`configured` themselves, which
    overrides this; the one module that exercises the sender itself
    (test_notify) clears the variable explicitly.
    """
    monkeypatch.setenv("AISH_NOTIFY", "0")
    assert not notify_module.enabled()


@pytest.fixture(autouse=True)
def no_real_sandbox(monkeypatch):
    """Cardless shell commands go through aish's sandbox (epic #462), and the
    real one is macOS-only and reads the system log after every run. The
    suite gets a pass-through stand-in, so it behaves the same on Linux CI and
    on a Mac; tests about the sandbox install their own, and the real profile
    is exercised only under the `macos_sandbox` marker."""
    from fake_sandbox import PassThroughSandbox

    fake = PassThroughSandbox()
    monkeypatch.setattr(sandbox_module, "_system", fake)
    # A fresh deferred-read pool per test: a server test's shutdown closes the
    # process-wide one, and a closed pool records every later read as not read.
    monkeypatch.setattr(sandbox_module, "_deferred", sandbox_module.DeferredReads())
    return fake


@pytest.fixture(autouse=True)
def no_real_skill_env_installs(monkeypatch):
    """A third-party skill's packages are installed by `uv` from the network
    (epic #467 slice 2b). No test may fetch them: the one process the module
    starts is replaced by a tripwire, and a test about installs puts its own
    stand-in there. The environments themselves land under AISH_STATE_DIR,
    which `no_real_browser` already points at a temp dir."""
    from aish import skill_env

    class SkillEnvInstalled(BaseException):
        """BaseException: `skill_env.install` turns operational errors into a
        record, which would eat an ordinary exception and pass silently."""

    def refuse(argv):
        raise SkillEnvInstalled(f"a test reached the real uv: {argv}")

    monkeypatch.setattr(skill_env, "_run_uv", refuse)


@pytest.fixture(autouse=True)
def no_real_downloads(tmp_path_factory, monkeypatch, no_inherited_aish_env):
    """The review-file exports default to ~/Downloads, which is a macOS
    privacy-protected folder: a process outside the owner's own terminal that
    opens one has hung on this machine. So no test may resolve the real one —
    the seam points at a temp dir suite-wide, and a test that wants Downloads
    missing or unwritable moves it itself."""
    monkeypatch.setenv("AISH_DOWNLOADS_DIR", str(tmp_path_factory.mktemp("downloads")))


@pytest.fixture(autouse=True)
def no_real_ocr(monkeypatch, no_inherited_aish_env):
    """No test starts macOS's text recognizer unless it asks for it.

    On a Mac every read_pdf of a scanned fixture would otherwise spawn a
    Vision child (~1 s and ~150 MB a page), and the suite would read scans
    differently on the developer's Mac than on Linux CI. With the kill switch
    every platform takes the "recognition unavailable" path; tests of OCR
    itself either inject a recogniser or (macOS only) clear the variable."""
    monkeypatch.setenv("AISH_OCR", "0")


@pytest.fixture(autouse=True)
def no_background_objective(monkeypatch, no_inherited_aish_env):
    """No Objective distill runs after a task unless the test asks for one (#424).

    The distill is a background writer: it appends a `role` and an `objective`
    record to a chat's log at a moment no test controls, after `done` — into
    logs that hundreds of tests read back and assert on. Tests of the distill
    itself clear the variable and wait for the thread; see test_objective.py.
    """
    monkeypatch.setenv("AISH_OBJECTIVE", "0")


@pytest.fixture(autouse=True)
def no_background_paynotes(monkeypatch, no_inherited_aish_env):
    """No server started by a test refreshes the payment notes index or runs
    background mailwatch / live mailbox actuation unless the test asks.

    The tools dir is already the suite's empty one, so a refresh would only
    write a "no tool" index — but it would write it into every test's state
    dir from a thread no test controls. Tests of the refresher clear the
    variable; see test_paynotes.py."""
    monkeypatch.setenv("AISH_PAYNOTES", "0")
    monkeypatch.setenv("AISH_MAILWATCH_IN_WEB", "0")
    monkeypatch.setenv("AISH_MAIL_ACTUATE", "0")


@pytest.fixture(autouse=True)
def no_real_secrets(tmp_path_factory, monkeypatch):
    """Never read the developer's real login Keychain.

    Same reasoning as the notifier guard, and now on a much hotter path: the
    secret scrub joins against the stored values on EVERY tool result, and the
    name index it starts from is a real file in the developer's state dir. Left
    alone, a suite run would shell out to `security` once per stored secret per
    tool call — reading their live credentials thousands of times to decide
    that a test fixture's output does not contain them.

    Pointing the index at an empty tmp file makes the answer "no secrets
    stored", which costs nothing and reaches nothing. test_secrets patches the
    same constant itself (plus the `security` binary), so it still exercises
    the store; that patch lands inside the test and wins.
    """
    # ONE temp dir for both name indexes, and that is not tidiness (#343).
    # `tmp_path_factory.mktemp` scans every numbered dir already in the base to
    # pick the next number, so a per-test mktemp is O(n) and the run is O(n²);
    # this base holds ~14,500 entries by the end of a full suite. Adding a
    # THIRD mktemp per test made the suite stall past 78% with no failure and
    # no output — the hang signature this repo already knows. A second FILE in
    # a directory that is being created anyway costs nothing.
    index_dir = tmp_path_factory.mktemp("secret-names")
    monkeypatch.setattr(secrets_module, "names_index", lambda p=index_dir / "secret-names.txt": p)
    # The SAME guard, one store over (#280). Site sign-ins are scrubbed on the
    # same terms as named secrets, so the scrub asks `signin.origins()` on every
    # tool result — and that reads a real file in the developer's state dir,
    # which is how this fixture's own pinning test started shelling out to
    # `security` for their live LinkedIn password. An empty store answers "no
    # sign-ins", costs nothing, and reaches nothing.
    #
    # The FUNCTION is patched, not the environment (#399): `signin.store()`
    # follows AISH_STATE_DIR at call time, and `no_real_browser` sets that —
    # but a test that unsets the variable to check a default (test_paths does)
    # would then point the replay store at the real home, and any tool result
    # scrubbed inside it would read the owner's sign-ins. A patched function
    # answers the tmp path whatever the environment says. The real one is
    # stashed so the one test that is ABOUT the knob can still call it;
    # `test_the_suite_never_reaches_the_real_sign_in_store` pins the redirect.
    monkeypatch.setattr(signin_module, "_real_store", signin_module.store, raising=False)
    monkeypatch.setattr(signin_module, "store", lambda p=index_dir / "signins.json": p)
    # And once more, one store further over (#343). The declared personal values
    # are asked of every value the browse gate is about to type, from a name
    # index that is a real file in the developer's state dir — so left alone a
    # suite run would shell out to `security` for their home address to decide
    # that a fixture's search term is not it.
    monkeypatch.setattr(
        secrets_module,
        "personal_names_index",
        lambda p=index_dir / "personal-names.txt": p,
    )
    secrets_module._invalidate()  # the cache outlives a test; the patch does not
    secrets_module._invalidate_personal()
    yield
    secrets_module._invalidate()
    secrets_module._invalidate_personal()


@pytest.fixture(scope="session", autouse=True)
def no_writes_to_the_real_entity_tree():
    """The suite must leave the owner's real `<state>/knowledge` untouched
    (slice 2). The state guard above is deliberately absent, so this subtree
    gets its own: a full listing at session start and end. The scar it is
    for: a test once undid the suite's isolation mid-run and wrote a fixture
    into the owner's real memory folder."""
    before = {root: _tree_listing(root) for root in REAL_ENTITY_TREES}
    yield
    changed = []
    for root, names in before.items():
        now = _tree_listing(root)
        changed += [f"{root / n} (added)" for n in sorted(now - names)]
        changed += [f"{root / n} (deleted)" for n in sorted(names - now)]
    assert not changed, (
        "the test suite changed the owner's real entity files:\n  " + "\n  ".join(changed)
    )


@pytest.fixture(autouse=True)
def isolated_entity_tree(no_real_browser):
    """Every test's entity tree is the tmp state dir `no_real_browser` set,
    asserted BEFORE the test body — so a writer can never run first."""
    tree = entities_module.knowledge_root()
    for real in REAL_ENTITY_TREES:
        assert not tree.is_relative_to(real.parent), (
            f"the entity tree {tree} resolves into the real state dir {real.parent}"
        )


@pytest.fixture(autouse=True)
def no_real_browser(tmp_path_factory, monkeypatch, no_inherited_aish_env):
    """Never launch a real Chrome, and never touch the owner's real profile.

    Same reasoning as the notifier guard: `browser` reaches a live, persistent
    thing outside the process — a profile holding the owner's actual logins —
    so it needs a suite-wide guard rather than per-test discipline. A test that
    reaches the launch path fails loudly here instead of opening a window on
    the developer's desktop, or worse, driving a signed-in session.

    AISH_STATE_DIR is redirected too, so `logins.txt` written by a test can
    never make the real agent gate (or stop gating) a real host.
    """

    class BrowserLaunched(BaseException):
        """BaseException: `_browser_read` swallows Exception to fall back to
        the plain fetch, which would eat an AssertionError and leave the guard
        silent exactly where a test is most likely to be wrong."""

    def refuse(*args, **kwargs):
        raise BrowserLaunched(
            "a test reached the real browser — patch browser.read / "
            "browser.open_for_login instead"
        )

    monkeypatch.setenv("AISH_STATE_DIR", str(tmp_path_factory.mktemp("state")))
    monkeypatch.setattr(browser_module, "_submit", refuse)
    # `/browser screen` starts a PLAIN Chrome with no Playwright at all, so the
    # `_submit` guard above never sees it.
    monkeypatch.setattr(browser_module, "_spawn_screen", refuse)
    monkeypatch.setattr(browser_module, "_SCREEN", None)
    # `web_search` reads a results page through the browser on EVERY call
    # (#263), so the guard above turned every test that searches into a hard
    # failure — eight of them at once, none of them about the browser. Unlike
    # `read`, this one has an honest "there is no browser here" outcome that
    # the caller is built to handle, and most machines running this suite
    # genuinely have no Chrome. So it is the default, and a test that wants the
    # second index patches `read_cold` itself.
    # Stashed so the one test that is ABOUT read_cold can still reach the real
    # one; monkeypatch removes the attribute again afterwards.
    monkeypatch.setattr(
        browser_module, "_real_read_cold", browser_module.read_cold, raising=False
    )
    monkeypatch.setattr(
        browser_module,
        "read_cold",
        lambda url, **kwargs: (_ for _ in ()).throw(
            browser_module.BrowserUnavailable("no browser in tests")
        ),
    )


@pytest.fixture(autouse=True)
def no_leaked_browser_hosts():
    """`BROWSER_HOSTS` is process-global memory of "this host needed Chrome", and
    nothing in the module ever clears it.

    So a test that reads a host successfully through the patched browser routes
    every LATER test's read of that host through the browser too — which is
    precisely the routing #236 added for signed-in hosts, meaning a leak here can
    make a read look correctly routed for entirely the wrong reason, and mask the
    regression the routing exists to prevent."""
    browser_module.BROWSER_HOSTS.clear()
    yield
    browser_module.BROWSER_HOSTS.clear()


@pytest.fixture(autouse=True)
def no_real_rule_compiler(monkeypatch):
    """The prose→rule compiler talks to a MODEL. Every test today injects
    `rule_compiler_ask`, so nothing reaches a backend — but that is per-test
    discipline, and the notification lesson in CLAUDE.md is that a module which
    reaches outside the process needs a suite-wide guard instead. A test that
    forgets to inject now fails loudly here rather than hanging on a connection
    or, on a developer machine with ollama up, quietly consuming a real model.
    """

    class CompilerReached(BaseException):
        """BaseException, not Exception: `_compiled_fields` treats any
        Exception as "the backend is down" and falls back to named fields, so
        an AssertionError here was swallowed on the request+fields shape and
        the guard went quiet exactly where a test is most likely to be wrong.
        An assertion is never an operational fallback condition."""

    def refuse(model=None):
        raise CompilerReached(
            "a test tried to build the real prose→rule compiler — inject "
            "Agent(rule_compiler_ask=...) or patch rule_compiler.make_compiler"
        )

    monkeypatch.setattr(rule_compiler_module, "make_compiler", refuse)


@pytest.fixture(autouse=True)
def no_real_backoff_sleep(monkeypatch):
    """Never spend real seconds proving that the retry policy waits.

    Same reasoning as the notifier and secrets guards: `ratelimit.wait` is a
    module that really sleeps, sitting on a path any test exercising a failing
    model call reaches — and after #261 those waits are seconds, not the
    instant retry they replaced. Two tests of a dead backend used to cost 3
    seconds of wall clock apiece for nothing.

    The DELAY is still computed and still recorded, so `waited_s` and the
    retry-vs-give-up decision stay under test; only the sleeping is skipped.
    `tests/test_ratelimit.py` captures the real function at import time and
    restores it, which is what keeps the waiting itself covered.
    """
    monkeypatch.setattr(
        ratelimit_module,
        "wait",
        lambda delay, stop, note=None, what="", interrupt=None: (
            stop.is_set() or bool(interrupt is not None and interrupt())
        ),
    )


@pytest.fixture(autouse=True)
def isolated_rate_governor(monkeypatch, no_inherited_aish_env):
    """A fresh governor per test.

    It is process-global by design (one API key, many session threads), so
    without this its rolling window and — worse — the ceiling it INFERS from a
    429 outlive the test that caused them. One test exercising a rate limit
    would silently throttle every test after it, and the failure would land
    somewhere unrelated.

    The env overrides are cleared for the same reason in reverse: a developer
    who has stated their real tier must not have the suite's behaviour depend
    on it.
    """
    for name in list(os.environ):
        if name.startswith("AISH_RATE_LIMIT"):
            monkeypatch.delenv(name, raising=False)
    ratelimit_module.reset_governor()
    yield
    ratelimit_module.reset_governor()


@pytest.fixture(autouse=True)
def isolated_token_ratios():
    """The learned chars-per-token ledger is process-global like the governor,
    so a ratio one test taught would size the next test's `local:` history.
    Its file lives in the state dir, which `no_real_browser` redirects."""
    token_ratio_module.reset()
    yield
    token_ratio_module.reset()


@pytest.fixture
def full_menu(monkeypatch, no_inherited_aish_env):
    """The kill switch for one test: every call is handed the FULL tool menu,
    as before #444 H1 (`docs/tool-menu.md`).

    For tests of a property that assumes one menu for the whole task — prefix
    byte-identity, brief interning, exposure of a plugin tool — and that call
    a tool the task text would not select (`read_docs` is the usual one). The
    selection's own behaviour, including what an off-menu call does to the
    menu, is pinned in `tests/test_tool_menu.py`; nothing here hides it.
    """
    monkeypatch.setenv("AISH_MENU_ALL", "1")
