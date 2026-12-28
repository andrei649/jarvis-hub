"""Shared test fixtures and helpers."""

import atexit
import importlib.util
import itertools
import os
import subprocess
import sys
import tempfile
from pathlib import Path

# Test processes must never inherit an operator's runtime-data roots. Assign,
# rather than setdefault, before any Jarvis module can be imported. Every serial
# process and every xdist worker gets its own disposable root.
_PYTEST_DATA_ROOT = tempfile.mkdtemp(prefix="jarvis-pytest-")
os.environ["JARVIS_HOME"] = _PYTEST_DATA_ROOT
os.environ["JARVIS_KEY_DIR"] = str(Path(_PYTEST_DATA_ROOT) / "keys")


def _launch_pytest_root_cleanup() -> None:
    """Let a child retry deletion after this process releases SQLite handles."""
    helper = Path(__file__).resolve().parent / "support" / "pytest_root_cleanup.py"
    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        subprocess.Popen(
            [sys.executable, str(helper), _PYTEST_DATA_ROOT],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=creationflags,
        )
    except OSError:
        # At interpreter shutdown there is no safe in-process fallback on Windows:
        # SQLite handles may still be open, so leave this one exact root untouched.
        return


atexit.register(_launch_pytest_root_cleanup)

from tests.support.time_limit import (  # noqa: E402, F401 - hooks of this conftest
    pytest_exception_interact,
    pytest_timeout_set_timer,
)


def pytest_runtest_logstart(nodeid, location):
    """Name the test in flight on the Windows CI lane.

    The lane has hung past 99% with no node id in the quiet xdist log, so a
    later stall could not be tied to a test. GitHub Actions sets
    ``GITHUB_ACTIONS``. A stack dump starts only if that test is still running
    after two minutes, which is past the 90s pytest-timeout.
    """
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.name != "nt":
        return
    sys.stderr.write(f"WIN-TEST {nodeid}\n")
    sys.stderr.flush()
    import faulthandler
    faulthandler.dump_traceback_later(120, repeat=True, file=sys.stderr)


def pytest_runtest_logfinish(nodeid, location):
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.name != "nt":
        return
    import faulthandler
    faulthandler.cancel_dump_traceback_later()

# Gate network calls BEFORE any agents.web import (set at module level so it's
# guaranteed to take effect during pytest collection, before fixtures run).
# This prevents the oracle_bridge watcher and other external pollers from
# starting and hanging the suite on network timeouts.
os.environ.setdefault("JARVIS_TESTING", "1")
# HF-2: the per-IP HTTP rate limiter is off in the suite (TestClient connects as a
# single non-localhost host and some suites burst many requests). test_rate_limit_hf2
# monkeypatches a low limit to exercise it directly.
os.environ.setdefault("JARVIS_RATE_LIMIT", "0")
# SEC-5: plugin egress is strict-by-default in production, but the suite runs
# non-strict so plugin tests that hit real/mock hosts aren't blocked; the
# dedicated egress tests opt back into strict via monkeypatch.setenv.
os.environ.setdefault("JARVIS_STRICT_EGRESS", "0")
# H055/H564: a file write would otherwise start whatever language server the developer's
# PATH holds. The suite's LSP tests opt back in with a fake server (tests/test_lsp_rows.py).
os.environ.setdefault("JARVIS_LSP", "0")
# H432: search memory is kept in a file by default. The suite shares one data root, so a store that
# outlives its hub would carry the texts of one test into the next. The tests of that default unset it.
os.environ.setdefault("VECTOR_BACKEND", "memory")

from fastapi import APIRouter, FastAPI

repo_root = Path(__file__).resolve().parent.parent

sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))


