# Hardware benchmarks — what runs decently, honestly (FB4)

> **Purpose.** Calibrate tester expectations with *measured* local-model throughput per VRAM
> tier, instead of vibes. A recurring alpha question is *"local-only on 8GB — is it actually
> usable?"* This page answers it with numbers, not adjectives.
>
> **Status: partially measured on reference 24 GB+ / CPU host (2026-11-30); skeleton awaiting measured runs on 8–16 GB discrete GPU tiers.**
> Measured numbers below were captured on Windows 11 (`26200`), Intel Core Ultra 9 275HX, 192 GB DDR5 RAM,
> and NVIDIA GeForce RTX 5090 Laptop GPU (`24,463 MiB` VRAM, driver `621.40`). Lower-VRAM discrete GPU
> rows (`8 GB`, `12 GB`, `16 GB`) remain `— to measure —` until run on physical cards of those tiers.
> The qualitative picker lives in the README Hardware table; this is the quantitative companion.

## How to measure (reproducible)

Load the model in LM Studio/Ollama, then run one deterministic chat turn and read the reported
tokens/sec (or use `scripts/install_smoke.py` for a boot+turn baseline). Record: model + quant,
context length, first-token latency, steady tokens/sec, and whether the deep-think slot was on.
Keep the prompt fixed across tiers so the numbers compare.

## Local model throughput by VRAM

| VRAM tier | Model (quant) | First-token | Tokens/sec | Deep slot | Verdict |
|-----------|---------------|:-----------:|:----------:|:---------:|---------|
| **8 GB** (3060 / laptop) | `qwen2.5:7b` Q4 | — to measure — | — | off | — |
| **8 GB** | `llama3.1:8b` Q4 | — to measure — | — | off | — |
| **12 GB** (3080) | `qwen2.5:14b` Q4 | — to measure — | — | off | — |
| **16 GB** (4080 / 4070 Ti S) | `gemma2:27b` Q4 | — to measure — | — | one slot | — |
| **24 GB** (RTX 5090 Laptop 24 GB) | `andrei-twin:latest` (27B Q4, `num_ctx=32768`) | **237 ms** p50 (187 ms warm) | **74.4 tok/s** (`think=on`) / **44.3 tok/s** (`think=off`) | on | reference — instant interactive |
| **CPU-only** (Ultra 9 275HX, `--gpu off`) | `nemotron-3-nano-4b` (4.0B, `ctx=4096`) | **5.61 s** p50 (6.53 s p95) | **7.9 tok/s** p50 (8.1 tok/s p95) | off | works, usable fallback |

## Local host subsystem baselines (measured 2026-11-30, RTX 5090 + Ultra 9 275HX)

| Subsystem | Workload | p50 | p95 |
|-----------|----------|:---:|:---:|
| SQLite WAL durability | single-row `INSERT` + `COMMIT` (100 ops) | **1.17 ms** | **1.47 ms** |
| SQLite FTS5 search | `MATCH` top-10 lookup (100 queries) | **0.03 ms** | **0.04 ms** |
| Second Brain Vault FTS5 | private-DACL index build across **649 Markdown notes** | **92.8 ms** | **106.7 ms** |
| Second Brain BM25 query | ranked retrieval (`limit=20`) across 649 notes | **11.1 ms** | **11.2 ms** |
| Blender 5.3.0 MCP bridge | headless Zstd `.blend` library inventory (`--disable-autoexec`) | **2.31 s** | **2.56 s** |

## Local vs hybrid, per tier

| Tier | Local-only realistic use | When to enable hybrid (cloud opt-in, per-agent) |
|------|--------------------------|--------------------------------------------------|
| 8 GB | daily chat, brief, notes, single agent | heavy synthesis / long-context research → cloud-escalate the auto-policy agents |
| 12–16 GB | most cabinet agents, one model slot | deep-think + parallel agents on the biggest tasks |
| 24 GB+ | the full reference experience | rarely needed; cloud only for the very largest jobs |

> Hybrid keeps the **local-first, key-stays-local** contract (see [`SECURITY.md`](../SECURITY.md)):
> cloud is opt-in per agent, and the `%-local` metric on the HUD reports the real split.

## Related

- README **Hardware** — the qualitative "what model should I run?" picker.
- [`docs/COMPATIBILITY.md`](COMPATIBILITY.md) — platform / provider / usage-profile matrix.
- `docs/METRICS.md` — the `%-local` north-star metric this feeds.
