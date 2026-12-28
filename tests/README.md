# Test suite

**1,764 tests (1 skipped), fully offline** (mocked LLMs, channels, hardware). Run:

```bash
python -m pytest                       # whole suite (~65s)
python -m pytest tests/test_h10_3_transform_nodes.py   # one file
python -m pytest -k "arena or quality" # by keyword
python -m pytest -q -p no:cacheprovider
```

> **Optional dep:** `tests/test_heartbeat.py` (4 tests) needs **`apscheduler`**
> (`pip install apscheduler`); without it those 4 fail locally. CI has it.

## Reproducing a red shard

`scripts/test_shard.py` runs a fixed part of the suite with a known seed and keeps what happened:

```bash
python scripts/test_shard.py run --shard 2/3 --seed 7 --out /tmp/shard-2   # one third of the files
python scripts/test_shard.py rerun /tmp/shard-2                # what the failing worker ran, same order
python scripts/test_shard.py rerun /tmp/shard-2 --file tests/test_x.py     # that file alone
python scripts/test_shard.py run --file tests/test_x.py --seed 7           # from a log, without the record
```

- The seed resets `random` before every test and sets `PYTHONHASHSEED`. Without `--seed` one is
  chosen and printed. A plain `pytest` run is not seeded.
- The result directory holds `manifest.json` (seed, commit, arguments, files per worker in the order
  they ran, failures), `junit.xml`, `output.log` and `files.txt`. A rerun writes to `rerun-1`,
  `rerun-2`, … inside it and never changes the first result. Its exit code is never 0: 1 means the
  failure came back (the last line says whether with the same message, by its first line; of a test whose
  process ended it cannot say why it ended), 3 that the test ran and
  passed, 2 that it was not tried here: it is gone or skipped, or pytest is not installed in this
  Python. Passing the second time does not make the first run green.
- A run that was stopped or killed keeps the failures it had seen, and `rerun` works on it. It says
  that the run is not complete and which test was running.
- A run in which no test starts or ends for 11 minutes (`--stall-after SECONDS`) is stopped in the same way, so a
  suite that hangs names the test it hangs in instead of using up the whole time of a CI job.
- Start with `--file`. The plain rerun imports the whole shard first, as the worker did, and that
  takes minutes; a test that passes alone and fails there depends on something an earlier file left behind.
- In CI the ubuntu suite is the matrix `test-group`. To replay a red group, download its artifact
  (`gh run download <run id> -n test-group-2-attempt-1 -D /tmp/shard-2`), check out the commit it
  names, and run `rerun` on it. "Re-run failed jobs" adds `-attempt-2` beside it. The seed covers `random` and set order, not the clock, the machine's load or
  other sources of randomness (`uuid4`, `secrets`).

## With the Action Kernel on

`JARVIS_ACTION_KERNEL` and `JARVIS_UNIFIED_ACTION_API` ship off. The suite has to pass with both on as well,
because they become the default one day (`docs/decisions/2026-09-01-action-kernel-default-rail.md`):

```bash
JARVIS_ACTION_KERNEL=1 JARVIS_UNIFIED_ACTION_API=1 python scripts/test_shard.py run --file tests/test_x.py
```

- `.github/workflows/kernel-switches.yml` runs all of it that way every Sunday, and on demand.
- A test of what the hub does **without** the kernel takes the fixture `action_kernel_off` (`tests/conftest.py`).
  Do not use it to get a red test green: first find out whether the hub should have done the same with it on.
- With the kernel on, more than ten requests of one kind in a minute open its loop breaker. A test file that
  shares one hub calls `orch.loop_detector.reset()` before each test.

## Naming conventions

- **`test_hXX_Y_*.py`** — maps to a backlog item (`BACKLOG.md`). E.g.
  `test_h10_19_model_arena.py` = item **H10.19**. This is the fastest way to find
  the tests for a feature: look up the item in `BACKLOG.md`, grep the code.
- **`test_<area>.py`** — area suites (`test_autonomy*`, `test_admin*`,
  `test_workflows*`, `test_memory*`, `test_security*`, …).

## What's covered (by area)

| Area | Example test files | Covers |
|------|--------------------|--------|
| Workflows | `test_h10_3/4/6/9/11/14`, `test_workflows`, `test_h10_15_critic_node` | engine, step kinds (transform/guardrail/loop/subflow/router/critic), hierarchical, flow-decorator |
| Observability / eval | `test_h10_23_quality_monitor`, `test_h10_25_review_queue`, `test_h10_2_workflow_trace` | quality monitor + alert, review queue, tracer, datasets |
| Autonomy | `test_h12_5_autonomy_dryrun`, `test_h10_18_action_approvals`, `test_h12_11_escalation`, `test_h7_11_learning_loop_schedule` | dry-run, action approvals, escalation, learning-loop proposals |
| Memory | `test_h14_*`, `test_memory*`, `test_json_store_base` | bi-temporal KG, decay/forgetting, consolidation, eval harness, JsonStore base |
| Security | `test_h17_*`, `test_h15_4_secret_broker`, `test_h16_1_mcp_oauth` | quarantine, capability/kill-switch, audit anchor, secret broker, MCP OAuth |
| Collaboration / UI | `test_h10_1_chat_widget`, `test_h10_20_chat_rooms`, `test_h10_21_conversation_notes` | widget, rooms, notes |
| Channels / inbound | `test_h16_4_signed_triggers`, channel adapters | signed webhooks, channel round-trips (mocked) |
| LLM | `test_h13_2_grammar`, tokenizer/cost tests | GBNF grammar gen, cost, tiering |

## Conventions

- Tests are **offline + deterministic**: network is guarded, LLMs are mocked or
  injected (`handle_input` stubs), randomness is seeded.
- Endpoint tests use `fastapi.testclient.TestClient`, which triggers real app
  startup (lifespan) — so they exercise the wired orchestrator.
- Stores under test take a `tmp_path` (or `path=None` in-memory) for isolation.

See **`docs/MANUAL_TESTING.md`** for everything the offline suite *cannot* cover
(real models, live channels, external services, HUD rendering).