def make_app(module_path: str, fallback_name: str, prefix: str = "",
             fallback_routes: dict | None = None) -> FastAPI:
    """Create a FastAPI app that imports a real module or falls back to dummy routes.

    Args:
        module_path: dotted module path (e.g. 'agents.core.skills.calendar')
        fallback_name: short name for the fallback router
        prefix: URL prefix for routes
        fallback_routes: dict like {'GET /path': handler_fn} for the fallback
    """
    app = FastAPI()

    # Try real module first
    parts = module_path.split(".")
    file_path = repo_root.joinpath(*parts).with_suffix(".py")
    if file_path.exists():
        try:
            spec = importlib.util.spec_from_file_location(f"{fallback_name}_test", file_path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            app.include_router(mod.router, prefix=prefix)
            return app
        except Exception:
            pass

    # Fallback: create dummy router
    router = APIRouter()
    if fallback_routes:
        for route_spec, handler in fallback_routes.items():
            method, path = route_spec.split(" ", 1)
            method = method.upper()
            if isinstance(handler, tuple):
                handler, status_code = handler
                router.add_api_route(path, handler, methods=[method], status_code=status_code)
            else:
                router.add_api_route(path, handler, methods=[method])

    app.include_router(router, prefix=prefix)
    return app


import pytest  # noqa: E402


@pytest.fixture(autouse=True, scope="session")
def _ignore_the_test_hosts_credentials():
    """H069 review: the outbound gate masks (and holds back in streamed frames) every
    credential-named variable in the environment. The machine running the suite carries
    its own (a CI token), which would make what a streaming test sees depend on the host;
    those values, as they are at session start, are ignored. A test's own setenv counts."""
    try:
        from agents.core.channels import outbound_safety
    except Exception:
        yield
        return
    outbound_safety._IGNORE_ENV_VALUES = frozenset(value for _name, value in outbound_safety._env_credentials())
    yield
    outbound_safety._IGNORE_ENV_VALUES = frozenset()


@pytest.fixture(autouse=True)
def _disable_user_guard():
    """HF-1: user-facing routes are guarded by web._user_guard. Its behavior is
    unit-tested directly in test_user_guard_hf1.py; here we override it to a
    no-op so the existing TestClient(web.app) suites — which connect as a
    non-localhost 'testclient' host — keep exercising those routes without a
    token. A test that wants the real guard pops this override itself."""
    try:
        from agents import web
    except Exception:
        yield
        return
    web.app.dependency_overrides[web._user_guard] = lambda: None
    # Routes extracted into core/routers/ depend on a lazy wrapper (the same guard,
    # resolved at request time to avoid an import cycle). Override it too so those
    # routes behave like the inline ones did under TestClient.
    try:
        from agents.core.routers._deps import user_guard as _ru
        web.app.dependency_overrides[_ru] = lambda: None
    except Exception:
        _ru = None
    try:
        yield
    finally:
        web.app.dependency_overrides.pop(web._user_guard, None)
        if _ru is not None:
            web.app.dependency_overrides.pop(_ru, None)


@pytest.fixture
def action_kernel_off(monkeypatch):
    """The Action Kernel off, as it ships, whatever the environment of the run says. For a test of what
    the hub does without it: the suite also has to pass with JARVIS_ACTION_KERNEL=1 and
    JARVIS_UNIFIED_ACTION_API=1 set, and will once those are the default (docs/OWNER_TASKS.md, step-kernel)."""
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "0")


@pytest.fixture(autouse=True, scope="session")
def _a_turn_waits_for_its_save():
    """H426: a turn ends without its save once the disk has not answered for a quarter of a
    second. A suite on a loaded machine can be that slow, and most tests read the files a turn
    wrote as soon as it returns, so here the turn waits longer. What the short wait is for
    (tests/test_h426_off_turn_persistence.py) puts the product's own value back."""
    from agents.core.memory import persist_lane

    shipped = persist_lane.SAVE_GRACE
    persist_lane.SAVE_GRACE = 20.0
    yield
    persist_lane.SAVE_GRACE = shipped


@pytest.fixture(autouse=True)
def _isolate_gpu_probe_cache():
    """Keep one test's fabricated GPU probe out of the next one.

    `hardware.detect_gpu()` memoises into a module global so the boot path pays
    the nvidia-smi subprocess cost once per process, and `force=True` overwrites
    it (the readiness screen wants live numbers). Nothing put it back, so a test
    that patches `shutil.which` to None to prove the honest no-GPU path — or any
    test that drives the force-probing readiness route — left every later test in
    the same xdist worker reading "this box has no GPU". Off a GPU box that is
    invisible, because the leaked value and the real one are both `"none"`; on the
    owner's RTX box it is a fabrication. Same reasoning as the fixture below: a
    worker runs many files in one process, so snapshot and restore around every
    test rather than letting the probe cross a file boundary.
    """
    from agents.core import hardware

    # by value: `detect_gpu` only ever rebinds the global, so a reference would
    # do today — but a future in-place mutation would make this a silent no-op.
    saved = dict(hardware._gpu_cache) if hardware._gpu_cache is not None else None
    try:
        yield
    finally:
        hardware._gpu_cache = saved


