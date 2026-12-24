# 14. API surface sweep — every route, every tier

> **Scope.** A complete, generated enumeration of the HTTP surface: **1150 app routes** (the figure `project-status.json` → `routes` reports) **plus 4 FastAPI doc routes** = **1154 enumerated below** — the two numbers are not a contradiction, they count different things. Across **154** groups, each with its guard tier and a copy-pasteable probe. This chapter proves a route **exists and is guarded correctly**; the *owning section* proves it **behaves correctly** — follow the §-pointer in each group heading.
> **Prereqs.** A booted server and both tokens exported. `export B=http://127.0.0.1:8080` first — every probe uses `$B`. For the Nerva Workspace groups also start the hub with `NERVA_WORKSPACE=1` and export the `nerva_ws_session` cookie values of a signed-in member (`NERVA_WS_SESSION`) and admin (`NERVA_WS_ADMIN_SESSION`); while the flag is off every `/api/workspace` route answers 404 `workspace_disabled`, which is itself a check.
> **Time.** ~90 min for the read-route sweep with the loop in 14.1; the mutating routes are exercised by their owning sections, not here.

**GENERATED FILE — do not hand-edit.** Regenerate after any route change:

```bash
python scripts/gen_api_sweep.py           # rewrite this file
python scripts/gen_api_sweep.py --check   # CI-style staleness check
```

Sources: `tests/_snapshots/route_surface.json` + `tests/_snapshots/route_auth.json`, both pinned by `tests/test_route_parity_guard.py` and `tests/test_route_auth_matrix.py`. If this file disagrees with the running server, that is itself a finding — see 14.2.

## 14.0 Tier distribution & the localhost trap

