# Run a local model and check that it works here

You need owner access and one server: Ollama or LM Studio. Everything on this page stays on your computer
and costs nothing.

## Start a server

**Ollama.** Install it, then `ollama pull qwen2.5:7b` (or another model). Choose how much text it may read at
once, because Ollama's own default is often too short:

```bash
nerva config set llm.ollama_num_ctx 32768
```

This applies to every Ollama model Nerva uses. A longer context takes more memory.

**LM Studio.** Load a model, set its context length when you load it, then **Developer → Start Server**.

**Another server.** One that speaks the same protocol as LM Studio (`/v1/models` and `/v1/chat/completions`),
such as llama.cpp's server or vLLM, can take LM Studio's place: `nerva config set llm.lm_studio_url
http://127.0.0.1:8000`. Start it with the flags its own guide gives for tool calls. Such a server does not tell
Nerva its context, so Nerva measures it up to the minimum only.

**A server that asks for a key.** LM Studio with authentication on, vLLM or llama.cpp started with `--api-key`, or
Ollama behind a proxy. **Integrations → Local and your own endpoints** then shows "asks for a key": enter it beside
the address, or run `nerva config set NERVA_LM_STUDIO_API_KEY` (`NERVA_OLLAMA_API_KEY` for Ollama; it asks for the
value without showing it). The key is stored encrypted and sent only to the address the server has at that moment.
When you change the address, the key stays behind and the page says so; enter it again for the new one. A key in
`.env` belongs to the address in `.env` in the same way (`NERVA_LM_STUDIO_URL`, `NERVA_OLLAMA_URL`). Over plain
`http` a key is sent to this computer and your own network only.

## Load and unload

**Model Setup → Browse local models** shows the memory that is free for models now, on the graphics card and in
ordinary memory. Before LM Studio or Ollama is told to load a model, Nerva measures that memory and compares it with
what the model takes: what it was seen to take here, else the size of its file. The system keeps a tenth of the
ordinary memory.

- **It does not fit now.** Nothing is loaded. You see how much it needs, how much is free and which loaded models
  would have to go. In the HUD one button unloads those (as few as it takes, the model in use last) and loads yours.
- **It cannot fit** even with no other model loaded: nothing is unloaded either. If your graphics card is one that
  Nerva cannot read (it reads NVIDIA, Apple and AMD with `rocm-smi`), set `NERVA_VRAM_TOTAL_MB` to its memory.
- **After a load or an unload** Nerva reads the server's own list and the memory again. A model the server does not
  list is reported as not loaded, whatever the command said, and the answer says how much it took or gave back.

The size of the file is the least a model takes, so one that only just fits can still end up partly in ordinary
memory, or be refused by the server. For a server on another computer, or one that does not say what is loaded,
nothing is measured and the answer says so. Loading and unloading by the buttons works for LM Studio on this
computer; Ollama models are loaded and unloaded in the chat (`ollama load NAME`, `ollama unload NAME`) and by Ollama
itself when they are used.

With `NERVA_MODEL_MANAGER=1` (off by default) Nerva does this by itself before each local answer: when the model does
not fit, it unloads the one used longest ago, never one that is answering. It measures in the same way, adds a fifth
to the size of a file for the context, and keeps `NERVA_VRAM_RESERVE_MB` free on the card.

## Measure the model

Open **Model Setup → Browse local models** and press **measure** beside a model, or run:

```bash
nerva model --measure qwen2.5:7b
```

Nerva sends made-up text to that model. None of your conversations are used. It finds out:

- **The context that really works.** It fills the context with one word near the start and one in the middle, and
  asks for both. The size counts only when the server read all of it and the model gave back both words. A server
  can report 32,768 tokens and still drop the start of a prompt without an error. A model that was still thinking when
  its answer had to end is shown as not measured.
- **Memory.** Ollama says how much the loaded model takes and how much of that is on the graphics card. The part
  that is not on the card runs more slowly. LM Studio does not say it, so you see the size of the file beside the
  memory of the card.
- **Speed.** Tokens written a second, and how long 200 words take. Ollama's own timing is used. For LM Studio
  Nerva times the whole request, so that figure includes the wait.

It can take minutes, loads the model and can push another one out of memory. Chats are slower while it runs, and
a chat at the same time makes the figures worse. **Stop** (or Ctrl+C) ends it and saves nothing. A context that
takes more than 15 minutes to fill is reported as far as it got.

The result belongs to this model file, this context setting and this computer. When one of them changes, it is
shown as out of date and no longer used.

## Why Nerva refuses a model

A model is refused when you choose it, with the reason, if:

| Reason | What to do |
|---|---|
| Its context is shorter than the minimum, 16,384 tokens | Give it a longer context, or choose another model |
| Its file is larger than the memory of this computer | Choose a smaller one, or measure it if you know that it fits |
| It was measured here and lost part of a prompt that fits its context | Set the context to the size that worked, then measure it again |

This holds for the default model, a change of `llm.backend_type` that gives its name to another server, Howard's model,
local fallback models, `/model` in a chat, the model of an agent, a channel or a chat, a job's or a sub-agent's model,
a board task's own model, the local models of a Mixture-of-Agents preset (when it is saved and when it is activated)
and a settings import. A model for a background task needs 2,048 tokens. There is no "choose it anyway".

The minimum is yours. A first message is about 11,000 tokens with Nerva's tools on and about 3,000 without them;
the rest is for the conversation. To accept a shorter context: `nerva config set llm.min_context_tokens 8192`.

The model in use is never switched off by this. It is marked **unsafe** in the list, and you decide. "Not measured"
means what it says: nothing is known against the model, and nothing for it. Resetting settings, undoing a reset and
restoring a backup or a profile put the old choice back without this check; the list still marks it. A new
address for Ollama or LM Studio is not checked either: measure the model again there.

When a server does not start, does not list the model or answers slowly, see
[local model servers](TROUBLESHOOTING.md#local-model-servers).
