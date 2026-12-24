# GPU Runbook — the last two scope-1.0 items (H12.14 & H13.3)

These are the only two `scope-1.0` items not buildable/verifiable in-sandbox
(194/196 done). Both are **GPU/host-deployment** steps — no application code to
write. The software they plug into already exists; this runbook makes them
turnkey when you're on real hardware.

| Item | What | Needs | Software already in place |
|------|------|-------|---------------------------|
| **H12.14** | Small fine-tuned agentic model (task router / tool-caller), $0 COGS | 1× NVIDIA GPU; by calculation, 24 GB has room for a base model of up to 1.7B ([memory limits](#memory-limits-of-the-training-step)) | `nerva sessions export`, `training/sft_grpo.py` (H11.3); `HybridRouter` local tier |
| **H13.3** | Speculative decoding (draft → target), 1.5–2.5× interactive throughput, **output-identical** | 1× GPU with VRAM for target+draft, vLLM or llama.cpp | `HybridRouter` deep tier (`JARVIS_DEEP_MODEL`); VLM/OpenAI-compatible backends |

The commands of H12.14, H13.3 and H22.4 are for **PowerShell on Windows**. Run each block from the
folder of your Nerva checkout, after `INSTALL.bat` has made its `.venv`.

> **What was run and what was not (2026-12-24).** On a Linux computer without a graphics card,
> PowerShell 7.7 accepted the syntax of every block. The H12.14 steps from the exported file to
> `ollama create`, with training switched to the processor, ran there with a very small random model.
> `llama-server` answered with such a model and a draft. The H13.3 check compared that load with one without
> the draft, and the H22.4 check told Ollama with `OLLAMA_NUM_PARALLEL` at `1` from Ollama at `2`. The speeds
> measured there say nothing about a graphics card.
> **Not run:** anything on Windows, Windows PowerShell 5.1, the installers, training on a graphics card or
> with a base model of real size, WSL, vLLM, and the H13.3 check with LM Studio. There the commands follow the tools' own documentation.
> Only the LM Studio record below comes from a Windows computer with a graphics card.

---

## H12.14 — Fine-tune the agentic model

`training/sft_grpo.py` runs supervised fine-tuning of the whole model. It has no GRPO stage and no
LoRA option, in spite of its name.

### Memory limits of the training step

Training holds four numbers for each parameter: the weight, its gradient and the two averages of the
AdamW optimizer. Qwen3 loads in a 2-byte format, so that is 8 bytes for each parameter. The text of the
turns needs more memory on top, and more for longer turns; that part has not been measured.

| Base model | Parameters | Weights, gradients and optimizer | On a 24 GB card |
|---|---|---|---|
| `Qwen/Qwen3-0.6B` | 0.60 billion | 4.8 GB | fits by this count; start here |
| `Qwen/Qwen3-1.7B` | 1.72 billion | 13.8 GB | leaves about 10 GB for the turns |
| `Qwen/Qwen3-4B` | 4.02 billion | 32.2 GB | does not fit |

These models reuse the word table as their output layer. The model page of the two small ones shows 0.75 and
2.03 billion because their file holds that table twice; training counts it once.

`training/sft_grpo.py` picks `Qwen/Qwen3-4B` when you name no model, so always name one. Before
training, stop the local models that are loaded: `ollama stop <model>`, `lms unload --all`. `nvidia-smi`
shows what is still in use.

### 1. Install the tools once

The training packages go into their own environment, not into Nerva's `.venv`. On Windows a plain
`pip install torch` installs a build that cannot use the graphics card, so PyTorch comes from
[its own package index](https://pytorch.org/get-started/locally/).

```powershell
$work = "$env:USERPROFILE\nerva-finetune"
New-Item -ItemType Directory -Force "$work\exports" | Out-Null
winget install Git.Git
winget install llama.cpp
winget install Ollama.Ollama
& ".\.venv\Scripts\python.exe" -m venv "$work\venv"
& "$work\venv\Scripts\python.exe" -m pip install torch --index-url https://download.pytorch.org/whl/cu132
& "$work\venv\Scripts\python.exe" -m pip install trl transformers datasets accelerate sentencepiece
& "$work\venv\Scripts\python.exe" -c "import torch; print(torch.__version__, torch.cuda.is_available())"
```

The last line must print `True`. If it prints `False`, update the NVIDIA driver, or take the index address
that the PyTorch page gives for your card. Then **open a new PowerShell window** in the checkout, so that
`git`, `llama-quantize` and `ollama` are found, and set the names the next steps use. Keep this window
for all the steps that follow.

```powershell
$py = ".\.venv\Scripts\python.exe"
$work = "$env:USERPROFILE\nerva-finetune"
$train = "$work\venv\Scripts\python.exe"
$base = "Qwen/Qwen3-0.6B"
$maxTokens = 16384
$dataRoot = (& $py -m agents.cli config path --json | Out-String | ConvertFrom-Json).data_root
```

If your `.env` moves the data folder (`NERVA_HOME`), set the same value in this window first, for example
`$env:NERVA_HOME = "D:\Nerva"`: the offline commands do not read `.env`.

### 2. Collect full turns and export them

The data source is the hub's **full-turn session export**: the system prompt, the tools the model was
offered, each tool call with its result, and the reply. Saving is off by default. Stop the hub, then
start it like this in a window of its own:

```powershell
$env:NERVA_SAVE_TRAJECTORIES = "1"
.\START.bat
```

Only turns made from then on are saved, one file for each session under `trajectories` in the data
folder, with recognised API keys and tokens removed. A text longer than 32,000 characters is cut, a
session's file stops growing at 16 MB, and an export holds the last 1,000 turns of a session. A turn that
uses private memory is not saved. A turn that was stopped, ran out of time or failed is saved too, marked
as not completed; `--completed-only` in the export below leaves it out.

When you have collected enough turns, export them in the first window while the hub runs. The export
needs admin rights: if your hub uses an admin token, first set `$env:NERVA_ADMIN_TOKEN` in this window.

```powershell
foreach ($file in Get-ChildItem "$dataRoot\trajectories\*.jsonl") {
    & $py -m agents.cli sessions export $file.BaseName --format messages --completed-only -o "$work\exports\$($file.Name)"
}
```

These files contain your conversations and what the tools read. They stay outside the checkout on
purpose. Read them and delete what must not end up in a model. Prefer turns where the agent picked the
right tool.

<details>
<summary>The learning logs are a poor second source</summary>

The learning logs keep the first 200 characters of a request and the first 500 of an answer, and no tool
calls. A model trained on them learns short answers, not tool use. They need no saving switch, and their
rows are short enough for `sft_grpo.py` as it is:

```powershell
$logs = (Get-ChildItem "$dataRoot\learning\*.jsonl").FullName
& $py training\prepare_data.py $logs --min-score 1.0 -o "$work\pairs.jsonl"
& $train training\sft_grpo.py --data "$work\pairs.jsonl" --model $base --out "$work\ft-jarvis" --epochs 1
```

Then go on at step 4.

</details>

### 3. Train

Two limits decide how the export is trained:

- `sft_grpo.py` keeps the TRL default of 1,024 tokens for each row and cuts the rest off the end. The
  definitions of the built-in tools alone are about 11,000 tokens in a default owner turn, so the
  answer would be cut away. The block below raises the limit to `$maxTokens`.
- The tool definitions of different turns can hold values of different types in the same place, for
  example a default that is a number in one tool and text in another. The training library may refuse such a
  file. The first part of the block therefore writes each turn as the plain text the model reads,
  and leaves out the turns that are longer than `$maxTokens`.

```powershell
@'
import json, sys
from pathlib import Path
from transformers import AutoTokenizer

base, limit, exports, out = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
tokenizer = AutoTokenizer.from_pretrained(base)
lengths, kept = [], []
for path in sorted(Path(exports).glob("*.jsonl")):
    with open(path, encoding="utf-8") as rows:
        for line in rows:
            row = json.loads(line)
            text = tokenizer.apply_chat_template(
                row["messages"], tools=row["tools"] or None, tokenize=False).rstrip()
            lengths.append(len(tokenizer(text)["input_ids"]))
            if lengths[-1] <= limit:
                kept.append(json.dumps({"text": text}, ensure_ascii=False) + "\n")
Path(out).write_text("".join(kept), encoding="utf-8")
print(f"{len(kept)} of {len(lengths)} turns fit in {limit} tokens; the longest has {max(lengths, default=0)}")
'@ | Set-Content -Encoding ascii "$work\render.py"
& $train "$work\render.py" $base $maxTokens "$work\exports" "$work\sft.jsonl"
```

If it says that `0` turns fit, raise `$maxTokens` or collect other turns. Then train:

```powershell
& $train -c "import functools, sys, trl; sys.path.insert(0, 'training'); import sft_grpo; trl.SFTConfig = functools.partial(trl.SFTConfig, max_length=int(sys.argv[4])); sft_grpo.run_sft(*sys.argv[1:4])" "$work\sft.jsonl" $base "$work\ft-jarvis" $maxTokens
```

The result is in `$work\ft-jarvis`. If it stops with `CUDA out of memory`, set a smaller `$maxTokens`, run
both blocks again and accept that the longer turns are left out, or use a smaller base model.

### 4. Convert it and give it to Ollama

Ollama [does not make GGUF files smaller itself](https://docs.ollama.com/import), so llama.cpp converts the
model and [`llama-quantize`](https://github.com/ggml-org/llama.cpp/blob/master/tools/quantize/README.md)
reduces it. Convert in the training environment: the environment that llama.cpp's own requirements file makes
has an older `transformers`, which could not read the saved tokenizer.

```powershell
git clone --depth 1 https://github.com/ggml-org/llama.cpp "$work\llama.cpp"
& $train "$work\llama.cpp\convert_hf_to_gguf.py" "$work\ft-jarvis" --outtype f16 --outfile "$work\ft-jarvis-f16.gguf"
llama-quantize "$work\ft-jarvis-f16.gguf" "$work\ft-jarvis-q4.gguf" Q4_K_M
ollama pull qwen3:0.6b
(ollama show --modelfile qwen3:0.6b) -replace '^FROM .*', 'FROM ./ft-jarvis-q4.gguf' | Set-Content -Encoding utf8 "$work\Modelfile"
ollama create jarvis-agentic -f "$work\Modelfile"
```

The `Modelfile` is copied from the Qwen3 model in Ollama's library because it holds the template that
tool calls need. For another base model, pull the library model of that family.

### 5. Let Nerva use it

```powershell
& $py -m agents.cli config set llm.backend_type ollama
& $py -m agents.cli config set llm.ollama_num_ctx $maxTokens
& $py -m agents.cli config set llm.default_model jarvis-agentic:latest
```

Nerva refuses a context under 16,384 tokens. If you had to lower `$maxTokens`, lower
[the minimum](local-models.md#why-nerva-refuses-a-model) first.

Restart the hub. Every turn that Nerva answers with its default local model now uses `jarvis-agentic`. Write
the name with `:latest`: that is how Ollama lists it, and for a name that is not in the list the hub takes the
first model of the list. `llm.backend_type` matters when LM Studio is also running, because the hub tries LM
Studio first. `llm.ollama_num_ctx` is the context length Nerva asks Ollama for, for every Ollama model; without it
Ollama picks one itself (4,096 tokens on the computer used for the check), which is too short for the tool definitions. To go
back, run `config unset` for the same three names and restart.

Howard is separate: he has his own setting, `llm.howard_model`, which names a model in Ollama. To give Howard
this model:

```powershell
& $py -m agents.cli config set llm.howard_model jarvis-agentic:latest
```

The same setting is on the hub's `/admin` page, under the LLM settings, as a list of the models Ollama has on
this computer. A choice made on that page works from the next message. The shipped value is
`howard-lora-qwen-14b`, the name for a model trained on Howard's own data. When Ollama does not have the
chosen model, Howard answers with another local model, your default one when it is available, and the
HUD or Telegram shows a note under the reply that names both. Howard never uses a cloud model, so the setting refuses the
name of an Ollama cloud model. With no local model at all he does not answer.

### 6. Verify

```powershell
ollama run jarvis-agentic "Route: 'remind me to call mom at 6pm' - which tool?"
ollama ps
```

`ollama ps` must list `jarvis-agentic:latest`, with `100% GPU` under PROCESSOR. Then ask for the same thing
in the HUD, confirm that the right tool ran, and check that the last line of the agent's learning log says
`"success": true`:

```powershell
Get-Content -Encoding utf8 -Tail 1 "$dataRoot\learning\jarvis.jsonl"
```

Compare it with the untrained `qwen3:0.6b` on the same requests before you keep it. Mark
**H12.14 ✅** in `BACKLOG.md` with the run's numbers.

---

## H13.3 — Speculative decoding

Output is **identical** to the target model — this is a throughput/latency win,
not a behavior change, so there is **no application code to touch**. You enable
it in the local inference server and point Nerva's local model server at that
address.

### Memory limits

The target, the draft and the context of both must fit in the memory of the graphics card. With a context of
16,384 tokens, computed from the published file sizes and model shapes (not measured):

| Target | Target file | Draft (Qwen3-0.6B Q8_0) | Context of both | Total | On a 24 GB card |
|---|---|---|---|---|---|
| Qwen3-14B Q4_K_M | 9.0 GB | 0.6 GB | 4.6 GB | 14.2 GB | fits |
| Qwen3-32B Q4_K_M | 19.8 GB | 0.6 GB | 6.2 GB | 26.6 GB | does not fit |

Unquantized, Qwen3-32B is 65.5 GB. Pick a draft model from the **same tokenizer family** as the target (a
Qwen3 draft for a Qwen3 target).

### Option A — llama.cpp

`winget install llama.cpp` installs it. The server downloads both models the first time. `--draft-max` and
`--draft-min` were removed from llama.cpp; these are
[their replacements](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md).

```powershell
llama-server -hf Qwen/Qwen3-14B-GGUF:Q4_K_M -hfd Qwen/Qwen3-0.6B-GGUF:Q8_0 `
  --spec-type draft-simple --spec-draft-n-max 16 --spec-draft-n-min 4 `
  -c 16384 -ngl all -ngld all --alias qwen3-14b --port 8001
```

### Option B — vLLM, inside WSL

vLLM [does not run on Windows itself](https://github.com/vllm-project/vllm/blob/main/docs/getting_started/installation/gpu.md);
it needs the Windows Subsystem for Linux. Install that once, restart Windows if it asks, and create the
Linux user it asks for:

```powershell
wsl --install -d Ubuntu
```

Then install vLLM, write its settings to a file (a file avoids quoting JSON in PowerShell) and start it:

```powershell
wsl -d Ubuntu -u root --exec apt-get update
wsl -d Ubuntu -u root --exec apt-get install -y python3-venv
wsl -d Ubuntu --cd "~" --exec python3 -m venv vllm
wsl -d Ubuntu --cd "~" --exec ./vllm/bin/pip install vllm
@'
model: Qwen/Qwen3-14B-AWQ
port: 8001
max-model-len: 16384
enable-auto-tool-choice: true
tool-call-parser: hermes
speculative-config:
  model: Qwen/Qwen3-0.6B
  num_speculative_tokens: 5
  method: draft_model
'@ | wsl -d Ubuntu --cd "~" --exec tee nerva-vllm.yaml
wsl -d Ubuntu --cd "~" --exec ./vllm/bin/vllm serve --config nerva-vllm.yaml
```

Here the target takes 10.0 GB and the draft 1.5 GB; vLLM reserves most of the rest of the card for the
context, so stop other local models first. The two tool lines let Nerva's agents
[call tools](https://github.com/vllm-project/vllm/blob/main/docs/features/tool_calling.md) through vLLM.

### Option C — LM Studio (`lms.exe` CLI speculative decoding & vision)
LM Studio's CLI (`~/.lmstudio/bin/lms.exe` on Windows, `~/.lmstudio/bin/lms` on macOS/Linux)
supports both **Draft Simple** (`--speculative-draft-simple --speculative-draft-model`) and
**Multi-Token Prediction** (`--speculative-draft-mtp`) directly at load time over
`http://127.0.0.1:1234/v1`:
```powershell
# Draft-model speculative decoding on GPU (same tokenizer family; keep draft <= 0.2x target size)
& "$env:USERPROFILE\.lmstudio\bin\lms.exe" server start
& "$env:USERPROFILE\.lmstudio\bin\lms.exe" load google/gemma-4-31b-qat `
  --gpu max -c 16384 `
  --speculative-draft-simple `
  --speculative-draft-model google/gemma-4-e4b `
  --speculative-draft-max-tokens 6 --speculative-draft-min-tokens 2 `
  --identifier nerva-spec -y

# Native MTP speculative decoding on Qwen 3.5 / 3.8 models
& "$env:USERPROFILE\.lmstudio\bin\lms.exe" load qwen/qwen3.8-27b `
  --gpu max -c 16384 --speculative-draft-mtp --speculative-draft-max-tokens 4 -y
```
For vision, load a `vlm`-type model in LM Studio, and in the window that starts the hub set:

```powershell
$env:NERVA_VLM_BACKEND = "lmstudio"
$env:NERVA_VLM_MODEL = "qwen2.5-vl-7b"   # the exact loaded model id - never guessed
```

### Host validation record (2026-11-30, RTX 5090 Laptop 24 GB + Core Ultra 9 275HX)
- **Greedy output-identity check (`temperature=0`, `seed=42`):** Verified on `lms.exe` with
  `google/gemma-4-12b-qat` (`--no-speculative-draft-mtp`) vs `--speculative-draft-simple
  --speculative-draft-model google/gemma-4-e4b`: **`366 / 366` generated characters matched
  100% byte-for-byte** across deterministic runs.
- **Sizing & placement diagnostic:** Running `12B` target + `7.5B` draft (`0.62×` parameter
  ratio) on CPU (`--gpu off`, while `andrei-twin:latest` 27B held `22,979 MiB` of RTX 5090 VRAM)
  yielded **`0.83×`** (`3.59 tok/s` vs `4.31 tok/s` baseline) due to DDR5 bandwidth contention.
  Only enable speculative draft models when **both** target and draft fit in GPU VRAM (`--gpu max`)
  and the draft is `<= 0.2×` the target size (e.g. `4B` draft -> `27B/31B` target) or native MTP.

### Point Nerva at it

Nerva speaks to these servers as it speaks to LM Studio. One local model server answers all agents except
Howard, so this address replaces LM Studio for all of them, not only for the deep tier. In the window that starts the hub:

```powershell
$env:NERVA_LM_STUDIO_URL = "http://localhost:8001"   # without /v1; leave this out for Option C
$env:NERVA_DEEP_MODEL = "qwen3-14b"                  # the id the server lists; for vLLM: Qwen/Qwen3-14B-AWQ
.\START.bat
```

`llm.backend_type` must be `auto` or `lm-studio`. If you set it to `ollama` for H12.14, run
`.\.venv\Scripts\python.exe -m agents.cli config set llm.backend_type auto`.

### Verify (the key acceptance check)

Start the server **with** the draft model and run this:

```powershell
$model = "qwen3-14b"
$server = "http://localhost:8001"
.\.venv\Scripts\python.exe scripts\bench_local_model.py --model $model --url $server --compare
```

It asks one question at temperature 0 (one answer that is not counted, then three that are) and waits. Then stop
the server, start it **without** the draft model and press Enter. It asks the same question again and prints JSON.

- **Option A, llama.cpp:** the block fits as it is. Without the draft: leave out `-hfd`, the `--spec-` options
  and `-ngld`.
- **Option B, vLLM:** set `$model = "Qwen/Qwen3-14B-AWQ"`. Without the draft: take `speculative-config:` and the
  three lines under it out of `nerva-vllm.yaml`.
- **Option C, LM Studio:** set `$model = "nerva-spec"` and `$server = "http://localhost:1234"`. Without the draft:
  `lms unload --all`, then the same `load` command with `--no-speculative-draft-mtp` in place of the
  `--speculative-draft-` options.

If the card holds both loads, run both and add `--compare-url` with the address of the one without the draft; on one
server, write its name after `--compare`. Every address must be on this computer.

1. **Output identity** — `identical` must be `true`: all six counted answers, thoughts included, are the same
   text. `same_characters` says how far the first answers of the two loads agree. If `same_text_every_time` is `false`
   for a load, that load answers one question in different ways, and the check says nothing about the draft model.
2. **Speedup** — `speed_ratio` is the speed with the draft model divided by the speed without it. Expect
   **1.5–2.5×** on interactive (low-batch) loads. The speed is the tokens of an answer divided by the time
   from sending the question to the end of the answer. If throughput *drops*, the draft acceptance
   rate is too low → try a smaller/closer draft or fewer speculative tokens. `draft_tokens` shows
   how many were proposed and accepted, when the server reports it.
3. **`verdict`** says whether it helps. It says so only when the text is the same, the ratio is at least 1.05 and
   the slowest answer with the draft model was faster than the fastest one without it.

`gpu` shows how much of each load was on the card, as far as the server says. For LM Studio add
the layers that its load settings show, for example `--gpu-layers 48/48`.

Mark **H13.3 ✅** once output-identity holds and you see the speedup.

---

## H22.4 — Ollama concurrency & keep-warm (server-side tuning)

> These are **Ollama server** environment variables. Ollama reads them when it
> starts; Nerva does not, because it connects to Ollama and does not
> launch it. Pair with the startup warm-up Nerva already does (`NERVA_LLM_WARMUP`,
> BACKLOG H22.2). **Validate on the GPU box** — effects can't be measured in CI.

On Windows, Ollama [takes them from the variables of your user account](https://docs.ollama.com/faq):

```powershell
[Environment]::SetEnvironmentVariable("OLLAMA_NUM_PARALLEL", "2", "User")       # requests served at once by one model; default 1
[Environment]::SetEnvironmentVariable("OLLAMA_KEEP_ALIVE", "-1", "User")        # keep the model loaded; default 5 minutes
[Environment]::SetEnvironmentVariable("OLLAMA_FLASH_ATTENTION", "1", "User")    # needed for the next line
[Environment]::SetEnvironmentVariable("OLLAMA_KV_CACHE_TYPE", "q8_0", "User")   # about half the context memory of f16
```

Then quit Ollama from its icon in the taskbar and start it again from the Start menu. To undo a setting, set it
to `$null` in the same way and restart Ollama.

### Memory limits

`OLLAMA_NUM_PARALLEL` multiplies the context memory, not the weights. For Qwen3-14B with 16,384 tokens the
context is 2.7 GB for one request, 5.4 GB for two and 10.7 GB for four at `f16`, about half of that at `q8_0`, on
top of 9.0 GB of weights (computed, not measured). With `OLLAMA_KEEP_ALIVE` at `-1` the model keeps that memory until
you run `ollama stop <model>`, so stop it before training or before loading a large model elsewhere.

### Verify

1. **Concurrency** — with `OLLAMA_NUM_PARALLEL` at `1` two requests wait for each other; with `2` they
   overlap, and the pair takes clearly less than twice as long as one:

   ```powershell
   $model = "qwen3:0.6b"
   ollama pull $model
   .\.venv\Scripts\python.exe scripts\bench_local_model.py --model $model --overlap
   ```

   `overlap` must be `true`: in each of three rounds the second answer had begun well before the first one ended.
   `time_ratio` is the time of two requests together divided by the time of one.
2. **Warm start** — `ollama ps` must show `Forever` under UNTIL, and the first
   turn after boot should skip the cold load.
3. **Flash-attn / KV quant** — confirm no quality regression or crashes on your
   specific model (known crash reports on some architectures — keep an allowlist).

Mark **H22.4 ✅** once concurrent requests overlap and the model stays warm.

---

## Notes
- Both items are **$0 incremental COGS** — they run on local hardware you already
  provision for the strict-local tier (H13.1/H13.4).
- Neither runs in CI (no GPU runner); that's expected and why they sit at the
  `194/196` line. Everything upstream of them (the SFT pipeline, the router
  tiers, the OpenAI/VLM backends) is built and offline-tested.
- After either lands, bump the `BACKLOG.md` "Status General" tables and the
  scope-1.0 total accordingly.