| Tier | Routes | Guard | Sweep meaning |
|---|---|---|---|
| `user` | 376 | `user_guard` (`X-User-Token`) | 403 when `NERVA_USER_TOKEN` (`JARVIS_USER_TOKEN`) is unset, 401 when set but missing/wrong |
| `admin` | 625 | `admin_guard` (`X-Admin-Token`) | must reject a user token as well as no token |
| `ws_user` | 48 | `ws_user_guard` (cookie `nerva_ws_session`, `X-CSRF-Token` on writes) | Nerva Workspace: **401** `auth_required` without a session, **403** `csrf_failed` for a write without the token; a hub token opens nothing here |
| `ws_admin` | 18 | `ws_admin_guard` (a workspace admin's session) | must reject a member's or approver's session with **403** `forbidden` |
| `open` | 87 | none by design | must expose nothing tier-gated — the highest-value leak hunt in this chapter |

> ⚠️ **The localhost trap — read before you sweep.** Tokenless requests from the box itself are allowed **by design** (`agents/web.py` `_admin_guard`). So a sweep run on the server host proves *routing*, not *authorization*: everything will answer 200 and you will learn nothing about the guards. Every tier assertion in 14.1 must be re-run 🌐 **from a second device on the LAN** (the owner's phone works). A sweep run only on localhost must be recorded as **partial — localhost bypass**, never as a passing auth test. The `ws_user`/`ws_admin` tiers have no localhost bypass: a workspace session is required from every address, so those rows test authorization even on the server host.

## 14.1 The sweep protocol

Run three passes. Pass A is a cheap existence check you can automate; passes B and C are the ones that actually test security.

**Pass A — existence & honesty (localhost, automatable).** For every read route below: expect 200, or a 4xx/503 whose body states plainly why (`{"error": "presence not available"}` is a PASS; an empty 200 that renders as fabricated data downstream is a BLOCKER). Record any 500 — an unhandled exception on a read route is at least MAJOR.

```bash
# Pass A driver — walks every read route in this chapter and flags anything unexpected.
export B=http://127.0.0.1:8080
python - <<'EOF'
import json, os, urllib.request
B = os.environ['B']
auth = json.load(open('tests/_snapshots/route_auth.json'))
hdr = {'admin': {'X-Admin-Token': os.environ.get('NERVA_ADMIN_TOKEN') or os.environ.get('JARVIS_ADMIN_TOKEN','')},
       'user':  {'X-User-Token':  os.environ.get('NERVA_USER_TOKEN') or os.environ.get('JARVIS_USER_TOKEN','')}, 'open': {},
       'ws_user':  {'Cookie': 'nerva_ws_session=' + os.environ.get('NERVA_WS_SESSION','')},
       'ws_admin': {'Cookie': 'nerva_ws_session=' + os.environ.get('NERVA_WS_ADMIN_SESSION','')}}
for route, tier in sorted(auth.items()):
    m, p = route.split(' ', 1)
    if m != 'GET' or '{' in p: continue          # templated + mutating: owning section
    req = urllib.request.Request(B + p, headers=hdr.get(tier, {}))
    try:
        with urllib.request.urlopen(req, timeout=20) as r: code = r.status
    except Exception as e: code = getattr(e, 'code', repr(e))
    if code != 200: print(f'{code}  {tier:5s}  {route}')
print('done — every line above needs an explanation in the run record')
EOF
```

**Pass B — tier enforcement 🌐 (second device, the real test).** From another device on the LAN, for a sample of at least **10 `admin`**, **10 `user`** and **all `open`** routes: no token → expected 401/403; a *user* token on an *admin* route → still rejected; the correct token → 200. Any admin route answering a user token is a **BLOCKER**. For the Nerva Workspace tiers: a member's session on a `ws_admin` route → **403** `forbidden`; a hub token without a session on any `ws_*` route → **401** `auth_required`. Either answering 200 is a **BLOCKER**.

**Pass C — payload-tier leak hunt.** For every `user`-tier and `open` route that returns a collection, read the body and ask: *does this contain anything the admin tier is meant to gate?* (drafts, tool results, secrets, payloads, household identifiers). The worked example is `GET /tasks`: it is user-tier while every `/autonomy/*` read is admin, so `format_task` (`agents/core/routers/dashboard.py`, BACKLOG **TASK-5**) strips `payload` and `result` on all three view paths — confirm both keys are **absent** from every task in `/tasks`, `/tasks?view=running` and `/tasks?view=history`, then hunt for others. Either key reappearing there, or any new instance elsewhere, is a **MAJOR** finding.

## 14.2 Snapshot & contract drift

| ID | Check | Do | Expect | Fail |
|----|-------|----|--------|------|
| API-000a | The running server matches the snapshots | compare `GET /openapi.json` paths against `route_surface.json` | identical sets | MAJOR — a route exists that no snapshot, auth matrix or test knows about |
| API-000b | Snapshot guards are green | `python -m pytest tests/test_route_parity_guard.py tests/test_route_auth_matrix.py -q` | pass | BLOCKER — the auth matrix is the security contract |
| API-000c | Generated TS types match | the `openapi-types` CI job (`.github/workflows/ci.yml`) / `frontend/src/api/schema.gen.ts` | no drift | MINOR |
| API-000d | This chapter is current | `python scripts/gen_api_sweep.py --check` | clean | MINOR — regenerate and note it |

## 14.3.a2a `/api/a2a` — 10 routes · behaviour owned by §08

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-001 | `POST` | `/api/a2a/card` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-002 | `GET` | `/api/a2a/inbox` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/a2a/inbox` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-003 | `POST` | `/api/a2a/inbox/{task_id}/decide` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-004 | `GET` | `/api/a2a/peers` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/a2a/peers` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-005 | `POST` | `/api/a2a/peers` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-006 | `DELETE` | `/api/a2a/peers/{peer_id}` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-007 | `DELETE` | `/api/a2a/peers/{peer_id}/outbound` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-008 | `PUT` | `/api/a2a/peers/{peer_id}/outbound` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-009 | `POST` | `/api/a2a/peers/{peer_id}/policy` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-010 | `POST` | `/api/a2a/task` | `open` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.acp `/api/acp` — 5 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-011 | `GET` | `/api/acp/sessions` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/acp/sessions` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-012 | `POST` | `/api/acp/sessions` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-013 | `DELETE` | `/api/acp/sessions/{session_id}` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-014 | `POST` | `/api/acp/sessions/{session_id}/lease` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-015 | `POST` | `/api/acp/sessions/{session_id}/mcp` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |

## 14.3.acquisition `/api/acquisition` — 8 routes · behaviour owned by §10 · 12

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-016 | `GET` | `/api/acquisition/events` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/acquisition/events` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-017 | `GET` | `/api/acquisition/ledger/export` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/acquisition/ledger/export` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-018 | `POST` | `/api/acquisition/ledger/purge` | `admin` | mutating — needs a body; exercise it in §10 · 12 | **401/403** with no token · state actually changes only on a valid call |
| API-019 | `GET` | `/api/acquisition/requests` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/acquisition/requests` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-020 | `GET` | `/api/acquisition/status` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/acquisition/status` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-021 | `POST` | `/api/acquisition/{name}/revoke` | `admin` | mutating — needs a body; exercise it in §10 · 12 | **401/403** with no token · state actually changes only on a valid call |
| API-022 | `POST` | `/api/acquisition/{name}/rollback` | `admin` | mutating — needs a body; exercise it in §10 · 12 | **401/403** with no token · state actually changes only on a valid call |
| API-023 | `POST` | `/api/acquisition/{request_id}/drive` | `admin` | mutating — needs a body; exercise it in §10 · 12 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.actions `/api/actions` — 5 routes · behaviour owned by §07

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-024 | `GET` | `/api/actions` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/actions` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-025 | `POST` | `/api/actions/groups/{group_id}/reject` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-026 | `GET` | `/api/actions/pending` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/actions/pending` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-027 | `POST` | `/api/actions/request` | `user` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-028 | `POST` | `/api/actions/{action_id}/decide` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.admin `/api/admin` — 150 routes · behaviour owned by §05 · 08

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-029 | `POST` | `/api/admin/agents` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-030 | `GET` | `/api/admin/agents/roster` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/agents/roster` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-031 | `GET` | `/api/admin/agents/stats` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/agents/stats` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-032 | `PUT` | `/api/admin/agents/{agent_id}` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-033 | `GET` | `/api/admin/agents/{agent_id}/config` | `admin` | `GET $B/api/admin/agents/{agent_id}/config` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-034 | `POST` | `/api/admin/agents/{agent_id}/description/draft` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-035 | `POST` | `/api/admin/agents/{agent_id}/rename` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-036 | `POST` | `/api/admin/agents/{agent_id}/restore` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-037 | `POST` | `/api/admin/agents/{agent_id}/retire` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-038 | `PUT` | `/api/admin/agents/{agent_id}/soul` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-039 | `GET` | `/api/admin/apm` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/apm` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-040 | `GET` | `/api/admin/audit` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/audit` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-041 | `GET` | `/api/admin/backup` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/backup` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-042 | `POST` | `/api/admin/backup` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-043 | `GET` | `/api/admin/backup/checkpoints` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/backup/checkpoints` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-044 | `GET` | `/api/admin/backup/checkpoints/{checkpoint_id}/diff` | `admin` | `GET $B/api/admin/backup/checkpoints/{checkpoint_id}/diff` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-045 | `GET` | `/api/admin/backup/download` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/backup/download` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-046 | `POST` | `/api/admin/backup/download-ticket` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-047 | `DELETE` | `/api/admin/backup/restore` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-048 | `POST` | `/api/admin/backup/restore` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-049 | `PUT` | `/api/admin/backup/upload` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-050 | `POST` | `/api/admin/backup/verify` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-051 | `GET` | `/api/admin/channels/config` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/channels/config` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-052 | `PUT` | `/api/admin/channels/{channel_id}/config` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-053 | `PUT` | `/api/admin/channels/{channel_id}/secret` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-054 | `DELETE` | `/api/admin/channels/{channel_id}/secret/{name}` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-055 | `GET` | `/api/admin/chatgpt-plan` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/chatgpt-plan` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-056 | `POST` | `/api/admin/chatgpt-plan/connect` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-057 | `POST` | `/api/admin/chatgpt-plan/disconnect` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-058 | `GET` | `/api/admin/chatgpt-plan/models` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/chatgpt-plan/models` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-059 | `POST` | `/api/admin/chatgpt-plan/select` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-060 | `GET` | `/api/admin/config/map` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/config/map` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-061 | `GET` | `/api/admin/config/names` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/config/names` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-062 | `POST` | `/api/admin/config/reload` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-063 | `POST` | `/api/admin/config/unset` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-064 | `PUT` | `/api/admin/config/value` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-065 | `GET` | `/api/admin/env` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/env` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-066 | `GET` | `/api/admin/env/sources` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/env/sources` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-067 | `POST` | `/api/admin/export` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-068 | `POST` | `/api/admin/forget` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-069 | `GET` | `/api/admin/inspector` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/inspector` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-070 | `GET` | `/api/admin/integrations` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/integrations` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-071 | `DELETE` | `/api/admin/integrations/apps/{service}` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-072 | `PUT` | `/api/admin/integrations/apps/{service}` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-073 | `PUT` | `/api/admin/integrations/local` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-074 | `POST` | `/api/admin/integrations/proof` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-075 | `DELETE` | `/api/admin/integrations/search-choice` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-076 | `DELETE` | `/api/admin/integrations/video-choice` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-077 | `DELETE` | `/api/admin/integrations/{entry_id}/key` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-078 | `PUT` | `/api/admin/integrations/{entry_id}/key` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-079 | `POST` | `/api/admin/integrations/{entry_id}/test` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-080 | `POST` | `/api/admin/integrations/{entry_id}/use` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-081 | `GET` | `/api/admin/llm/builtin-models` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/llm/builtin-models` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-082 | `PUT` | `/api/admin/llm/builtin-models` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-083 | `GET` | `/api/admin/llm/custom-endpoints` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/llm/custom-endpoints` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-084 | `POST` | `/api/admin/llm/custom-endpoints` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-085 | `DELETE` | `/api/admin/llm/custom-endpoints/active` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-086 | `DELETE` | `/api/admin/llm/custom-endpoints/{key}` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-087 | `PUT` | `/api/admin/llm/custom-endpoints/{key}` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-088 | `PUT` | `/api/admin/llm/custom-endpoints/{key}/activate` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-089 | `DELETE` | `/api/admin/llm/custom-endpoints/{key}/credential` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-090 | `GET` | `/api/admin/llm/custom-endpoints/{key}/credential` | `admin` | `GET $B/api/admin/llm/custom-endpoints/{key}/credential` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-091 | `PUT` | `/api/admin/llm/custom-endpoints/{key}/credential` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-092 | `POST` | `/api/admin/llm/custom-endpoints/{key}/validate` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-093 | `DELETE` | `/api/admin/llm/provider-credentials` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-094 | `GET` | `/api/admin/llm/provider-credentials` | `admin` | `curl -sS -G -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" --data-urlencode "provider=$INSTALLED_SIGNED_PROVIDER" --data-urlencode "package_hash=$APPROVED_PROVIDER_PACKAGE_HASH" "$B/api/admin/llm/provider-credentials"` — set both query values from an explicitly installed provider and its exact approved package hash | **200** metadata only for that runnable signed target (never the secret value) · **409** `provider_credential_refused` for a synthetic, unknown or unapproved target · **422** `invalid_provider_credential_request` for a bare GET without both required query fields or malformed input |
| API-095 | `PUT` | `/api/admin/llm/provider-credentials` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-096 | `DELETE` | `/api/admin/llm/provider-selection` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-097 | `GET` | `/api/admin/llm/provider-selection` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/llm/provider-selection` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-098 | `PUT` | `/api/admin/llm/provider-selection` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-099 | `POST` | `/api/admin/llm/providers/probe` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-100 | `POST` | `/api/admin/llm/test` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-101 | `GET` | `/api/admin/local-fallbacks` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/local-fallbacks` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-102 | `PUT` | `/api/admin/local-fallbacks` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-103 | `GET` | `/api/admin/local-profiles` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/local-profiles` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-104 | `GET` | `/api/admin/local-profiles/{name}/{area}` | `admin` | `GET $B/api/admin/local-profiles/{name}/{area}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-105 | `POST` | `/api/admin/local-profiles/{name}/{area}/{action}` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-106 | `GET` | `/api/admin/logs` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/logs` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-107 | `GET` | `/api/admin/mcp` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/mcp` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-108 | `POST` | `/api/admin/mcp` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-109 | `GET` | `/api/admin/mcp/catalog` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/mcp/catalog` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-110 | `POST` | `/api/admin/mcp/catalog/install` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-111 | `POST` | `/api/admin/mcp/catalog/preview` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-112 | `POST` | `/api/admin/mcp/catalog/reviews` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-113 | `POST` | `/api/admin/mcp/elicitations/{card_id}/answer` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-114 | `POST` | `/api/admin/mcp/probe` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-115 | `POST` | `/api/admin/mcp/reviews` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-116 | `DELETE` | `/api/admin/mcp/reviews/{review_id}` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-117 | `POST` | `/api/admin/mcp/reviews/{review_id}/install` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-118 | `POST` | `/api/admin/mcp/reviews/{review_id}/probe` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-119 | `DELETE` | `/api/admin/mcp/{name}` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-120 | `PATCH` | `/api/admin/mcp/{name}` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-121 | `POST` | `/api/admin/mcp/{name}/connect` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-122 | `DELETE` | `/api/admin/mcp/{name}/consent` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-123 | `POST` | `/api/admin/mcp/{name}/consent` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-124 | `POST` | `/api/admin/mcp/{name}/disconnect` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-125 | `GET` | `/api/admin/mcp/{name}/log` | `admin` | `GET $B/api/admin/mcp/{name}/log` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-126 | `DELETE` | `/api/admin/mcp/{name}/oauth` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-127 | `GET` | `/api/admin/mcp/{name}/oauth` | `admin` | `GET $B/api/admin/mcp/{name}/oauth` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-128 | `POST` | `/api/admin/mcp/{name}/oauth/callback` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-129 | `POST` | `/api/admin/mcp/{name}/oauth/start` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-130 | `POST` | `/api/admin/mcp/{name}/probe` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-131 | `POST` | `/api/admin/mcp/{name}/refresh` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-132 | `POST` | `/api/admin/mcp/{name}/review` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-133 | `POST` | `/api/admin/mcp/{name}/revoke` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-134 | `POST` | `/api/admin/memory/clear` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-135 | `GET` | `/api/admin/network/calls` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/network/calls` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-136 | `GET` | `/api/admin/ops/actions/stream` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/ops/actions/stream` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-137 | `GET` | `/api/admin/ops/actions/{action_id}` | `admin` | `GET $B/api/admin/ops/actions/{action_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-138 | `POST` | `/api/admin/ops/restart` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-139 | `GET` | `/api/admin/ops/update` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/ops/update` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-140 | `POST` | `/api/admin/ops/update/apply` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-141 | `POST` | `/api/admin/ops/update/fetch` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-142 | `GET` | `/api/admin/ops/update/plan` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/ops/update/plan` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-143 | `GET` | `/api/admin/ops/update/receipts` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/ops/update/receipts` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-144 | `POST` | `/api/admin/ops/update/rollback` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-145 | `POST` | `/api/admin/ops/update/trust` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-146 | `GET` | `/api/admin/profile-bundle` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/profile-bundle` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-147 | `POST` | `/api/admin/profile-bundle/import` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-148 | `POST` | `/api/admin/profile-bundle/preview` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-149 | `GET` | `/api/admin/prompts/{agent_id}/ab` | `admin` | `GET $B/api/admin/prompts/{agent_id}/ab` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-150 | `POST` | `/api/admin/prompts/{agent_id}/ab` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-151 | `POST` | `/api/admin/prompts/{agent_id}/commit` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-152 | `GET` | `/api/admin/prompts/{agent_id}/diff` | `admin` | `GET $B/api/admin/prompts/{agent_id}/diff` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-153 | `GET` | `/api/admin/prompts/{agent_id}/history` | `admin` | `GET $B/api/admin/prompts/{agent_id}/history` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-154 | `POST` | `/api/admin/prompts/{agent_id}/preview` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-155 | `POST` | `/api/admin/prompts/{agent_id}/rollback` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-156 | `GET` | `/api/admin/prompts/{agent_id}/version/{version}` | `admin` | `GET $B/api/admin/prompts/{agent_id}/version/{version}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-157 | `GET` | `/api/admin/retention` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/retention` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-158 | `POST` | `/api/admin/rotate-tokens` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-159 | `GET` | `/api/admin/secret-sources` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/secret-sources` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-160 | `POST` | `/api/admin/secret-sources/refresh` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-161 | `GET` | `/api/admin/settings` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/settings` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-162 | `GET` | `/api/admin/settings/export` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/settings/export` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-163 | `POST` | `/api/admin/settings/import` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-164 | `POST` | `/api/admin/settings/reseed` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-165 | `GET` | `/api/admin/settings/resets` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/settings/resets` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-166 | `POST` | `/api/admin/settings/undo` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-167 | `GET` | `/api/admin/settings/{category}` | `admin` | `GET $B/api/admin/settings/{category}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-168 | `PUT` | `/api/admin/settings/{category}` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-169 | `POST` | `/api/admin/settings/{category}/reset` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-170 | `GET` | `/api/admin/stats` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/stats` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-171 | `GET` | `/api/admin/task-models` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/task-models` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-172 | `PUT` | `/api/admin/task-models` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-173 | `GET` | `/api/admin/tool-events` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/tool-events` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-174 | `GET` | `/api/admin/voice/commands` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/voice/commands` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-175 | `POST` | `/api/admin/voice/commands` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-176 | `GET` | `/api/admin/widgets` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/admin/widgets` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-177 | `POST` | `/api/admin/widgets` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |
| API-178 | `DELETE` | `/api/admin/widgets/{token}` | `admin` | mutating — needs a body; exercise it in §05 · 08 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.agent-templates `/api/agent-templates` — 2 routes · behaviour owned by §05

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-179 | `GET` | `/api/agent-templates` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/agent-templates` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-180 | `POST` | `/api/agent-templates/instantiate` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.agents `/api/agents` — 5 routes · behaviour owned by §02

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-181 | `GET` | `/api/agents` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/agents` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-182 | `GET` | `/api/agents/history` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/agents/history` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-183 | `POST` | `/api/agents/opinions` | `admin` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-184 | `GET` | `/api/agents/{agent_id}/history` | `user` | `GET $B/api/agents/{agent_id}/history` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-185 | `GET` | `/api/agents/{agent_id}/soul` | `user` | `GET $B/api/agents/{agent_id}/soul` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |

## 14.3.ambient `/api/ambient` — 4 routes · behaviour owned by §12

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-186 | `GET` | `/api/ambient/monitors` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/ambient/monitors` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-187 | `POST` | `/api/ambient/monitors` | `admin` | mutating — needs a body; exercise it in §12 | **401/403** with no token · state actually changes only on a valid call |
| API-188 | `DELETE` | `/api/ambient/monitors/{monitor_id}` | `admin` | mutating — needs a body; exercise it in §12 | **401/403** with no token · state actually changes only on a valid call |
| API-189 | `PUT` | `/api/ambient/monitors/{monitor_id}` | `admin` | mutating — needs a body; exercise it in §12 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.analytics `/api/analytics` — 5 routes · behaviour owned by §09

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-190 | `GET` | `/api/analytics/cost` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/analytics/cost` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-191 | `POST` | `/api/analytics/event` | `open` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-192 | `GET` | `/api/analytics/locality` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/analytics/locality` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-193 | `GET` | `/api/analytics/model-tiers` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/analytics/model-tiers` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-194 | `GET` | `/api/analytics/session-usage` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/analytics/session-usage` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.arena `/api/arena` — 4 routes · behaviour owned by §10

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-195 | `GET` | `/api/arena/leaderboard` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/arena/leaderboard` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-196 | `GET` | `/api/arena/match/{match_id}` | `user` | `GET $B/api/arena/match/{match_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-197 | `POST` | `/api/arena/run` | `user` | mutating — needs a body; exercise it in §10 | **401/403** with no token · state actually changes only on a valid call |
| API-198 | `POST` | `/api/arena/vote` | `user` | mutating — needs a body; exercise it in §10 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.artifacts `/api/artifacts` — 5 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-199 | `GET` | `/api/artifacts` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/artifacts` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-200 | `POST` | `/api/artifacts` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-201 | `DELETE` | `/api/artifacts/{artifact_id}` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-202 | `GET` | `/api/artifacts/{artifact_id}/blob` | `user` | `GET $B/api/artifacts/{artifact_id}/blob` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-203 | `POST` | `/api/artifacts/{artifact_id}/pin` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |

## 14.3.auth `/api/auth` — 4 routes · behaviour owned by §08

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-204 | `POST` | `/api/auth/login` | `open` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-205 | `POST` | `/api/auth/logout` | `open` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-206 | `POST` | `/api/auth/logout-all` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-207 | `GET` | `/api/auth/session` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/auth/session` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.autonomy `/api/autonomy` — 6 routes · behaviour owned by §07

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-208 | `POST` | `/api/autonomy/call` | `user` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-209 | `POST` | `/api/autonomy/escalate` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-210 | `GET` | `/api/autonomy/escalation/targets` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/autonomy/escalation/targets` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-211 | `POST` | `/api/autonomy/kanban/dispatch` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-212 | `POST` | `/api/autonomy/preview` | `user` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-213 | `GET` | `/api/autonomy/tasks/{task_id}/preview` | `admin` | `GET $B/api/autonomy/tasks/{task_id}/preview` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |

## 14.3.backup `/api/backup` — 1 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-214 | `POST` | `/api/backup/download` | `open` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |

## 14.3.brain `/api/brain` — 1 routes · behaviour owned by §06

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-215 | `GET` | `/api/brain/summary` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/brain/summary` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.browser `/api/browser` — 26 routes · behaviour owned by §12

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-216 | `GET` | `/api/browser/broker` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/browser/broker` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-217 | `GET` | `/api/browser/broker/artifacts/{artifact_id}/download` | `user` | `GET $B/api/browser/broker/artifacts/{artifact_id}/download` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-218 | `POST` | `/api/browser/broker/artifacts/{artifact_id}/download-ticket` | `user` | mutating — needs a body; exercise it in §12 | **401/403** with no token · state actually changes only on a valid call |
| API-219 | `PUT` | `/api/browser/broker/artifacts/{artifact_id}/upload` | `user` | mutating — needs a body; exercise it in §12 | **401/403** with no token · state actually changes only on a valid call |
| API-220 | `GET` | `/api/browser/broker/commands/{command_id}` | `user` | `GET $B/api/browser/broker/commands/{command_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-221 | `POST` | `/api/browser/broker/controller/{session_id}/commands/{command_id}/result` | `user` | mutating — needs a body; exercise it in §12 | **401/403** with no token · state actually changes only on a valid call |
| API-222 | `POST` | `/api/browser/broker/controller/{session_id}/detach` | `user` | mutating — needs a body; exercise it in §12 | **401/403** with no token · state actually changes only on a valid call |
| API-223 | `POST` | `/api/browser/broker/controller/{session_id}/heartbeat` | `user` | mutating — needs a body; exercise it in §12 | **401/403** with no token · state actually changes only on a valid call |
| API-224 | `POST` | `/api/browser/broker/controller/{session_id}/poll` | `user` | mutating — needs a body; exercise it in §12 | **401/403** with no token · state actually changes only on a valid call |
| API-225 | `POST` | `/api/browser/broker/sessions` | `admin` | mutating — needs a body; exercise it in §12 | **401/403** with no token · state actually changes only on a valid call |
| API-226 | `DELETE` | `/api/browser/broker/sessions/{session_id}` | `admin` | mutating — needs a body; exercise it in §12 | **401/403** with no token · state actually changes only on a valid call |
| API-227 | `POST` | `/api/browser/broker/sessions/{session_id}/artifacts/upload-ticket` | `admin` | mutating — needs a body; exercise it in §12 | **401/403** with no token · state actually changes only on a valid call |
| API-228 | `POST` | `/api/browser/broker/sessions/{session_id}/handback` | `admin` | mutating — needs a body; exercise it in §12 | **401/403** with no token · state actually changes only on a valid call |
| API-229 | `POST` | `/api/browser/broker/sessions/{session_id}/steps` | `admin` | mutating — needs a body; exercise it in §12 | **401/403** with no token · state actually changes only on a valid call |
| API-230 | `POST` | `/api/browser/broker/sessions/{session_id}/takeover` | `admin` | mutating — needs a body; exercise it in §12 | **401/403** with no token · state actually changes only on a valid call |
| API-231 | `POST` | `/api/browser/broker/sessions/{session_id}/vault-fill` | `admin` | mutating — needs a body; exercise it in §12 | **401/403** with no token · state actually changes only on a valid call |
| API-232 | `POST` | `/api/browser/check` | `user` | mutating — needs a body; exercise it in §12 | **401/403** with no token · state actually changes only on a valid call |
| API-233 | `POST` | `/api/browser/plan/preview` | `user` | mutating — needs a body; exercise it in §12 | **401/403** with no token · state actually changes only on a valid call |
| API-234 | `GET` | `/api/browser/recordings` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/browser/recordings` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-235 | `DELETE` | `/api/browser/recordings/{name}` | `admin` | mutating — needs a body; exercise it in §12 | **401/403** with no token · state actually changes only on a valid call |
| API-236 | `GET` | `/api/browser/recordings/{name}` | `admin` | `GET $B/api/browser/recordings/{name}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-237 | `GET` | `/api/browser/sessions` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/browser/sessions` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-238 | `POST` | `/api/browser/sessions/{session_id}/close` | `admin` | mutating — needs a body; exercise it in §12 | **401/403** with no token · state actually changes only on a valid call |
| API-239 | `POST` | `/api/browser/sessions/{session_id}/handoff` | `admin` | mutating — needs a body; exercise it in §12 | **401/403** with no token · state actually changes only on a valid call |
| API-240 | `GET` | `/api/browser/status` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/browser/status` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-241 | `GET` | `/api/browser/tasks/{task_id}` | `admin` | `GET $B/api/browser/tasks/{task_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |

## 14.3.canvas `/api/canvas` — 11 routes · behaviour owned by §05

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-242 | `GET` | `/api/canvas` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/canvas` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-243 | `POST` | `/api/canvas/blender-export` | `admin` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-244 | `POST` | `/api/canvas/blender-preview` | `admin` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-245 | `POST` | `/api/canvas/clear` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-246 | `POST` | `/api/canvas/export` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-247 | `POST` | `/api/canvas/office-edit` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-248 | `POST` | `/api/canvas/office-preview` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-249 | `GET` | `/api/canvas/pointers` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/canvas/pointers` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-250 | `POST` | `/api/canvas/post` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-251 | `DELETE` | `/api/canvas/{el_id}` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-252 | `POST` | `/api/canvas/{el_id}/pin` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.capabilities `/api/capabilities` — 2 routes · behaviour owned by §04

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-253 | `GET` | `/api/capabilities` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/capabilities` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-254 | `POST` | `/api/capabilities/skills/{name}/verify` | `admin` | mutating — needs a body; exercise it in §04 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.capture `/api/capture` — 7 routes · behaviour owned by §09

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-255 | `GET` | `/api/capture` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/capture` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-256 | `POST` | `/api/capture/clear` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-257 | `GET` | `/api/capture/export` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/capture/export` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-258 | `POST` | `/api/capture/ingest` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-259 | `GET` | `/api/capture/status` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/capture/status` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-260 | `POST` | `/api/capture/surfaces` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-261 | `DELETE` | `/api/capture/{rec_id}` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.channels `/api/channels` — 16 routes · behaviour owned by §11

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-262 | `POST` | `/api/channels/dead-targets/clear` | `admin` | mutating — needs a body; exercise it in §11 | **401/403** with no token · state actually changes only on a valid call |
| API-263 | `GET` | `/api/channels/deliveries` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/channels/deliveries` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-264 | `GET` | `/api/channels/inbox` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/channels/inbox` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-265 | `GET` | `/api/channels/inbox/status` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/channels/inbox/status` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-266 | `GET` | `/api/channels/inbox/{thread_id}` | `user` | `GET $B/api/channels/inbox/{thread_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-267 | `POST` | `/api/channels/inbox/{thread_id}/reply` | `user` | mutating — needs a body; exercise it in §11 | **401/403** with no token · state actually changes only on a valid call |
| API-268 | `GET` | `/api/channels/pairing` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/channels/pairing` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-269 | `POST` | `/api/channels/pairing/clear-pending` | `admin` | mutating — needs a body; exercise it in §11 | **401/403** with no token · state actually changes only on a valid call |
| API-270 | `POST` | `/api/channels/pairing/code` | `admin` | mutating — needs a body; exercise it in §11 | **401/403** with no token · state actually changes only on a valid call |
| API-271 | `POST` | `/api/channels/pairing/decide` | `admin` | mutating — needs a body; exercise it in §11 | **401/403** with no token · state actually changes only on a valid call |
| API-272 | `POST` | `/api/channels/pairing/link` | `admin` | mutating — needs a body; exercise it in §11 | **401/403** with no token · state actually changes only on a valid call |
| API-273 | `POST` | `/api/channels/pairing/link/revoke` | `admin` | mutating — needs a body; exercise it in §11 | **401/403** with no token · state actually changes only on a valid call |
| API-274 | `POST` | `/api/channels/pairing/request` | `open` | mutating — needs a body; exercise it in §11 | **401/403** with no token · state actually changes only on a valid call |
| API-275 | `POST` | `/api/channels/send` | `admin` | mutating — needs a body; exercise it in §11 | **401/403** with no token · state actually changes only on a valid call |
| API-276 | `GET` | `/api/channels/send-rate-limit` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/channels/send-rate-limit` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-277 | `GET` | `/api/channels/targets` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/channels/targets` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.chat `/api/chat` — 1 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-278 | `POST` | `/api/chat/cloud-history/preview` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |

## 14.3.coach `/api/coach` — 3 routes · behaviour owned by §05

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-279 | `POST` | `/api/coach/curriculum` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-280 | `POST` | `/api/coach/review` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-281 | `POST` | `/api/coach/session` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.code-review `/api/code-review` — 6 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-282 | `GET` | `/api/code-review/diff` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/code-review/diff` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-283 | `GET` | `/api/code-review/sessions` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/code-review/sessions` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-284 | `POST` | `/api/code-review/sessions` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-285 | `POST` | `/api/code-review/sessions/{review_id}/comments` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-286 | `PATCH` | `/api/code-review/sessions/{review_id}/comments/{comment_id}` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-287 | `POST` | `/api/code-review/sessions/{review_id}/pr-draft` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |

## 14.3.codeintel `/api/codeintel` — 9 routes · behaviour owned by §09

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-288 | `POST` | `/api/codeintel/lsp/install` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-289 | `DELETE` | `/api/codeintel/lsp/install/{server}` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-290 | `POST` | `/api/codeintel/lsp/start` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-291 | `GET` | `/api/codeintel/lsp/status` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/codeintel/lsp/status` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-292 | `POST` | `/api/codeintel/lsp/stop` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-293 | `POST` | `/api/codeintel/lsp/trust` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-294 | `POST` | `/api/codeintel/reindex` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-295 | `GET` | `/api/codeintel/search` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/codeintel/search` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-296 | `GET` | `/api/codeintel/stats` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/codeintel/stats` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.cognition `/api/cognition` — 8 routes · behaviour owned by §09

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-297 | `GET` | `/api/cognition` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/cognition` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-298 | `GET` | `/api/cognition/ensemble` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/cognition/ensemble` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-299 | `GET` | `/api/cognition/honesty` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/cognition/honesty` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-300 | `GET` | `/api/cognition/learning` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/cognition/learning` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-301 | `GET` | `/api/cognition/memory` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/cognition/memory` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-302 | `GET` | `/api/cognition/personality` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/cognition/personality` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-303 | `GET` | `/api/cognition/status` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/cognition/status` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-304 | `GET` | `/api/cognition/stream` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/cognition/stream` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.commands `/api/commands` — 1 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-305 | `GET` | `/api/commands` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/commands` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.company `/api/company` — 7 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-306 | `POST` | `/api/company/goals` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-307 | `GET` | `/api/company/runs` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/company/runs` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-308 | `GET` | `/api/company/runs/{run_id}` | `user` | `GET $B/api/company/runs/{run_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-309 | `POST` | `/api/company/runs/{run_id}/barrier/clear` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-310 | `POST` | `/api/company/runs/{run_id}/stop` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-311 | `POST` | `/api/company/runs/{run_id}/subgoals` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-312 | `GET` | `/api/company/waiting` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/company/waiting` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.context `/api/context` — 1 routes · behaviour owned by §09

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-313 | `POST` | `/api/context/compress` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.context-refs `/api/context-refs` — 1 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-314 | `GET` | `/api/context-refs` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/context-refs` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.cost `/api/cost` — 1 routes · behaviour owned by §09

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-315 | `GET` | `/api/cost` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/cost` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.creative `/api/creative` — 5 routes · behaviour owned by §05

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-316 | `POST` | `/api/creative/export-packs` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-317 | `POST` | `/api/creative/plan` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-318 | `POST` | `/api/creative/publish/checklist` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-319 | `POST` | `/api/creative/publish/package` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-320 | `POST` | `/api/creative/subtitles` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.curator `/api/curator` — 10 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-321 | `GET` | `/api/curator/backups` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/curator/backups` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-322 | `GET` | `/api/curator/ledger` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/curator/ledger` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-323 | `GET` | `/api/curator/list-archived` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/curator/list-archived` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-324 | `GET` | `/api/curator/list-unmanaged` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/curator/list-unmanaged` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-325 | `POST` | `/api/curator/preview` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-326 | `GET` | `/api/curator/reports` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/curator/reports` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-327 | `GET` | `/api/curator/reports/{report_id}` | `admin` | `GET $B/api/curator/reports/{report_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-328 | `POST` | `/api/curator/request` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-329 | `GET` | `/api/curator/status` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/curator/status` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-330 | `GET` | `/api/curator/usage` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/curator/usage` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.dashboard `/api/dashboard` — 6 routes · behaviour owned by §05

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-331 | `GET` | `/api/dashboard/today` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/dashboard/today` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-332 | `GET` | `/api/dashboard/today/entries` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/dashboard/today/entries` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-333 | `POST` | `/api/dashboard/today/entries` | `admin` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-334 | `DELETE` | `/api/dashboard/today/entries/{entry_id}` | `admin` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-335 | `GET` | `/api/dashboard/today/entries/{entry_id}` | `user` | `GET $B/api/dashboard/today/entries/{entry_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-336 | `PATCH` | `/api/dashboard/today/entries/{entry_id}` | `admin` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.design-manifest `/api/design-manifest` — 1 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-337 | `GET` | `/api/design-manifest` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/design-manifest` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.desktop `/api/desktop` — 4 routes · behaviour owned by §06

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-338 | `GET` | `/api/desktop/allowlist` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/desktop/allowlist` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-339 | `POST` | `/api/desktop/plan` | `user` | mutating — needs a body; exercise it in §06 | **401/403** with no token · state actually changes only on a valid call |
| API-340 | `POST` | `/api/desktop/preview` | `user` | mutating — needs a body; exercise it in §06 | **401/403** with no token · state actually changes only on a valid call |
| API-341 | `POST` | `/api/desktop/run` | `user` | mutating — needs a body; exercise it in §06 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.digest `/api/digest` — 1 routes · behaviour owned by §07

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-342 | `POST` | `/api/digest/run` | `user` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.eval `/api/eval` — 4 routes · behaviour owned by §10

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-343 | `GET` | `/api/eval/datasets` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/eval/datasets` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-344 | `POST` | `/api/eval/datasets/run` | `user` | mutating — needs a body; exercise it in §10 | **401/403** with no token · state actually changes only on a valid call |
| API-345 | `GET` | `/api/eval/datasets/{name}/compare` | `user` | `GET $B/api/eval/datasets/{name}/compare` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-346 | `GET` | `/api/eval/datasets/{name}/runs` | `user` | `GET $B/api/eval/datasets/{name}/runs` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |

## 14.3.feedback `/api/feedback` — 2 routes · behaviour owned by §10

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-347 | `POST` | `/api/feedback` | `user` | mutating — needs a body; exercise it in §10 | **401/403** with no token · state actually changes only on a valid call |
| API-348 | `GET` | `/api/feedback/summary` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/feedback/summary` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.files `/api/files` — 8 routes · behaviour owned by §08

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-349 | `POST` | `/api/files/delete` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-350 | `GET` | `/api/files/download` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/files/download` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-351 | `GET` | `/api/files/list` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/files/list` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-352 | `POST` | `/api/files/mkdir` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-353 | `GET` | `/api/files/read` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/files/read` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-354 | `POST` | `/api/files/rename` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-355 | `GET` | `/api/files/roots` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/files/roots` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-356 | `PUT` | `/api/files/upload` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.finance `/api/finance` — 1 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-357 | `GET` | `/api/finance/accounts` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/finance/accounts` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.gateways `/api/gateways` — 21 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-358 | `GET` | `/api/gateways` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/gateways` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-359 | `POST` | `/api/gateways` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-360 | `GET` | `/api/gateways/launch` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/gateways/launch` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-361 | `PUT` | `/api/gateways/launch` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-362 | `GET` | `/api/gateways/ssh-hosts` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/gateways/ssh-hosts` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-363 | `GET` | `/api/gateways/updates` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/gateways/updates` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-364 | `POST` | `/api/gateways/updates` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-365 | `DELETE` | `/api/gateways/{gateway_id}` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-366 | `PUT` | `/api/gateways/{gateway_id}` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-367 | `DELETE` | `/api/gateways/{gateway_id}/hub/{path:path}` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-368 | `GET` | `/api/gateways/{gateway_id}/hub/{path:path}` | `admin` | `GET $B/api/gateways/{gateway_id}/hub/{path:path}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-369 | `PATCH` | `/api/gateways/{gateway_id}/hub/{path:path}` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-370 | `POST` | `/api/gateways/{gateway_id}/hub/{path:path}` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-371 | `PUT` | `/api/gateways/{gateway_id}/hub/{path:path}` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-372 | `POST` | `/api/gateways/{gateway_id}/primary` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-373 | `POST` | `/api/gateways/{gateway_id}/start` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-374 | `POST` | `/api/gateways/{gateway_id}/test` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-375 | `POST` | `/api/gateways/{gateway_id}/update` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-376 | `POST` | `/api/gateways/{gateway_id}/update/check` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-377 | `POST` | `/api/gateways/{gateway_id}/update/follow` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-378 | `POST` | `/api/gateways/{gateway_id}/use` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |

## 14.3.health `/api/health` — 1 routes · behaviour owned by §01

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-379 | `GET` | `/api/health/components` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/health/components` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.help `/api/help` — 2 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-380 | `GET` | `/api/help/docs` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/help/docs` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-381 | `GET` | `/api/help/docs/{slug}` | `user` | `GET $B/api/help/docs/{slug}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |

## 14.3.hermes `/api/hermes` — 7 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-382 | `GET` | `/api/hermes/approvals` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/hermes/approvals` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-383 | `POST` | `/api/hermes/approvals/{task_id}/decision` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-384 | `GET` | `/api/hermes/catalog` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/hermes/catalog` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-385 | `POST` | `/api/hermes/rpc` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-386 | `POST` | `/api/hermes/start` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-387 | `GET` | `/api/hermes/status` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/hermes/status` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-388 | `POST` | `/api/hermes/stop` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |

## 14.3.hooks `/api/hooks` — 6 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-389 | `GET` | `/api/hooks` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/hooks` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-390 | `POST` | `/api/hooks` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-391 | `DELETE` | `/api/hooks/{hook_id}` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-392 | `POST` | `/api/hooks/{hook_id}/disable` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-393 | `POST` | `/api/hooks/{hook_id}/enable` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-394 | `POST` | `/api/hooks/{hook_id}/test` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |

## 14.3.host `/api/host` — 1 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-395 | `GET` | `/api/host/probe` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/host/probe` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.ingestion `/api/ingestion` — 1 routes · behaviour owned by §09

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-396 | `GET` | `/api/ingestion/provenance` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/ingestion/provenance` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.integrations `/api/integrations` — 4 routes · behaviour owned by §11

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-397 | `GET` | `/api/integrations/social` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/integrations/social` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-398 | `POST` | `/api/integrations/social` | `user` | mutating — needs a body; exercise it in §11 | **401/403** with no token · state actually changes only on a valid call |
| API-399 | `GET` | `/api/integrations/writeback` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/integrations/writeback` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-400 | `POST` | `/api/integrations/writeback` | `user` | mutating — needs a body; exercise it in §11 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.jobs `/api/jobs` — 29 routes · behaviour owned by §07

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-401 | `GET` | `/api/jobs` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/jobs` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-402 | `POST` | `/api/jobs` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-403 | `GET` | `/api/jobs/blueprints` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/jobs/blueprints` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-404 | `GET` | `/api/jobs/deliveries` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/jobs/deliveries` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-405 | `GET` | `/api/jobs/deliveries/{delivery_id}` | `admin` | `GET $B/api/jobs/deliveries/{delivery_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-406 | `POST` | `/api/jobs/deliveries/{delivery_id}` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-407 | `GET` | `/api/jobs/doctor` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/jobs/doctor` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-408 | `GET` | `/api/jobs/inbox` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/jobs/inbox` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-409 | `POST` | `/api/jobs/inbox/{run_id}/continue` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-410 | `POST` | `/api/jobs/inbox/{run_id}/read` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-411 | `GET` | `/api/jobs/incidents` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/jobs/incidents` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-412 | `POST` | `/api/jobs/incidents/{incident_id}/ack` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-413 | `POST` | `/api/jobs/proposals/{proposal_id}` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-414 | `GET` | `/api/jobs/runs` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/jobs/runs` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-415 | `GET` | `/api/jobs/suggestions` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/jobs/suggestions` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-416 | `POST` | `/api/jobs/suggestions/{key}` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-417 | `POST` | `/api/jobs/tick` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-418 | `DELETE` | `/api/jobs/{job_id}` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-419 | `GET` | `/api/jobs/{job_id}` | `admin` | `GET $B/api/jobs/{job_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-420 | `PATCH` | `/api/jobs/{job_id}` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-421 | `PUT` | `/api/jobs/{job_id}/notepad` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-422 | `DELETE` | `/api/jobs/{job_id}/notepad/keys` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-423 | `GET` | `/api/jobs/{job_id}/notepad/keys` | `admin` | `GET $B/api/jobs/{job_id}/notepad/keys` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-424 | `PUT` | `/api/jobs/{job_id}/notepad/keys` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-425 | `POST` | `/api/jobs/{job_id}/pause` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-426 | `GET` | `/api/jobs/{job_id}/requests/{request_id}` | `admin` | `GET $B/api/jobs/{job_id}/requests/{request_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-427 | `POST` | `/api/jobs/{job_id}/resume` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-428 | `POST` | `/api/jobs/{job_id}/run` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-429 | `GET` | `/api/jobs/{job_id}/runs` | `admin` | `GET $B/api/jobs/{job_id}/runs` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |

## 14.3.kanban `/api/kanban` — 49 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-430 | `GET` | `/api/kanban/assignees` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/kanban/assignees` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-431 | `DELETE` | `/api/kanban/attachments/{attachment_id}` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-432 | `GET` | `/api/kanban/attachments/{attachment_id}` | `admin` | `GET $B/api/kanban/attachments/{attachment_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-433 | `GET` | `/api/kanban/board` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/kanban/board` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-434 | `POST` | `/api/kanban/board-note/preview` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-435 | `GET` | `/api/kanban/boards` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/kanban/boards` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-436 | `POST` | `/api/kanban/boards` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-437 | `POST` | `/api/kanban/boards/import` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-438 | `DELETE` | `/api/kanban/boards/{slug}` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-439 | `PATCH` | `/api/kanban/boards/{slug}` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-440 | `POST` | `/api/kanban/boards/{slug}/export` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-441 | `POST` | `/api/kanban/boards/{slug}/switch` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-442 | `POST` | `/api/kanban/command` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-443 | `GET` | `/api/kanban/config` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/kanban/config` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-444 | `GET` | `/api/kanban/diagnostics` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/kanban/diagnostics` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-445 | `POST` | `/api/kanban/dispatch` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-446 | `POST` | `/api/kanban/estimate` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-447 | `GET` | `/api/kanban/home-channels` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/kanban/home-channels` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-448 | `DELETE` | `/api/kanban/links` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-449 | `POST` | `/api/kanban/links` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-450 | `GET` | `/api/kanban/model-options` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/kanban/model-options` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-451 | `GET` | `/api/kanban/orchestration` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/kanban/orchestration` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-452 | `PUT` | `/api/kanban/orchestration` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-453 | `GET` | `/api/kanban/profiles` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/kanban/profiles` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-454 | `PATCH` | `/api/kanban/profiles/{profile_name}` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-455 | `POST` | `/api/kanban/profiles/{profile_name}/describe-auto` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-456 | `GET` | `/api/kanban/projects` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/kanban/projects` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-457 | `POST` | `/api/kanban/projects/command` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-458 | `GET` | `/api/kanban/runs/{run_id}` | `admin` | `GET $B/api/kanban/runs/{run_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-459 | `GET` | `/api/kanban/runs/{run_id}/inspect` | `admin` | `GET $B/api/kanban/runs/{run_id}/inspect` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-460 | `POST` | `/api/kanban/runs/{run_id}/terminate` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-461 | `GET` | `/api/kanban/stats` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/kanban/stats` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-462 | `POST` | `/api/kanban/tasks` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-463 | `POST` | `/api/kanban/tasks/bulk` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-464 | `DELETE` | `/api/kanban/tasks/{task_id}` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-465 | `GET` | `/api/kanban/tasks/{task_id}` | `admin` | `GET $B/api/kanban/tasks/{task_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-466 | `PATCH` | `/api/kanban/tasks/{task_id}` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-467 | `GET` | `/api/kanban/tasks/{task_id}/attachments` | `admin` | `GET $B/api/kanban/tasks/{task_id}/attachments` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-468 | `POST` | `/api/kanban/tasks/{task_id}/attachments` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-469 | `POST` | `/api/kanban/tasks/{task_id}/comments` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-470 | `POST` | `/api/kanban/tasks/{task_id}/decompose` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-471 | `POST` | `/api/kanban/tasks/{task_id}/estimate` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-472 | `DELETE` | `/api/kanban/tasks/{task_id}/home-subscribe/{platform}` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-473 | `POST` | `/api/kanban/tasks/{task_id}/home-subscribe/{platform}` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-474 | `GET` | `/api/kanban/tasks/{task_id}/log` | `admin` | `GET $B/api/kanban/tasks/{task_id}/log` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-475 | `POST` | `/api/kanban/tasks/{task_id}/reassign` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-476 | `POST` | `/api/kanban/tasks/{task_id}/reclaim` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-477 | `POST` | `/api/kanban/tasks/{task_id}/specify` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-478 | `GET` | `/api/kanban/workers/active` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/kanban/workers/active` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.kg `/api/kg` — 17 routes · behaviour owned by §09

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-479 | `GET` | `/api/kg/entities` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/kg/entities` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-480 | `POST` | `/api/kg/entities` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-481 | `POST` | `/api/kg/entities/merge` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-482 | `DELETE` | `/api/kg/entities/{name:path}` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-483 | `GET` | `/api/kg/entities/{name:path}` | `user` | `GET $B/api/kg/entities/{name:path}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-484 | `POST` | `/api/kg/facts` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-485 | `GET` | `/api/kg/facts/as-of` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/kg/facts/as-of` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-486 | `GET` | `/api/kg/facts/history` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/kg/facts/history` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-487 | `GET` | `/api/kg/facts/proposals` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/kg/facts/proposals` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-488 | `POST` | `/api/kg/facts/proposals/{proposal_id}/decide` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-489 | `GET` | `/api/kg/facts/{fact_id}/affected` | `admin` | `GET $B/api/kg/facts/{fact_id}/affected` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-490 | `POST` | `/api/kg/facts/{fact_id}/feedback` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-491 | `POST` | `/api/kg/facts/{fact_id}/retract` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-492 | `POST` | `/api/kg/ingest` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-493 | `GET` | `/api/kg/map` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/kg/map` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-494 | `DELETE` | `/api/kg/relations` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-495 | `POST` | `/api/kg/relations` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.learning `/api/learning` — 5 routes · behaviour owned by §07

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-496 | `POST` | `/api/learning/evolve` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-497 | `GET` | `/api/learning/graph` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/learning/graph` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-498 | `POST` | `/api/learning/propose` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-499 | `GET` | `/api/learning/review-notices` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/learning/review-notices` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-500 | `POST` | `/api/learning/review-notices/{notice_id}/read` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.llm `/api/llm` — 28 routes · behaviour owned by §02

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-501 | `GET` | `/api/llm/auth-profiles` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/llm/auth-profiles` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-502 | `DELETE` | `/api/llm/auth-profiles/{provider}` | `admin` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-503 | `POST` | `/api/llm/auth-profiles/{provider}/keys` | `admin` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-504 | `DELETE` | `/api/llm/auth-profiles/{provider}/keys/{key_id}` | `admin` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-505 | `POST` | `/api/llm/auth-profiles/{provider}/reset` | `admin` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-506 | `PUT` | `/api/llm/auth-profiles/{provider}/strategy` | `admin` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-507 | `GET` | `/api/llm/daily-spend` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/llm/daily-spend` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-508 | `POST` | `/api/llm/grammar` | `user` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-509 | `POST` | `/api/llm/load` | `admin` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-510 | `POST` | `/api/llm/moa/active` | `admin` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-511 | `GET` | `/api/llm/moa/presets` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/llm/moa/presets` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-512 | `DELETE` | `/api/llm/moa/presets/{name}` | `admin` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-513 | `PUT` | `/api/llm/moa/presets/{name}` | `admin` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-514 | `POST` | `/api/llm/moa/run` | `admin` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-515 | `POST` | `/api/llm/moe/route` | `admin` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-516 | `POST` | `/api/llm/openrouter` | `admin` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-517 | `POST` | `/api/llm/provider-packages/proposals/{proposal_id}/decision` | `admin` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-518 | `POST` | `/api/llm/provider-packages/proposals/{proposal_id}/promote` | `admin` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-519 | `POST` | `/api/llm/provider-packages/stage` | `admin` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-520 | `GET` | `/api/llm/provider-packages/status` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/llm/provider-packages/status` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-521 | `GET` | `/api/llm/provider-packages/{artifact_id}` | `admin` | `GET $B/api/llm/provider-packages/{artifact_id}` with the artifact_id from a successful owner stage receipt | **200** for that signed staged artifact · **409** `provider_install_refused` for an unknown id — no package list route exists |
| API-522 | `POST` | `/api/llm/provider-packages/{artifact_id}/propose` | `admin` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-523 | `POST` | `/api/llm/provider-packages/{provider_id}/revoke` | `admin` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-524 | `GET` | `/api/llm/quota` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/llm/quota` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-525 | `GET` | `/api/llm/roles` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/llm/roles` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-526 | `POST` | `/api/llm/server/start` | `admin` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-527 | `GET` | `/api/llm/status` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/llm/status` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-528 | `POST` | `/api/llm/unload` | `admin` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.local-docs `/api/local-docs` — 2 routes · behaviour owned by §09

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-529 | `GET` | `/api/local-docs` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/local-docs` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-530 | `POST` | `/api/local-docs/index` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.market `/api/market` — 5 routes · behaviour owned by §05

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-531 | `POST` | `/api/market/brief` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-532 | `POST` | `/api/market/watchlist` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-533 | `GET` | `/api/market/watchlist/saved` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/market/watchlist/saved` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-534 | `POST` | `/api/market/watchlist/saved` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-535 | `DELETE` | `/api/market/watchlist/saved/{symbol}` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.mcp `/api/mcp` — 6 routes · behaviour owned by §08

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-536 | `GET` | `/api/mcp/server` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/mcp/server` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-537 | `POST` | `/api/mcp/server/rpc` | `open` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-538 | `POST` | `/api/mcp/token` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-539 | `DELETE` | `/api/mcp/tokens` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-540 | `GET` | `/api/mcp/tokens` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/mcp/tokens` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-541 | `DELETE` | `/api/mcp/tokens/{token_id}` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.media `/api/media` — 12 routes · behaviour owned by §12

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-542 | `GET` | `/api/media` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/media` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-543 | `GET` | `/api/media/catalog` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/media/catalog` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-544 | `GET` | `/api/media/devices` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/media/devices` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-545 | `POST` | `/api/media/devices` | `admin` | mutating — needs a body; exercise it in §12 | **401/403** with no token · state actually changes only on a valid call |
| API-546 | `DELETE` | `/api/media/devices/{device_id}` | `admin` | mutating — needs a body; exercise it in §12 | **401/403** with no token · state actually changes only on a valid call |
| API-547 | `POST` | `/api/media/export` | `user` | mutating — needs a body; exercise it in §12 | **401/403** with no token · state actually changes only on a valid call |
| API-548 | `POST` | `/api/media/generate` | `user` | mutating — needs a body; exercise it in §12 | **401/403** with no token · state actually changes only on a valid call |
| API-549 | `GET` | `/api/media/generated/{artifact_id}` | `user` | `GET $B/api/media/generated/{artifact_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-550 | `GET` | `/api/media/generation-tasks/{task_id}` | `admin` | `GET $B/api/media/generation-tasks/{task_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-551 | `POST` | `/api/media/present` | `user` | mutating — needs a body; exercise it in §12 | **401/403** with no token · state actually changes only on a valid call |
| API-552 | `POST` | `/api/media/restore/{device_id}` | `user` | mutating — needs a body; exercise it in §12 | **401/403** with no token · state actually changes only on a valid call |
| API-553 | `GET` | `/api/media/session` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/media/session` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.memory `/api/memory` — 31 routes · behaviour owned by §09

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-554 | `GET` | `/api/memory` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/memory` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-555 | `POST` | `/api/memory/approval` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-556 | `POST` | `/api/memory/consolidate` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-557 | `POST` | `/api/memory/consolidate/apply` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-558 | `GET` | `/api/memory/consolidate/preview` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/memory/consolidate/preview` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-559 | `GET` | `/api/memory/core` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/memory/core` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-560 | `GET` | `/api/memory/core/facts` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/memory/core/facts` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-561 | `POST` | `/api/memory/core/undo` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-562 | `GET` | `/api/memory/decay/candidates` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/memory/decay/candidates` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-563 | `POST` | `/api/memory/decay/forget` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-564 | `GET` | `/api/memory/decay/ranking` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/memory/decay/ranking` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-565 | `GET` | `/api/memory/entities` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/memory/entities` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-566 | `GET` | `/api/memory/eval/corpus` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/memory/eval/corpus` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-567 | `POST` | `/api/memory/eval/run` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-568 | `GET` | `/api/memory/profile` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/memory/profile` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-569 | `GET` | `/api/memory/proposals` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/memory/proposals` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-570 | `POST` | `/api/memory/proposals/{proposal_id}/decide` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-571 | `POST` | `/api/memory/provider/move` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-572 | `GET` | `/api/memory/providers` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/memory/providers` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-573 | `GET` | `/api/memory/recall` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/memory/recall` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-574 | `POST` | `/api/memory/remember` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-575 | `POST` | `/api/memory/reset` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-576 | `GET` | `/api/memory/search` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/memory/search` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-577 | `POST` | `/api/memory/search-tool` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-578 | `GET` | `/api/memory/spaces` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/memory/spaces` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-579 | `POST` | `/api/memory/spaces` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-580 | `POST` | `/api/memory/spaces/assign` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-581 | `POST` | `/api/memory/spaces/unassign` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-582 | `DELETE` | `/api/memory/spaces/{name}` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-583 | `POST` | `/api/memory/switch` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-584 | `GET` | `/api/memory/tool-spec` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/memory/tool-spec` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.metrics `/api/metrics` — 3 routes · behaviour owned by §07

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-585 | `GET` | `/api/metrics/capabilities` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/metrics/capabilities` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-586 | `GET` | `/api/metrics/kernel` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/metrics/kernel` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-587 | `GET` | `/api/metrics/north-star` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/metrics/north-star` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.missions `/api/missions` — 9 routes · behaviour owned by §07

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-588 | `GET` | `/api/missions` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/missions` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-589 | `POST` | `/api/missions` | `user` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-590 | `GET` | `/api/missions/{mission_id}` | `user` | `GET $B/api/missions/{mission_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-591 | `POST` | `/api/missions/{mission_id}/cancel` | `user` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-592 | `POST` | `/api/missions/{mission_id}/complete` | `user` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-593 | `POST` | `/api/missions/{mission_id}/pause` | `user` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-594 | `POST` | `/api/missions/{mission_id}/resume` | `user` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-595 | `POST` | `/api/missions/{mission_id}/start` | `user` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-596 | `POST` | `/api/missions/{mission_id}/steps/{idx}/finish` | `user` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.model `/api/model` — 2 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-597 | `GET` | `/api/model/auxiliary` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/model/auxiliary` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-598 | `PUT` | `/api/model/auxiliary` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |

## 14.3.models `/api/models` — 3 routes · behaviour owned by §02

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-599 | `GET` | `/api/models/info` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/models/info` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-600 | `GET` | `/api/models/local` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/models/local` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-601 | `POST` | `/api/models/local/switch` | `admin` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.nodes `/api/nodes` — 4 routes · behaviour owned by §04

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-602 | `GET` | `/api/nodes` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/nodes` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-603 | `POST` | `/api/nodes/register` | `admin` | mutating — needs a body; exercise it in §04 | **401/403** with no token · state actually changes only on a valid call |
| API-604 | `DELETE` | `/api/nodes/{node_id}` | `admin` | mutating — needs a body; exercise it in §04 | **401/403** with no token · state actually changes only on a valid call |
| API-605 | `POST` | `/api/nodes/{node_id}/dispatch` | `user` | mutating — needs a body; exercise it in §04 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.notes `/api/notes` — 11 routes · behaviour owned by §09

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-606 | `DELETE` | `/api/notes` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-607 | `GET` | `/api/notes` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/notes` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-608 | `PUT` | `/api/notes` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-609 | `DELETE` | `/api/notes/blocks/{block_id}` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-610 | `PATCH` | `/api/notes/blocks/{block_id}` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-611 | `GET` | `/api/notes/docs` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/notes/docs` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-612 | `POST` | `/api/notes/docs` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-613 | `DELETE` | `/api/notes/docs/{doc_id}` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-614 | `GET` | `/api/notes/docs/{doc_id}` | `user` | `GET $B/api/notes/docs/{doc_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-615 | `POST` | `/api/notes/docs/{doc_id}/blocks` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-616 | `POST` | `/api/notes/rewrite` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.oauth `/api/oauth` — 12 routes · behaviour owned by §05

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-617 | `GET` | `/api/oauth/auth-url` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/oauth/auth-url` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-618 | `GET` | `/api/oauth/callback` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/oauth/callback` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-619 | `POST` | `/api/oauth/callback` | `open` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-620 | `GET` | `/api/oauth/chatgpt/callback` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/oauth/chatgpt/callback` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-621 | `GET` | `/api/oauth/mcp/callback` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/oauth/mcp/callback` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-622 | `POST` | `/api/oauth/nous/login` | `admin` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-623 | `POST` | `/api/oauth/nous/logout` | `admin` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-624 | `POST` | `/api/oauth/nous/poll` | `admin` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-625 | `GET` | `/api/oauth/nous/status` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/oauth/nous/status` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-626 | `POST` | `/api/oauth/refresh` | `admin` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-627 | `GET` | `/api/oauth/status` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/oauth/status` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-628 | `POST` | `/api/oauth/{service}/disconnect` | `admin` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.onboarding `/api/onboarding` — 5 routes · behaviour owned by §05

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-629 | `GET` | `/api/onboarding/command-center` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/onboarding/command-center` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-630 | `POST` | `/api/onboarding/funnel` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-631 | `GET` | `/api/onboarding/model-plan` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/onboarding/model-plan` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-632 | `POST` | `/api/onboarding/model-pull` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-633 | `GET` | `/api/onboarding/wizard` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/onboarding/wizard` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.operator `/api/operator` — 3 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-634 | `GET` | `/api/operator/benchmark` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/operator/benchmark` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-635 | `GET` | `/api/operator/benchmark/pack` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/operator/benchmark/pack` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-636 | `POST` | `/api/operator/plan` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |

## 14.3.ops `/api/ops` — 3 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-637 | `GET` | `/api/ops/estop` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/ops/estop` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-638 | `POST` | `/api/ops/estop/engage` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-639 | `POST` | `/api/ops/estop/resume` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |

## 14.3.oracle `/api/oracle` — 4 routes · behaviour owned by §04

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-640 | `GET` | `/api/oracle/conflicts` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/oracle/conflicts` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-641 | `POST` | `/api/oracle/conflicts/resolve` | `admin` | mutating — needs a body; exercise it in §04 | **401/403** with no token · state actually changes only on a valid call |
| API-642 | `GET` | `/api/oracle/status` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/oracle/status` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-643 | `POST` | `/api/oracle/sync` | `admin` | mutating — needs a body; exercise it in §04 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.os `/api/os` — 13 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-644 | `GET` | `/api/os/brain` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/os/brain` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-645 | `POST` | `/api/os/brain/capture` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-646 | `POST` | `/api/os/brain/chat-note` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-647 | `GET` | `/api/os/brain/note` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/os/brain/note` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-648 | `POST` | `/api/os/brain/reindex` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-649 | `GET` | `/api/os/brain/retrieve` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/os/brain/retrieve` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-650 | `GET` | `/api/os/local-map` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/os/local-map` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-651 | `POST` | `/api/os/local-map` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-652 | `GET` | `/api/os/status` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/os/status` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-653 | `POST` | `/api/os/workshop/edit` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-654 | `GET` | `/api/os/workshop/project` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/os/workshop/project` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-655 | `GET` | `/api/os/workshop/projects` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/os/workshop/projects` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-656 | `POST` | `/api/os/workshop/projects` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |

## 14.3.packs `/api/packs` — 2 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-657 | `GET` | `/api/packs` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/packs` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-658 | `GET` | `/api/packs/{key}/verify` | `user` | `GET $B/api/packs/{key}/verify` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |

## 14.3.payments `/api/payments` — 7 routes · behaviour owned by §07

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-659 | `GET` | `/api/payments` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/payments` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-660 | `GET` | `/api/payments/mandates` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/payments/mandates` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-661 | `POST` | `/api/payments/mandates` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-662 | `POST` | `/api/payments/request` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-663 | `POST` | `/api/payments/{payment_id}/approve` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-664 | `POST` | `/api/payments/{payment_id}/reject` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-665 | `POST` | `/api/payments/{payment_id}/settle` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.permissions `/api/permissions` — 5 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-666 | `GET` | `/api/permissions` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/permissions` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-667 | `GET` | `/api/permissions/chat-edits` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/permissions/chat-edits` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-668 | `POST` | `/api/permissions/chat-edits` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-669 | `POST` | `/api/permissions/chat-edits/{task_id}/decision` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-670 | `POST` | `/api/permissions/{grant_id}/revoke` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |

## 14.3.pets `/api/pets` — 17 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-671 | `GET` | `/api/pets` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/pets` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-672 | `GET` | `/api/pets/doctor` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/pets/doctor` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-673 | `GET` | `/api/pets/gallery` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/pets/gallery` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-674 | `POST` | `/api/pets/hatch/generate` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-675 | `GET` | `/api/pets/hatch/jobs/{job_id}` | `user` | `GET $B/api/pets/hatch/jobs/{job_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-676 | `POST` | `/api/pets/hatch/jobs/{job_id}/adopt` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-677 | `POST` | `/api/pets/hatch/jobs/{job_id}/cancel` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-678 | `POST` | `/api/pets/hatch/jobs/{job_id}/remix` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-679 | `POST` | `/api/pets/import` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-680 | `PUT` | `/api/pets/preferences` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-681 | `POST` | `/api/pets/select` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-682 | `DELETE` | `/api/pets/{pet_id}` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-683 | `GET` | `/api/pets/{pet_id}/cells` | `user` | `GET $B/api/pets/{pet_id}/cells` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-684 | `GET` | `/api/pets/{pet_id}/export` | `user` | `GET $B/api/pets/{pet_id}/export` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-685 | `GET` | `/api/pets/{pet_id}/meta` | `user` | `GET $B/api/pets/{pet_id}/meta` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-686 | `POST` | `/api/pets/{pet_id}/rename` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-687 | `GET` | `/api/pets/{pet_id}/thumb` | `user` | `GET $B/api/pets/{pet_id}/thumb` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |

## 14.3.plugins `/api/plugins` — 4 routes · behaviour owned by §02

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-688 | `GET` | `/api/plugins/extensions` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/plugins/extensions` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-689 | `POST` | `/api/plugins/extensions/activate` | `admin` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-690 | `POST` | `/api/plugins/extensions/consent` | `admin` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-691 | `POST` | `/api/plugins/extensions/install` | `admin` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.power `/api/power` — 2 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-692 | `GET` | `/api/power` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/power` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-693 | `GET` | `/api/power/stream` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/power/stream` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.preferences `/api/preferences` — 2 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-694 | `GET` | `/api/preferences/appearance` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/preferences/appearance` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-695 | `PUT` | `/api/preferences/appearance` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |

## 14.3.presence `/api/presence` — 2 routes · behaviour owned by §07

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-696 | `GET` | `/api/presence/owner` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/presence/owner` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-697 | `POST` | `/api/presence/owner` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.profile-scope `/api/profile-scope` — 1 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-698 | `GET` | `/api/profile-scope` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/profile-scope` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.quality `/api/quality` — 3 routes · behaviour owned by §10

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-699 | `GET` | `/api/quality` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/quality` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-700 | `GET` | `/api/quality/scores` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/quality/scores` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-701 | `POST` | `/api/quality/threshold` | `admin` | mutating — needs a body; exercise it in §10 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.quickbar `/api/quickbar` — 2 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-702 | `GET` | `/api/quickbar/help` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/quickbar/help` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-703 | `POST` | `/api/quickbar/resolve` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |

## 14.3.reflection `/api/reflection` — 2 routes · behaviour owned by §09

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-704 | `POST` | `/api/reflection/run` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-705 | `GET` | `/api/reflection/status` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/reflection/status` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.report `/api/report` — 3 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-706 | `GET` | `/api/report/receipt/{audit_id}` | `user` | `GET $B/api/report/receipt/{audit_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-707 | `GET` | `/api/report/today` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/report/today` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-708 | `POST` | `/api/report/today/export` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |

## 14.3.research `/api/research` — 4 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-709 | `GET` | `/api/research/reports` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/research/reports` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-710 | `POST` | `/api/research/reports` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-711 | `GET` | `/api/research/reports/{report_id}` | `user` | `GET $B/api/research/reports/{report_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-712 | `POST` | `/api/research/reports/{report_id}/to-workshop` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |

## 14.3.resilience `/api/resilience` — 1 routes · behaviour owned by §01

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-713 | `GET` | `/api/resilience` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/resilience` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.review `/api/review` — 5 routes · behaviour owned by §10

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-714 | `POST` | `/api/review/flag` | `user` | mutating — needs a body; exercise it in §10 | **401/403** with no token · state actually changes only on a valid call |
| API-715 | `GET` | `/api/review/queue` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/review/queue` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-716 | `GET` | `/api/review/stats` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/review/stats` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-717 | `POST` | `/api/review/{item_id}/dataset` | `user` | mutating — needs a body; exercise it in §10 | **401/403** with no token · state actually changes only on a valid call |
| API-718 | `POST` | `/api/review/{item_id}/vote` | `user` | mutating — needs a body; exercise it in §10 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.room-peers `/api/room-peers` — 12 routes · behaviour owned by §08

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-719 | `GET` | `/api/room-peers` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/room-peers` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-720 | `POST` | `/api/room-peers/invitations` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-721 | `POST` | `/api/room-peers/invitations/{invite_id}/bundle` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-722 | `POST` | `/api/room-peers/links` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-723 | `DELETE` | `/api/room-peers/links/{link_id}` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-724 | `POST` | `/api/room-peers/links/{link_id}/call` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-725 | `POST` | `/api/room-peers/links/{link_id}/renew` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-726 | `DELETE` | `/api/room-peers/members/{membership_id}` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-727 | `POST` | `/api/room-peers/members/{membership_id}/policy` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-728 | `POST` | `/api/room-peers/peer/accept` | `open` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-729 | `POST` | `/api/room-peers/peer/call` | `open` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-730 | `POST` | `/api/room-peers/peer/renew` | `open` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.rooms `/api/rooms` — 12 routes · behaviour owned by §09

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-731 | `GET` | `/api/rooms` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/rooms` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-732 | `POST` | `/api/rooms` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-733 | `DELETE` | `/api/rooms/{room_id}` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-734 | `GET` | `/api/rooms/{room_id}` | `user` | `GET $B/api/rooms/{room_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-735 | `POST` | `/api/rooms/{room_id}/approval-mode` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-736 | `POST` | `/api/rooms/{room_id}/demote` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-737 | `GET` | `/api/rooms/{room_id}/history` | `user` | `GET $B/api/rooms/{room_id}/history` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-738 | `GET` | `/api/rooms/{room_id}/log-page` | `user` | `GET $B/api/rooms/{room_id}/log-page` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-739 | `POST` | `/api/rooms/{room_id}/message` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-740 | `POST` | `/api/rooms/{room_id}/promote` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-741 | `GET` | `/api/rooms/{room_id}/replica-state` | `user` | `GET $B/api/rooms/{room_id}/replica-state` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-742 | `POST` | `/api/rooms/{room_id}/replicate` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.satellites `/api/satellites` — 4 routes · behaviour owned by §04

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-743 | `GET` | `/api/satellites` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/satellites` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-744 | `POST` | `/api/satellites/register` | `user` | mutating — needs a body; exercise it in §04 | **401/403** with no token · state actually changes only on a valid call |
| API-745 | `DELETE` | `/api/satellites/{satellite_id}` | `user` | mutating — needs a body; exercise it in §04 | **401/403** with no token · state actually changes only on a valid call |
| API-746 | `POST` | `/api/satellites/{satellite_id}/dispatch` | `user` | mutating — needs a body; exercise it in §04 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.schedule `/api/schedule` — 1 routes · behaviour owned by §07

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-747 | `POST` | `/api/schedule/parse` | `user` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.screen `/api/screen` — 1 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-748 | `POST` | `/api/screen/reflex` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |

## 14.3.secrets `/api/secrets` — 4 routes · behaviour owned by §08

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-749 | `GET` | `/api/secrets/broker` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/secrets/broker` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-750 | `POST` | `/api/secrets/broker` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-751 | `POST` | `/api/secrets/broker/redact` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-752 | `DELETE` | `/api/secrets/broker/{name}` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.security `/api/security` — 20 routes · behaviour owned by §08

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-753 | `POST` | `/api/security/advisories/ack` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-754 | `POST` | `/api/security/audit/action` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-755 | `POST` | `/api/security/audit/anchor` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-756 | `GET` | `/api/security/audit/anchors` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/security/audit/anchors` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-757 | `GET` | `/api/security/audit/intent` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/security/audit/intent` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-758 | `GET` | `/api/security/audit/verify` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/security/audit/verify` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-759 | `GET` | `/api/security/capabilities/check` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/security/capabilities/check` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-760 | `POST` | `/api/security/capabilities/issue` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-761 | `POST` | `/api/security/credential-shares` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-762 | `POST` | `/api/security/data-handling/ack` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-763 | `POST` | `/api/security/dependencies/audit` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-764 | `GET` | `/api/security/governance` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/security/governance` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-765 | `GET` | `/api/security/kill-switch` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/security/kill-switch` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-766 | `POST` | `/api/security/kill-switch` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-767 | `GET` | `/api/security/kill-switch/details` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/security/kill-switch/details` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-768 | `GET` | `/api/security/loop-breaker` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/security/loop-breaker` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-769 | `POST` | `/api/security/loop-breaker/reset` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-770 | `GET` | `/api/security/posture` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/security/posture` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-771 | `POST` | `/api/security/scan-injection` | `user` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-772 | `POST` | `/api/security/spotlight` | `user` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.security-skills `/api/security-skills` — 6 routes · behaviour owned by §08

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-773 | `GET` | `/api/security-skills/frameworks` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/security-skills/frameworks` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-774 | `POST` | `/api/security-skills/map` | `user` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-775 | `POST` | `/api/security-skills/playbook` | `user` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-776 | `GET` | `/api/security-skills/tactics` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/security-skills/tactics` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-777 | `GET` | `/api/security-skills/technique/{tid}` | `user` | `GET $B/api/security-skills/technique/{tid}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-778 | `GET` | `/api/security-skills/techniques` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/security-skills/techniques` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.self-improvement `/api/self-improvement` — 2 routes · behaviour owned by §10

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-779 | `POST` | `/api/self-improvement/enable` | `admin` | mutating — needs a body; exercise it in §10 | **401/403** with no token · state actually changes only on a valid call |
| API-780 | `GET` | `/api/self-improvement/status` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/self-improvement/status` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.skill-projects `/api/skill-projects` — 6 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-781 | `GET` | `/api/skill-projects` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/skill-projects` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-782 | `POST` | `/api/skill-projects/approve` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-783 | `GET` | `/api/skill-projects/project` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/skill-projects/project` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-784 | `GET` | `/api/skill-projects/skill` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/skill-projects/skill` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-785 | `POST` | `/api/skill-projects/trust` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-786 | `POST` | `/api/skill-projects/untrust` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |

## 14.3.skills `/api/skills` — 53 routes · behaviour owned by §08

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-787 | `POST` | `/api/skills/batch` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-788 | `GET` | `/api/skills/batches` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/skills/batches` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-789 | `GET` | `/api/skills/bundles` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/skills/bundles` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-790 | `POST` | `/api/skills/bundles` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-791 | `POST` | `/api/skills/bundles/reload` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-792 | `DELETE` | `/api/skills/bundles/{name}` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-793 | `GET` | `/api/skills/bundles/{name}` | `user` | `GET $B/api/skills/bundles/{name}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-794 | `POST` | `/api/skills/catalog/install` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-795 | `GET` | `/api/skills/consolidation` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/skills/consolidation` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-796 | `POST` | `/api/skills/consolidation/analyze` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-797 | `POST` | `/api/skills/consolidation/{batch_id}/retire` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-798 | `POST` | `/api/skills/consolidation/{batch_id}/undo` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-799 | `POST` | `/api/skills/imported/update` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-800 | `GET` | `/api/skills/install-scans` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/skills/install-scans` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-801 | `GET` | `/api/skills/installed` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/skills/installed` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-802 | `GET` | `/api/skills/ledger` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/skills/ledger` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-803 | `GET` | `/api/skills/ledger/{entry_id}` | `admin` | `GET $B/api/skills/ledger/{entry_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-804 | `POST` | `/api/skills/ledger/{entry_id}/restore` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-805 | `GET` | `/api/skills/marketplace` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/skills/marketplace` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-806 | `GET` | `/api/skills/marketplace/history` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/skills/marketplace/history` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-807 | `POST` | `/api/skills/marketplace/install` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-808 | `POST` | `/api/skills/marketplace/install-zip` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-809 | `POST` | `/api/skills/marketplace/publish` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-810 | `POST` | `/api/skills/marketplace/review` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-811 | `POST` | `/api/skills/marketplace/uninstall` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-812 | `GET` | `/api/skills/marketplace/{name}/install-preview` | `admin` | `GET $B/api/skills/marketplace/{name}/install-preview` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-813 | `POST` | `/api/skills/marketplace/{name}/rollback` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-814 | `GET` | `/api/skills/marketplace/{name}/versions` | `admin` | `GET $B/api/skills/marketplace/{name}/versions` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-815 | `GET` | `/api/skills/optional/catalog` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/skills/optional/catalog` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-816 | `POST` | `/api/skills/optional/install` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-817 | `GET` | `/api/skills/pending` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/skills/pending` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-818 | `GET` | `/api/skills/pending/{name}` | `admin` | `GET $B/api/skills/pending/{name}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-819 | `POST` | `/api/skills/pin` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-820 | `POST` | `/api/skills/procedures` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-821 | `GET` | `/api/skills/procedures/revision` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/skills/procedures/revision` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-822 | `POST` | `/api/skills/procedures/revision` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-823 | `GET` | `/api/skills/proposals` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/skills/proposals` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-824 | `POST` | `/api/skills/review/bulk` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-825 | `GET` | `/api/skills/setup/{name:path}` | `admin` | `GET $B/api/skills/setup/{name:path}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-826 | `DELETE` | `/api/skills/setup/{name:path}/{var}` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-827 | `PUT` | `/api/skills/setup/{name:path}/{var}` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-828 | `POST` | `/api/skills/switch` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-829 | `GET` | `/api/skills/taps` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/skills/taps` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-830 | `POST` | `/api/skills/taps` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-831 | `POST` | `/api/skills/taps/install` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-832 | `POST` | `/api/skills/taps/preview` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-833 | `GET` | `/api/skills/taps/search` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/skills/taps/search` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-834 | `DELETE` | `/api/skills/taps/{tap_id}` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-835 | `POST` | `/api/skills/taps/{tap_id}/refresh` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-836 | `GET` | `/api/skills/updates` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/skills/updates` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-837 | `POST` | `/api/skills/updates` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-838 | `POST` | `/api/skills/{name}/approve` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-839 | `POST` | `/api/skills/{name}/discard` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.status `/api/status` — 3 routes · behaviour owned by §01

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-840 | `GET` | `/api/status` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/status` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-841 | `GET` | `/api/status/runtime` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/status/runtime` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-842 | `GET` | `/api/status/slots` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/status/slots` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.subagents `/api/subagents` — 11 routes · behaviour owned by §06

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-843 | `GET` | `/api/subagents` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/subagents` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-844 | `POST` | `/api/subagents/batch` | `user` | mutating — needs a body; exercise it in §06 | **401/403** with no token · state actually changes only on a valid call |
| API-845 | `POST` | `/api/subagents/completions/claim` | `admin` | mutating — needs a body; exercise it in §06 | **401/403** with no token · state actually changes only on a valid call |
| API-846 | `GET` | `/api/subagents/history` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/subagents/history` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-847 | `POST` | `/api/subagents/pause` | `admin` | mutating — needs a body; exercise it in §06 | **401/403** with no token · state actually changes only on a valid call |
| API-848 | `POST` | `/api/subagents/resume` | `admin` | mutating — needs a body; exercise it in §06 | **401/403** with no token · state actually changes only on a valid call |
| API-849 | `POST` | `/api/subagents/spawn` | `user` | mutating — needs a body; exercise it in §06 | **401/403** with no token · state actually changes only on a valid call |
| API-850 | `GET` | `/api/subagents/{spawn_id}/result` | `admin` | `GET $B/api/subagents/{spawn_id}/result` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-851 | `POST` | `/api/subagents/{spawn_id}/steer` | `user` | mutating — needs a body; exercise it in §06 | **401/403** with no token · state actually changes only on a valid call |
| API-852 | `POST` | `/api/subagents/{spawn_id}/stop` | `user` | mutating — needs a body; exercise it in §06 | **401/403** with no token · state actually changes only on a valid call |
| API-853 | `GET` | `/api/subagents/{spawn_id}/transcript` | `admin` | `GET $B/api/subagents/{spawn_id}/transcript` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |

## 14.3.support `/api/support` — 1 routes · behaviour owned by §11

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-854 | `GET` | `/api/support/bundle` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/support/bundle` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.swarm `/api/swarm` — 1 routes · behaviour owned by §06

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-855 | `GET` | `/api/swarm/summary` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/swarm/summary` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.sync `/api/sync` — 16 routes · behaviour owned by §04

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-856 | `GET` | `/api/sync` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/sync` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-857 | `PUT` | `/api/sync/device` | `admin` | mutating — needs a body; exercise it in §04 | **401/403** with no token · state actually changes only on a valid call |
| API-858 | `POST` | `/api/sync/now` | `admin` | mutating — needs a body; exercise it in §04 | **401/403** with no token · state actually changes only on a valid call |
| API-859 | `GET` | `/api/sync/offers` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/sync/offers` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-860 | `GET` | `/api/sync/offers/{offer_id}` | `admin` | `GET $B/api/sync/offers/{offer_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-861 | `POST` | `/api/sync/offers/{offer_id}` | `admin` | mutating — needs a body; exercise it in §04 | **401/403** with no token · state actually changes only on a valid call |
| API-862 | `DELETE` | `/api/sync/org` | `admin` | mutating — needs a body; exercise it in §04 | **401/403** with no token · state actually changes only on a valid call |
| API-863 | `PUT` | `/api/sync/org` | `admin` | mutating — needs a body; exercise it in §04 | **401/403** with no token · state actually changes only on a valid call |
| API-864 | `PUT` | `/api/sync/org/skills/{skill_name}` | `admin` | mutating — needs a body; exercise it in §04 | **401/403** with no token · state actually changes only on a valid call |
| API-865 | `GET` | `/api/sync/peer/mailbox` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/sync/peer/mailbox` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-866 | `POST` | `/api/sync/peer/mailbox` | `user` | mutating — needs a body; exercise it in §04 | **401/403** with no token · state actually changes only on a valid call |
| API-867 | `POST` | `/api/sync/peers` | `admin` | mutating — needs a body; exercise it in §04 | **401/403** with no token · state actually changes only on a valid call |
| API-868 | `DELETE` | `/api/sync/peers/{peer_id}` | `admin` | mutating — needs a body; exercise it in §04 | **401/403** with no token · state actually changes only on a valid call |
| API-869 | `POST` | `/api/sync/pull` | `user` | mutating — needs a body; exercise it in §04 | **401/403** with no token · state actually changes only on a valid call |
| API-870 | `POST` | `/api/sync/push` | `user` | mutating — needs a body; exercise it in §04 | **401/403** with no token · state actually changes only on a valid call |
| API-871 | `PUT` | `/api/sync/skills/{skill_name}` | `admin` | mutating — needs a body; exercise it in §04 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.system `/api/system` — 4 routes · behaviour owned by §01

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-872 | `GET` | `/api/system/hardware` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/system/hardware` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-873 | `GET` | `/api/system/pressure` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/system/pressure` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-874 | `POST` | `/api/system/pressure/dismiss` | `user` | mutating — needs a body; exercise it in §01 | **401/403** with no token · state actually changes only on a valid call |
| API-875 | `GET` | `/api/system/profiles` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/system/profiles` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.system-map `/api/system-map` — 1 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-876 | `GET` | `/api/system-map` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/system-map` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.toolrpc `/api/toolrpc` — 2 routes · behaviour owned by §05

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-877 | `POST` | `/api/toolrpc/call` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-878 | `GET` | `/api/toolrpc/tools` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/toolrpc/tools` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.tools `/api/tools` — 1 routes · behaviour owned by §05

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-879 | `GET` | `/api/tools/toolsets` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/tools/toolsets` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.traces `/api/traces` — 3 routes · behaviour owned by §09

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-880 | `GET` | `/api/traces` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/traces` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-881 | `POST` | `/api/traces/clear` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-882 | `GET` | `/api/traces/{trace_id}` | `user` | `GET $B/api/traces/{trace_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |

## 14.3.transcripts `/api/transcripts` — 1 routes · behaviour owned by §05

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-883 | `POST` | `/api/transcripts/ingest` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.trust `/api/trust` — 1 routes · behaviour owned by §04

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-884 | `GET` | `/api/trust/status` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/trust/status` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.vault `/api/vault` — 4 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-885 | `GET` | `/api/vault` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/vault` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-886 | `POST` | `/api/vault` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-887 | `DELETE` | `/api/vault/{vault_id}` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-888 | `GET` | `/api/vault/{vault_id}` | `user` | `GET $B/api/vault/{vault_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |

## 14.3.vlm `/api/vlm` — 12 routes · behaviour owned by §05

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-889 | `DELETE` | `/api/vlm/composer/active-images` | `admin` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-890 | `GET` | `/api/vlm/composer/active-images` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/vlm/composer/active-images` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-891 | `DELETE` | `/api/vlm/composer/active-images/{handle}` | `admin` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-892 | `POST` | `/api/vlm/composer/chat-prepared` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-893 | `POST` | `/api/vlm/composer/describe` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-894 | `POST` | `/api/vlm/composer/describe-prepared` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-895 | `POST` | `/api/vlm/composer/prepare` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-896 | `POST` | `/api/vlm/composer/selected-chat` | `admin` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-897 | `POST` | `/api/vlm/composer/selected-prepare` | `admin` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-898 | `GET` | `/api/vlm/composer/status` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/vlm/composer/status` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-899 | `POST` | `/api/vlm/describe` | `user` | mutating — needs a body; exercise it in §05 | **401/403** with no token · state actually changes only on a valid call |
| API-900 | `GET` | `/api/vlm/status` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/vlm/status` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.voice `/api/voice` — 10 routes · behaviour owned by §11

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-901 | `GET` | `/api/voice/capabilities` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/voice/capabilities` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-902 | `GET` | `/api/voice/listening` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/voice/listening` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-903 | `GET` | `/api/voice/listening/stream` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/voice/listening/stream` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-904 | `GET` | `/api/voice/mic` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/voice/mic` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-905 | `POST` | `/api/voice/mic/arm` | `user` | mutating — needs a body; exercise it in §11 | **401/403** with no token · state actually changes only on a valid call |
| API-906 | `POST` | `/api/voice/mic/pause` | `user` | mutating — needs a body; exercise it in §11 | **401/403** with no token · state actually changes only on a valid call |
| API-907 | `POST` | `/api/voice/mic/resume` | `user` | mutating — needs a body; exercise it in §11 | **401/403** with no token · state actually changes only on a valid call |
| API-908 | `POST` | `/api/voice/mic/stop` | `user` | mutating — needs a body; exercise it in §11 | **401/403** with no token · state actually changes only on a valid call |
| API-909 | `POST` | `/api/voice/stt` | `user` | mutating — needs a body; exercise it in §11 | **401/403** with no token · state actually changes only on a valid call |
| API-910 | `GET` | `/api/voice/wyoming` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/voice/wyoming` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.webhooks `/api/webhooks` — 6 routes · behaviour owned by §11

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-911 | `GET` | `/api/webhooks` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/webhooks` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-912 | `POST` | `/api/webhooks` | `admin` | mutating — needs a body; exercise it in §11 | **401/403** with no token · state actually changes only on a valid call |
| API-913 | `DELETE` | `/api/webhooks/{hook_id}` | `admin` | mutating — needs a body; exercise it in §11 | **401/403** with no token · state actually changes only on a valid call |
| API-914 | `PATCH` | `/api/webhooks/{hook_id}` | `admin` | mutating — needs a body; exercise it in §11 | **401/403** with no token · state actually changes only on a valid call |
| API-915 | `POST` | `/api/webhooks/{hook_id}` | `open` | mutating — needs a body; exercise it in §11 | **401/403** with no token · state actually changes only on a valid call |
| API-916 | `POST` | `/api/webhooks/{hook_id}/test` | `admin` | mutating — needs a body; exercise it in §11 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.widget `/api/widget` — 3 routes · behaviour owned by §06

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-917 | `GET` | `/api/widget/{token}` | `open` | `GET $B/api/widget/{token}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-918 | `GET` | `/api/widget/{token}/config` | `open` | `GET $B/api/widget/{token}/config` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-919 | `POST` | `/api/widget/{token}/message` | `open` | mutating — needs a body; exercise it in §06 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.workflows `/api/workflows` — 8 routes · behaviour owned by §10

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-920 | `GET` | `/api/workflows` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/workflows` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-921 | `POST` | `/api/workflows` | `admin` | mutating — needs a body; exercise it in §10 | **401/403** with no token · state actually changes only on a valid call |
| API-922 | `POST` | `/api/workflows/hierarchical` | `user` | mutating — needs a body; exercise it in §10 | **401/403** with no token · state actually changes only on a valid call |
| API-923 | `POST` | `/api/workflows/run` | `user` | mutating — needs a body; exercise it in §10 | **401/403** with no token · state actually changes only on a valid call |
| API-924 | `POST` | `/api/workflows/step/generate` | `user` | mutating — needs a body; exercise it in §10 | **401/403** with no token · state actually changes only on a valid call |
| API-925 | `GET` | `/api/workflows/traces` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/workflows/traces` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-926 | `DELETE` | `/api/workflows/{pipeline_id}` | `admin` | mutating — needs a body; exercise it in §10 | **401/403** with no token · state actually changes only on a valid call |
| API-927 | `PUT` | `/api/workflows/{pipeline_id}` | `admin` | mutating — needs a body; exercise it in §10 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.workshop `/api/workshop` — 28 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-928 | `GET` | `/api/workshop/boards` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/workshop/boards` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-929 | `POST` | `/api/workshop/boards` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-930 | `DELETE` | `/api/workshop/boards/{board_id}` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-931 | `GET` | `/api/workshop/boards/{board_id}` | `user` | `GET $B/api/workshop/boards/{board_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-932 | `PUT` | `/api/workshop/boards/{board_id}` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-933 | `POST` | `/api/workshop/boards/{board_id}/cards` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-934 | `DELETE` | `/api/workshop/boards/{board_id}/cards/{card_id}` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-935 | `PUT` | `/api/workshop/boards/{board_id}/cards/{card_id}` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-936 | `POST` | `/api/workshop/boards/{board_id}/cards/{card_id}/comments` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-937 | `GET` | `/api/workshop/boards/{board_id}/cards/{card_id}/diff` | `user` | `GET $B/api/workshop/boards/{board_id}/cards/{card_id}/diff` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-938 | `POST` | `/api/workshop/boards/{board_id}/cards/{card_id}/proposals` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-939 | `POST` | `/api/workshop/boards/{board_id}/cards/{card_id}/proposals/apply` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-940 | `POST` | `/api/workshop/boards/{board_id}/handoff/preview` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-941 | `POST` | `/api/workshop/boards/{board_id}/refine` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-942 | `GET` | `/api/workshop/boards/{board_id}/tasks` | `user` | `GET $B/api/workshop/boards/{board_id}/tasks` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-943 | `POST` | `/api/workshop/boards/{board_id}/tasks` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-944 | `GET` | `/api/workshop/boards/{board_id}/tasks/{task_id}` | `user` | `GET $B/api/workshop/boards/{board_id}/tasks/{task_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-945 | `POST` | `/api/workshop/boards/{board_id}/tasks/{task_id}/approve` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-946 | `POST` | `/api/workshop/boards/{board_id}/tasks/{task_id}/cancel` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-947 | `POST` | `/api/workshop/boards/{board_id}/tasks/{task_id}/correction` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-948 | `POST` | `/api/workshop/boards/{board_id}/tasks/{task_id}/execute` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-949 | `PUT` | `/api/workshop/boards/{board_id}/tasks/{task_id}/plan` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-950 | `GET` | `/api/workshop/handoff/download/{snapshot_id}` | `admin` | `GET $B/api/workshop/handoff/download/{snapshot_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-951 | `POST` | `/api/workshop/handoff/import` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-952 | `POST` | `/api/workshop/handoff/inspect` | `admin` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |
| API-953 | `GET` | `/api/workshop/inspect` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/workshop/inspect` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-954 | `GET` | `/api/workshop/search` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/api/workshop/search` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-955 | `POST` | `/api/workshop/transcript/preview` | `user` | mutating — needs a body; exercise it in §— | **401/403** with no token · state actually changes only on a valid call |

## 14.3.workspace `/api/workspace` — 72 routes · behaviour owned by §7 of `docs/business/WORKSPACE_PILOT_SPEC.md`

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-956 | `GET` | `/api/workspace/admin/audit` | `ws_admin` | `curl -sS -b "nerva_ws_session=$NERVA_WS_ADMIN_SESSION" -o /dev/null -w "%{http_code}\n" $B/api/workspace/admin/audit` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-957 | `GET` | `/api/workspace/admin/audit/export` | `ws_admin` | `curl -sS -b "nerva_ws_session=$NERVA_WS_ADMIN_SESSION" -o /dev/null -w "%{http_code}\n" $B/api/workspace/admin/audit/export` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-958 | `GET` | `/api/workspace/admin/audit/verify` | `ws_admin` | `curl -sS -b "nerva_ws_session=$NERVA_WS_ADMIN_SESSION" -o /dev/null -w "%{http_code}\n" $B/api/workspace/admin/audit/verify` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-959 | `GET` | `/api/workspace/admin/departments` | `ws_admin` | `curl -sS -b "nerva_ws_session=$NERVA_WS_ADMIN_SESSION" -o /dev/null -w "%{http_code}\n" $B/api/workspace/admin/departments` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-960 | `POST` | `/api/workspace/admin/departments` | `ws_admin` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-961 | `DELETE` | `/api/workspace/admin/departments/{department_id}` | `ws_admin` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-962 | `PATCH` | `/api/workspace/admin/departments/{department_id}` | `ws_admin` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-963 | `POST` | `/api/workspace/admin/model/test` | `ws_admin` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-964 | `GET` | `/api/workspace/admin/org` | `ws_admin` | `curl -sS -b "nerva_ws_session=$NERVA_WS_ADMIN_SESSION" -o /dev/null -w "%{http_code}\n" $B/api/workspace/admin/org` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-965 | `PATCH` | `/api/workspace/admin/org` | `ws_admin` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-966 | `GET` | `/api/workspace/admin/smtp` | `ws_admin` | `curl -sS -b "nerva_ws_session=$NERVA_WS_ADMIN_SESSION" -o /dev/null -w "%{http_code}\n" $B/api/workspace/admin/smtp` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-967 | `PUT` | `/api/workspace/admin/smtp` | `ws_admin` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-968 | `POST` | `/api/workspace/admin/smtp/test` | `ws_admin` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-969 | `GET` | `/api/workspace/admin/stats` | `ws_admin` | `curl -sS -b "nerva_ws_session=$NERVA_WS_ADMIN_SESSION" -o /dev/null -w "%{http_code}\n" $B/api/workspace/admin/stats` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-970 | `GET` | `/api/workspace/admin/users` | `ws_admin` | `curl -sS -b "nerva_ws_session=$NERVA_WS_ADMIN_SESSION" -o /dev/null -w "%{http_code}\n" $B/api/workspace/admin/users` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-971 | `POST` | `/api/workspace/admin/users` | `ws_admin` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-972 | `PATCH` | `/api/workspace/admin/users/{user_id}` | `ws_admin` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-973 | `POST` | `/api/workspace/admin/users/{user_id}/invite` | `ws_admin` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-974 | `GET` | `/api/workspace/approvals` | `ws_user` | `curl -sS -b "nerva_ws_session=$NERVA_WS_SESSION" -o /dev/null -w "%{http_code}\n" $B/api/workspace/approvals` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-975 | `POST` | `/api/workspace/approvals` | `ws_user` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-976 | `GET` | `/api/workspace/approvals/eligible` | `ws_user` | `curl -sS -b "nerva_ws_session=$NERVA_WS_SESSION" -o /dev/null -w "%{http_code}\n" $B/api/workspace/approvals/eligible` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-977 | `GET` | `/api/workspace/approvals/{approval_id}` | `ws_user` | `GET $B/api/workspace/approvals/{approval_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-978 | `POST` | `/api/workspace/approvals/{approval_id}/cancel` | `ws_user` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-979 | `POST` | `/api/workspace/approvals/{approval_id}/decide` | `ws_user` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-980 | `GET` | `/api/workspace/conversations` | `ws_user` | `curl -sS -b "nerva_ws_session=$NERVA_WS_SESSION" -o /dev/null -w "%{http_code}\n" $B/api/workspace/conversations` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-981 | `POST` | `/api/workspace/conversations` | `ws_user` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-982 | `DELETE` | `/api/workspace/conversations/{conversation_id}` | `ws_user` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-983 | `GET` | `/api/workspace/conversations/{conversation_id}` | `ws_user` | `GET $B/api/workspace/conversations/{conversation_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-984 | `PATCH` | `/api/workspace/conversations/{conversation_id}` | `ws_user` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-985 | `POST` | `/api/workspace/conversations/{conversation_id}/messages` | `ws_user` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-986 | `GET` | `/api/workspace/departments` | `ws_user` | `curl -sS -b "nerva_ws_session=$NERVA_WS_SESSION" -o /dev/null -w "%{http_code}\n" $B/api/workspace/departments` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-987 | `GET` | `/api/workspace/documents` | `ws_user` | `curl -sS -b "nerva_ws_session=$NERVA_WS_SESSION" -o /dev/null -w "%{http_code}\n" $B/api/workspace/documents` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-988 | `POST` | `/api/workspace/documents` | `ws_user` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-989 | `DELETE` | `/api/workspace/documents/{document_id}` | `ws_user` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-990 | `GET` | `/api/workspace/documents/{document_id}` | `ws_user` | `GET $B/api/workspace/documents/{document_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-991 | `GET` | `/api/workspace/documents/{document_id}/file` | `ws_user` | `GET $B/api/workspace/documents/{document_id}/file` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-992 | `POST` | `/api/workspace/documents/{document_id}/reindex` | `ws_user` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-993 | `POST` | `/api/workspace/invites/accept` | `open` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401/403** with no token · state actually changes only on a valid call |
| API-994 | `POST` | `/api/workspace/invites/lookup` | `open` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401/403** with no token · state actually changes only on a valid call |
| API-995 | `POST` | `/api/workspace/login` | `open` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401/403** with no token · state actually changes only on a valid call |
| API-996 | `POST` | `/api/workspace/login/sso` | `open` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401/403** with no token · state actually changes only on a valid call |
| API-997 | `POST` | `/api/workspace/logout` | `ws_user` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-998 | `GET` | `/api/workspace/me` | `ws_user` | `curl -sS -b "nerva_ws_session=$NERVA_WS_SESSION" -o /dev/null -w "%{http_code}\n" $B/api/workspace/me` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-999 | `PATCH` | `/api/workspace/me` | `ws_user` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-1000 | `POST` | `/api/workspace/me/password` | `ws_user` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-1001 | `GET` | `/api/workspace/me/sessions` | `ws_user` | `curl -sS -b "nerva_ws_session=$NERVA_WS_SESSION" -o /dev/null -w "%{http_code}\n" $B/api/workspace/me/sessions` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1002 | `POST` | `/api/workspace/me/sessions/revoke-others` | `ws_user` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-1003 | `DELETE` | `/api/workspace/me/sessions/{session_id}` | `ws_user` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-1004 | `POST` | `/api/workspace/messages/{message_id}/feedback` | `ws_user` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-1005 | `GET` | `/api/workspace/model` | `ws_user` | `curl -sS -b "nerva_ws_session=$NERVA_WS_SESSION" -o /dev/null -w "%{http_code}\n" $B/api/workspace/model` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1006 | `GET` | `/api/workspace/notifications` | `ws_user` | `curl -sS -b "nerva_ws_session=$NERVA_WS_SESSION" -o /dev/null -w "%{http_code}\n" $B/api/workspace/notifications` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1007 | `POST` | `/api/workspace/notifications/read` | `ws_user` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-1008 | `GET` | `/api/workspace/report-runs/{run_id}` | `ws_user` | `GET $B/api/workspace/report-runs/{run_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-1009 | `GET` | `/api/workspace/report-runs/{run_id}/export` | `ws_user` | `GET $B/api/workspace/report-runs/{run_id}/export` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-1010 | `GET` | `/api/workspace/reports` | `ws_user` | `curl -sS -b "nerva_ws_session=$NERVA_WS_SESSION" -o /dev/null -w "%{http_code}\n" $B/api/workspace/reports` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1011 | `POST` | `/api/workspace/reports` | `ws_user` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-1012 | `DELETE` | `/api/workspace/reports/{report_id}` | `ws_user` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-1013 | `GET` | `/api/workspace/reports/{report_id}` | `ws_user` | `GET $B/api/workspace/reports/{report_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-1014 | `PATCH` | `/api/workspace/reports/{report_id}` | `ws_user` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-1015 | `POST` | `/api/workspace/reports/{report_id}/run` | `ws_user` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-1016 | `GET` | `/api/workspace/reports/{report_id}/runs` | `ws_user` | `GET $B/api/workspace/reports/{report_id}/runs` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-1017 | `GET` | `/api/workspace/session` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/api/workspace/session` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1018 | `POST` | `/api/workspace/setup` | `open` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401/403** with no token · state actually changes only on a valid call |
| API-1019 | `GET` | `/api/workspace/shared-reports` | `ws_user` | `curl -sS -b "nerva_ws_session=$NERVA_WS_SESSION" -o /dev/null -w "%{http_code}\n" $B/api/workspace/shared-reports` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1020 | `GET` | `/api/workspace/workshop-publications` | `ws_user` | `curl -sS -b "nerva_ws_session=$NERVA_WS_SESSION" -o /dev/null -w "%{http_code}\n" $B/api/workspace/workshop-publications` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1021 | `POST` | `/api/workspace/workshop-publications` | `ws_user` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-1022 | `GET` | `/api/workspace/workshop-publications/recipients` | `ws_user` | `curl -sS -b "nerva_ws_session=$NERVA_WS_SESSION" -o /dev/null -w "%{http_code}\n" $B/api/workspace/workshop-publications/recipients` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1023 | `GET` | `/api/workspace/workshop-publications/{publication_id}` | `ws_user` | `GET $B/api/workspace/workshop-publications/{publication_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-1024 | `POST` | `/api/workspace/workshop-publications/{publication_id}/activate` | `ws_user` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-1025 | `GET` | `/api/workspace/workshop-publications/{publication_id}/download` | `ws_user` | `GET $B/api/workspace/workshop-publications/{publication_id}/download` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-1026 | `POST` | `/api/workspace/workshop-publications/{publication_id}/recipients/{recipient_id}/revoke` | `ws_user` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |
| API-1027 | `POST` | `/api/workspace/workshop-publications/{publication_id}/revisions` | `ws_user` | mutating — needs a body; exercise it in §7 of `docs/business/WORKSPACE_PILOT_SPEC.md` | **401** `auth_required` with no session · **403** `csrf_failed` without `X-CSRF-Token` · state actually changes only on a valid call |

## 14.3.(root) `(root)` — 1 routes · behaviour owned by §03

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1028 | `GET` | `/` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3..well-known `.well-known` — 2 routes · behaviour owned by §08

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1029 | `GET` | `/.well-known/agent-card` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/.well-known/agent-card` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1030 | `GET` | `/.well-known/oauth-protected-resource` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/.well-known/oauth-protected-resource` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.admin `admin` — 1 routes · behaviour owned by §03 · 06

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1031 | `GET` | `/admin` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/admin` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.agents `agents` — 1 routes · behaviour owned by §02

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1032 | `GET` | `/agents` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/agents` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.autonomy `autonomy` — 17 routes · behaviour owned by §07

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1033 | `GET` | `/autonomy/approvals` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/autonomy/approvals` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1034 | `GET` | `/autonomy/brief` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/autonomy/brief` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1035 | `GET` | `/autonomy/interrupts` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/autonomy/interrupts` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1036 | `GET` | `/autonomy/mediation` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/autonomy/mediation` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1037 | `GET` | `/autonomy/mode` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/autonomy/mode` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1038 | `POST` | `/autonomy/mode` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-1039 | `GET` | `/autonomy/observer` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/autonomy/observer` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1040 | `POST` | `/autonomy/observer/run` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-1041 | `GET` | `/autonomy/policy` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/autonomy/policy` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1042 | `POST` | `/autonomy/policy` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-1043 | `GET` | `/autonomy/preferences/suggestions` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/autonomy/preferences/suggestions` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1044 | `GET` | `/autonomy/status` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/autonomy/status` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1045 | `GET` | `/autonomy/tasks` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/autonomy/tasks` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1046 | `POST` | `/autonomy/tasks` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-1047 | `POST` | `/autonomy/tasks/groups/{group_id}/reject` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-1048 | `POST` | `/autonomy/tasks/{task_id}/consent` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-1049 | `POST` | `/autonomy/tasks/{task_id}/decision` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.bench `bench` — 2 routes · behaviour owned by §10

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1050 | `GET` | `/bench` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/bench` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1051 | `GET` | `/bench/stats` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/bench/stats` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.brain `brain` — 1 routes · behaviour owned by §06

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1052 | `GET` | `/brain` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/brain` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.chat `chat` — 11 routes · behaviour owned by §02

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1053 | `POST` | `/chat` | `user` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-1054 | `POST` | `/chat/interrupt` | `user` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-1055 | `GET` | `/chat/pending` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/chat/pending` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1056 | `POST` | `/chat/pending/{prompt_id}/answer` | `user` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-1057 | `POST` | `/chat/steer` | `user` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-1058 | `POST` | `/chat/stream` | `user` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-1059 | `POST` | `/chat/stream/attach` | `user` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-1060 | `POST` | `/chat/stream/discard` | `user` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-1061 | `GET` | `/chat/stream/live` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/chat/stream/live` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1062 | `POST` | `/chat/stream/resume` | `user` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |
| API-1063 | `POST` | `/chat/wire/ticket` | `user` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.dashboard `dashboard` — 1 routes · behaviour owned by §05

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1064 | `GET` | `/dashboard` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/dashboard` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.docs `docs` — 2 routes · behaviour owned by §01

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1065 | `GET` | `/docs` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/docs` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1066 | `GET` | `/docs/oauth2-redirect` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/docs/oauth2-redirect` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.favicon.ico `favicon.ico` — 1 routes · behaviour owned by §03

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1067 | `GET` | `/favicon.ico` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/favicon.ico` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.healthz `healthz` — 1 routes · behaviour owned by §01

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1068 | `GET` | `/healthz` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/healthz` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.heartbeat `heartbeat` — 4 routes · behaviour owned by §07

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1069 | `GET` | `/heartbeat/status` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/heartbeat/status` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1070 | `POST` | `/heartbeat/{agent_id}/run` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-1071 | `POST` | `/heartbeat/{agent_id}/start` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-1072 | `POST` | `/heartbeat/{agent_id}/stop` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.learning `learning` — 3 routes · behaviour owned by §07

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1073 | `GET` | `/learning` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/learning` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1074 | `POST` | `/learning/promote` | `admin` | mutating — needs a body; exercise it in §07 | **401/403** with no token · state actually changes only on a valid call |
| API-1075 | `GET` | `/learning/stats` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/learning/stats` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.manifest.webmanifest `manifest.webmanifest` — 1 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1076 | `GET` | `/manifest.webmanifest` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/manifest.webmanifest` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.map `map` — 1 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1077 | `GET` | `/map` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/map` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.memory `memory` — 4 routes · behaviour owned by §09

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1078 | `GET` | `/memory` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/memory` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1079 | `POST` | `/memory/clear` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-1080 | `GET` | `/memory/stats` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/memory/stats` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1081 | `GET` | `/memory/{agent_id}` | `user` | `GET $B/memory/{agent_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |

## 14.3.metrics `metrics` — 1 routes · behaviour owned by §07

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1082 | `GET` | `/metrics` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/metrics` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.mission-control `mission-control` — 1 routes · behaviour owned by §06

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1083 | `GET` | `/mission-control` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/mission-control` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.openapi.json `openapi.json` — 1 routes · behaviour owned by §01

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1084 | `GET` | `/openapi.json` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/openapi.json` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.os `os` — 2 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1085 | `GET` | `/os` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/os` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1086 | `GET` | `/os/{path:path}` | `open` | `GET $B/os/{path:path}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |

## 14.3.plugins `plugins` — 2 routes · behaviour owned by §02

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1087 | `GET` | `/plugins` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/plugins` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1088 | `PUT` | `/plugins/{plugin_id}/toggle` | `admin` | mutating — needs a body; exercise it in §02 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.readyz `readyz` — 1 routes · behaviour owned by §01

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1089 | `GET` | `/readyz` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/readyz` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.redoc `redoc` — 1 routes · behaviour owned by §01

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1090 | `GET` | `/redoc` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/redoc` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.sandbox `sandbox` — 4 routes · behaviour owned by §08

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1091 | `POST` | `/sandbox/execute` | `user` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-1092 | `GET` | `/sandbox/kernels` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/sandbox/kernels` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1093 | `POST` | `/sandbox/kernels/reset` | `user` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-1094 | `GET` | `/sandbox/status` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/sandbox/status` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.security `security` — 2 routes · behaviour owned by §08

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1095 | `GET` | `/security` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/security` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1096 | `GET` | `/security/status` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/security/status` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.sessions `sessions` — 33 routes · behaviour owned by §09

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1097 | `GET` | `/sessions` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/sessions` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1098 | `GET` | `/sessions/background` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/sessions/background` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1099 | `POST` | `/sessions/continue` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-1100 | `GET` | `/sessions/deleted` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/sessions/deleted` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1101 | `POST` | `/sessions/deleted/{set_id}/restore` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-1102 | `POST` | `/sessions/import` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-1103 | `GET` | `/sessions/page` | `admin` | `curl -sS -H "X-Admin-Token: ${NERVA_ADMIN_TOKEN:-$JARVIS_ADMIN_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/sessions/page` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1104 | `POST` | `/sessions/prune` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-1105 | `POST` | `/sessions/prune/review` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-1106 | `POST` | `/sessions/resolve` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-1107 | `POST` | `/sessions/resume` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-1108 | `POST` | `/sessions/search` | `admin` | `POST $B/sessions/search` with the owner header and JSON `{"query":"project notes","limit":5}` | **200** with up to five matching retained messages and a truncation flag. The current conversation stays selected. |
| API-1109 | `GET` | `/sessions/todo` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/sessions/todo` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1110 | `DELETE` | `/sessions/{session_id}` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-1111 | `POST` | `/sessions/{session_id}/archive` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-1112 | `POST` | `/sessions/{session_id}/background` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-1113 | `GET` | `/sessions/{session_id}/branch` | `admin` | `GET $B/sessions/{session_id}/branch` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-1114 | `POST` | `/sessions/{session_id}/branch` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-1115 | `GET` | `/sessions/{session_id}/checkouts` | `admin` | `GET $B/sessions/{session_id}/checkouts` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-1116 | `GET` | `/sessions/{session_id}/context` | `admin` | `GET $B/sessions/{session_id}/context` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-1117 | `GET` | `/sessions/{session_id}/heartbeat` | `admin` | `GET $B/sessions/{session_id}/heartbeat` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-1118 | `POST` | `/sessions/{session_id}/heartbeat` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-1119 | `POST` | `/sessions/{session_id}/pin` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-1120 | `GET` | `/sessions/{session_id}/presence` | `admin` | `GET $B/sessions/{session_id}/presence` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-1121 | `PUT` | `/sessions/{session_id}/project` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-1122 | `PUT` | `/sessions/{session_id}/read-state` | `admin` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-1123 | `PATCH` | `/sessions/{session_id}/title` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-1124 | `GET` | `/sessions/{session_id}/todo` | `user` | `GET $B/sessions/{session_id}/todo` with a real id from this group's list route | **200** with the plan for a live id · **200** with an empty list for an unknown one (no plan is kept for it) · **400** for an id that is not a session id — never a fabricated plan |
| API-1125 | `GET` | `/sessions/{session_id}/trajectories` | `admin` | `GET $B/sessions/{session_id}/trajectories` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-1126 | `GET` | `/sessions/{session_id}/transcript` | `admin` | `GET $B/sessions/{session_id}/transcript` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |
| API-1127 | `POST` | `/sessions/{session_id}/unarchive` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-1128 | `POST` | `/sessions/{session_id}/unpin` | `user` | mutating — needs a body; exercise it in §09 | **401/403** with no token · state actually changes only on a valid call |
| API-1129 | `GET` | `/sessions/{session_id}/view` | `user` | `GET $B/sessions/{session_id}/view` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |

## 14.3.skills `skills` — 4 routes · behaviour owned by §08

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1130 | `GET` | `/skills` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/skills` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1131 | `GET` | `/skills/hermes/catalog` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/skills/hermes/catalog` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1132 | `POST` | `/skills/import` | `admin` | mutating — needs a body; exercise it in §08 | **401/403** with no token · state actually changes only on a valid call |
| API-1133 | `GET` | `/skills/imported` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/skills/imported` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.status `status` — 1 routes · behaviour owned by §01

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1134 | `GET` | `/status` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/status` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.sw-v2.js `sw-v2.js` — 1 routes · behaviour owned by §—

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1135 | `GET` | `/sw-v2.js` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/sw-v2.js` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.sw.js `sw.js` — 1 routes · behaviour owned by §06

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1136 | `GET` | `/sw.js` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/sw.js` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.tasks `tasks` — 1 routes · behaviour owned by §07

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1137 | `GET` | `/tasks` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/tasks` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.ticker `ticker` — 1 routes · behaviour owned by §03

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1138 | `GET` | `/ticker` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/ticker` | **200** — or a documented 4xx/503 whose body says honestly why |

## 14.3.tts `tts` — 2 routes · behaviour owned by §11

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1139 | `POST` | `/tts` | `user` | mutating — needs a body; exercise it in §11 | **401/403** with no token · state actually changes only on a valid call |
| API-1140 | `POST` | `/tts/stream` | `user` | mutating — needs a body; exercise it in §11 | **401/403** with no token · state actually changes only on a valid call |

## 14.3.v1 `v1` — 7 routes · behaviour owned by §03

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1141 | `GET` | `/v1` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/v1` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1142 | `GET` | `/v1/capabilities` | `user` | `curl -sS -H "X-User-Token: ${NERVA_USER_TOKEN:-$JARVIS_USER_TOKEN}" -o /dev/null -w "%{http_code}\n" $B/v1/capabilities` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1143 | `POST` | `/v1/chat/completions` | `open` | mutating — needs a body; exercise it in §03 | **401/403** with no token · state actually changes only on a valid call |
| API-1144 | `GET` | `/v1/models` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/v1/models` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1145 | `POST` | `/v1/responses` | `open` | mutating — needs a body; exercise it in §03 | **401/403** with no token · state actually changes only on a valid call |
| API-1146 | `DELETE` | `/v1/responses/{response_id}` | `open` | mutating — needs a body; exercise it in §03 | **401/403** with no token · state actually changes only on a valid call |
| API-1147 | `GET` | `/v1/responses/{response_id}` | `open` | `GET $B/v1/responses/{response_id}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |

## 14.3.v2 `v2` — 4 routes · behaviour owned by §03

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1148 | `GET` | `/v2` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/v2` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1149 | `GET` | `/v2/manifest.webmanifest` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/v2/manifest.webmanifest` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1150 | `GET` | `/v2/sw-v2.js` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/v2/sw-v2.js` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1151 | `GET` | `/v2/{path:path}` | `open` | `GET $B/v2/{path:path}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |

## 14.3.workspace `workspace` — 3 routes · behaviour owned by §7 of `docs/business/WORKSPACE_PILOT_SPEC.md`

| ID | Method | Path | Tier | Probe | Expect |
|----|--------|------|------|-------|--------|
| API-1152 | `GET` | `/workspace` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/workspace` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1153 | `GET` | `/workspace/` | `open` | `curl -sS -o /dev/null -w "%{http_code}\n" $B/workspace/` | **200** — or a documented 4xx/503 whose body says honestly why |
| API-1154 | `GET` | `/workspace/{path:path}` | `open` | `GET $B/workspace/{path:path}` with a real id from this group's list route | **200** for a live id · **404** for a bogus one — never a fabricated record |

## 14.Z Coverage ledger

| Pass | Routes | Needs | Records |
|---|---|---|---|
| A — existence & honesty | 394 read routes | booted server | one line per non-200 |
| B — tier enforcement | ≥20 sampled + all 87 `open` | 🌐 second device | expected vs actual code per route |
| C — payload leak hunt | every `user`/`open` collection route | booted server | body excerpt per suspected leak |
| Mutating routes | 658 | see the §-pointer per group | exercised by owning section, not here |
| **Total enumerated** | **1154** | — | — |

## Open gaps found while writing

- The `open` tier is the largest unaudited attack surface in the sweep (87 routes). Pass C is the only thing standing between it and a tier leak; budget real time for it rather than treating it as a formality.
- Templated read routes (`{id}` paths) are skipped by the Pass-A driver because they need a live id. They are covered by their owning sections — but that means a broken templated route can only be caught there, so do not treat a green Pass A as full read coverage.
- Mutating routes are deliberately not fired here. A sweep that POSTs blindly across 658 routes would mutate the owner's real state — the opposite of a safe manual.

*Generated by `scripts/gen_api_sweep.py` from the route snapshots at the committed revision.*