@pytest.fixture(autouse=True)
def _fresh_hub_env_load():
    """Each test starts as a fresh process would, with the hub's .env files not loaded yet.

    The hub loads them once per process (H273 third review: serve.py, the lifespan and the
    plugin manager all ask, a named pipe is read once). A pytest worker runs many lifespans
    in one process, so without this the first one would be the only load, and a later test
    that points the data home at a .env of its own would start without it. What a load put in
    the environment goes with the test too: a command run in one test once left another file's
    embedding model to the next."""
    try:
        from agents.core import env_provenance
    except Exception:
        yield
        return
    env_provenance._HUB_LOADED = None
    # What the loads recorded is put back as it was, so a test that loads a .env of its own
    # (a named pipe included) leaves no record of it for the next test (review-H273i n6).
    files, loaded = dict(env_provenance._FILES), dict(env_provenance._LOADED)
    environ = {name: value for name, value in os.environ.items() if name != "PYTEST_CURRENT_TEST"}
    yield
    for name in os.environ.keys() - environ.keys() - {"PYTEST_CURRENT_TEST"}:
        del os.environ[name]
    os.environ.update(environ)
    env_provenance._HUB_LOADED = None
    env_provenance._FILES.clear()
    env_provenance._FILES.update(files)
    env_provenance._LOADED.clear()
    env_provenance._LOADED.update(loaded)


@pytest.fixture(autouse=True)
def _isolate_provider_quota(tmp_path_factory):
    """Keep one test's provider 429 out of the next one (H373).

    The shared quota guard lives in a file every process reads, on purpose: a 429 seen by
    one process holds the others. A test that mocks a 429 would otherwise hold that backend
    and key for every later test in the run, so each test gets a store of its own."""
    try:
        from agents.core.llm import quota
    except Exception:
        yield
        return
    quota.set_store(quota.QuotaStore(tmp_path_factory.mktemp("quota") / "provider_quota.db"))
    yield
    quota.set_store(None)


@pytest.fixture(autouse=True)
def _isolate_cloud_requests(tmp_path_factory):
    """H370: a cloud request one test left without an answer stays set aside against the daily
    limit, on purpose. Every test counts in a file of its own, made when it is first needed."""
    try:
        from agents.core.llm import cloud_ledger
    except Exception:
        yield
        return
    cloud_ledger.set_path(tmp_path_factory.mktemp("cloud") / "cloud_requests.db")
    yield
    cloud_ledger.set_path(None)


@pytest.fixture(autouse=True)
def _forget_silent_models():
    """H392: a model whose answer ended empty is asked once per message for ten minutes. Many
    tests call theirs "test-model", so one test's silent model must not be another's."""
    try:
        from agents.core.llm import empty_replies
    except Exception:
        yield
        return
    empty_replies._recent.clear()
    yield
    empty_replies._recent.clear()


@pytest.fixture(autouse=True)
def _isolate_channel_reliability(tmp_path_factory):
    """Each test gets its own delivery ledger, dead targets and inbound cursors (G15):
    a Telegram offset one test saved must not become another test's backfill start."""
    try:
        from agents.core.channels import delivery_ledger
    except Exception:
        yield
        return
    store = delivery_ledger.ReliabilityStore(
        tmp_path_factory.mktemp("channel_reliability") / "channel_reliability.db")
    delivery_ledger.set_store(store)
    yield
    delivery_ledger.set_store(None)
    store.close()


_PLAN_MODE_HOMES = itertools.count()


@pytest.fixture(autouse=True)
def _isolate_plan_mode(tmp_path_factory):
    """Keep a conversation one test left in plan mode out of the next one (H668).

    The process store resolves its file once, at first use, so every later test of a pytest
    worker shared the first one's: a conversation "s" left in plan mode refused the gated
    tools of every later test that also calls its conversation "s". Each test gets a store
    of its own; a test that swaps the store itself puts this one back."""
    try:
        from agents.core.kernel import plan_mode
    except Exception:
        yield
        return
    # A name only: no directory is made until a test enters plan mode.
    home = tmp_path_factory.getbasetemp() / "plan_mode" / str(next(_PLAN_MODE_HOMES))
    previous = plan_mode.set_default_store(plan_mode.PlanModeStore(home / "plan_mode.json"))
    yield
    plan_mode.set_default_store(previous)


