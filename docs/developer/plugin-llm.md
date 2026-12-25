# The plugin LLM facade, and the answers a plugin hears

How a built-in plugin (the ones under `agents/core/plugins/`, built by
`agents/core/plugin_manager.py::PluginManager`) makes its own model call. This is the
Hermes `ctx.llm` lane, narrowed on purpose:

- **Only in-tree plugins.** Third-party extensions get no host object at all (the
  sandbox contract in `agents/core/extensions/runtime.py`), so there is no facade for
  them and none is planned.
- **Strict-local.** Every call goes through `agents/core/llm/auxiliary_text.py::run_oneshot`,
  the auxiliary rail: the router's fail-closed local backend, the auxiliary
  data-handling consent boundary, job model pins excluded, bounded budgets. The
  plugin's own `network_access` or `data_scope` never widens it; there is no cloud
  route here.
- **Stateless.** Nothing is read from or written to a session; history reaches the
  model only if the plugin puts it in the prompt.

## Declare it

The manifest opts in. `llm_access` defaults to `False`, and no shipped plugin sets it
yet (`agents/core/plugin_gate.py::PluginManifest`):

```python
PluginManifest(
    id="digest", name="Digest", version="0.1.0", description="Summarises feeds",
    network_access=NetworkAccess.NONE, data_scope=DataScope.LOCAL_ONLY,
    agents_served=["all"], llm_access=True,
)
```

## Ask for the facade

The plugin never imports the rail. `PluginManager.build` calls `attach_llm(llm)` on
each built plugin that defines it, with a facade bound to that plugin's gate id:

```python
class DigestPlugin:
    def attach_llm(self, llm):
        self.llm = llm

    async def digest(self, text: str) -> str:
        return await self.llm.complete(text, system="Summarise in two lines.", max_tokens=120)

    async def digest_live(self, text: str, on_piece) -> str:
        return await self.llm.stream(text, on_token=on_piece, max_tokens=120)
```

`agents/core/plugin_manager.py::PluginLLM.complete` returns the answer;
`agents/core/plugin_manager.py::PluginLLM.stream` also hands each piece to `on_token`.
Calls are labelled `plugin:<id>` in `agents/core/llm/auxiliary_text.py::oneshot_usage`.

## What refuses

The gate is asked at **every call**, not at attach time. A call raises
`agents/core/plugin_manager.py::PluginLLMRefused` when the plugin is unknown, switched
off (the load set, a toggle, safe mode), or its manifest does not declare
`llm_access`. A missing local model raises the rail's own `RuntimeError`, an
out-of-bounds budget `AuxiliaryConfigError`, and a backend that answers with its fixed
failure text `AuxiliaryBackendFailure`.

## Stream callbacks

The callback is not awaited inside the token loop. It runs on its own worker behind a
bounded queue (`agents/core/plugin_manager.py::_StreamObserver`, 64 pieces): generation does
not wait for a callback that awaits (one that blocks the event loop holds the hub), and when it falls behind the oldest queued
pieces are dropped and counted in `PluginLLM.dropped_tokens`. A callback that raises
is logged and skipped. The value returned by `stream()` is always the whole answer.

This is a per-call callback on the plugin's own model call. It hears nothing of the owner's
conversation; for that, see the next section.

## Hear the answers in the chats

A plugin that should know when an answer begins, goes on and ends declares it and has one
method (`agents/core/stream_observers.py`, H414):

```python
PluginManifest(id="lamp", …, network_access=NetworkAccess.NONE, data_scope=DataScope.LOCAL_ONLY,
               stream_access="counts")

class LampPlugin:
    async def on_stream(self, event):        # event.kind: "start", "delta" or "end"
        if event.kind == "start":
            await self.glow()
```

| `event.` | |
|---|---|
| `turn_id`, `session_id`, `surface`, `agent`, `model`, `at` | which answer this is; at the end `model` is the one that finished it |
| `waited_ms` | from the question to the first words (start and end) |
| `missed` | at the start: whole answers this plugin was too slow for since the last one it heard |
| `index`, `chars` | which delta it is, and how many characters it has; at the end `chars` is the whole answer |
| `text` | the words of a delta, only with `stream_access="text"` |
| `ms`, `status`, `dropped` | at the end: how long the words took, `done`, `failed` or `stopped`, and the deltas of this answer the plugin was too slow for |

- The words of a quarter of a second are one delta; an answer has at most 400.
- `text` needs a manifest without a network and with `LOCAL_ONLY` data, and stays empty while a
  strictly local agent speaks. Every other plugin hears counts.
- `on_stream` must be `async def`; the hub's log names a plugin where it is not, and that one hears
  nothing. It runs on the hub's event loop, so work that blocks belongs in `asyncio.to_thread`.
- No turn awaits a plugin: each has a queue of 128 events. One that falls behind loses deltas first.
  If only starts and ends are left in its queue, it misses whole answers: a full queue never costs it
  the end of an answer whose start it heard.
- One that takes longer than five seconds, or fails, five times in a row hears nothing more until the
  hub starts again, not even the end of an answer under way. What `on_stream` returns is not read.
- A command's answer is no stream, and neither is a reply that is not shown while it is written, or
  one that failed before its first words.
- A plugin that is switched off hears nothing from the next message on.

`agents/core/plugins/reply_pace.py` is the shipped example: it keeps how long each model took to
begin and how fast it wrote, and the MODELS · USAGE cards of the HUD show it.