@pytest.fixture(autouse=True)
def _forget_the_running_plugin_gate():
    """H610: a hub that a test boots gives the HTTP client its gate, which would judge the next test's plugins."""
    yield
    from agents.core import http_client

    http_client.set_plugin_gate(None)


@pytest.fixture(autouse=True)
def _isolate_action_origin():
    """Keep one test's action-origin binding out of the next one.

    Production scopes the per-turn origin with the turn's own reset token (SEC-B5:
    a recall of untrusted memory raises it mid-turn, deliberately without a token so
    the turn's own reset scrubs it). A test that trips that escalation has no turn,
    and a pytest worker runs many files in a single context — so snapshot and restore
    around every test rather than letting the mark cross a file boundary."""
    from agents.core.action_origin import (
        bind_action_origin,
        current_action_origin,
        reset_action_origin,
    )

    token = bind_action_origin(current_action_origin())
    try:
        yield
    finally:
        reset_action_origin(token)


@pytest.fixture(autouse=True)
def _isolate_log_redaction():
    """Start every test with no process-wide log redactor installed.

    `core.log.setup_logging()` calls `install_log_redaction_everywhere()`, which
    attaches a `SecretRedactionFilter` to every handler of every logger in the
    process, and nothing takes it back off. A pytest worker runs many files in one
    process, so one call anywhere leaves every later test reading rewritten
    records — and the scanner's `high_entropy_secret` pattern is
    `[A-Za-z0-9+/_-]{32,}` with `/` inside the class, so an ordinary filesystem
    path matches it. That is how
    `test_soul_injection_guard.py::test_a_truncated_soul_logs_a_warning_naming_the_path`
    came to receive its own warning as
    `truncated: [REDACTED:high_entropy_secret].md`.

    **The installer is production code, not the tests.** `agents/run.py` calls
    `setup_logging()` at MODULE level, so importing it installs the redactor during
    COLLECTION, before any fixture has run; eight test files import it. The FastAPI
    lifespan in `agents/web.py` calls it too, so any test that drives the app
    through its lifespan installs it again. Five test files call it directly on top
    of that. There is no list of leaking files to fix, and there never will be.

    So this strips BEFORE the test, not merely after: a snapshot-and-restore
    fixture — which is what the two above do, and what this was first written as —
    treats anything installed at collection time as pre-existing and preserves it
    forever. Stripping after as well is what keeps the process tidy for whatever
    runs outside a test's own scope.

    The match is by class NAME, not `isinstance`. This repo is importable both as
    `agents.core.*` and as `core.*` (`agents/` is on `sys.path`), so one source
    file becomes two module objects with two distinct classes, and a filter
    installed through one path fails `isinstance` against the other. That is not
    hypothetical: the root `StreamHandler` was carrying a
    `core.security.log_redaction.SecretRedactionFilter` while an `isinstance` check
    written against `agents.core.security.log_redaction` reported the process
    clean. A name-based check sees both.
    """
    import logging

    def is_redactor(obj) -> bool:
        cls = type(obj)
        return (
            cls.__name__ == "SecretRedactionFilter"
            and cls.__module__.endswith("security.log_redaction")
        ) or (
            # H410's catalogue filter, installed right after it by the same call.
            cls.__name__ == "CatalogueRedactionFilter"
            and cls.__module__.endswith("log_catalogue")
        )

    def strip() -> None:
        loggers = [logging.getLogger()]
        loggers += [
            obj
            for obj in list(logging.Logger.manager.loggerDict.values())
            if isinstance(obj, logging.Logger)
        ]
        for lg in loggers:
            for handler in list(getattr(lg, "handlers", ()) or ()):
                for filt in list(getattr(handler, "filters", ()) or ()):
                    if is_redactor(filt):
                        handler.removeFilter(filt)

    strip()
    try:
        yield
    finally:
        strip()
