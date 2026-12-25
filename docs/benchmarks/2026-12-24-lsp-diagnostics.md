# How long diagnostics take after a file write

Written by `python scripts/bench_lsp_diagnostics.py`; do not edit by hand. Every number is a whole
`file_write` in milliseconds, with the check before the write, the write and the check after it. Each write
plants one new unknown name, and only a write whose report names it is timed.

Taken 2026-12-24 14:08 UTC on Linux x86_64, 4 processors, load 9.0 before and 11.4 after, Python 3.12.3, Node v22.24.0, sandbox `bwrap`.
5 fresh workspaces per file, 5 repeated writes in each.

## Servers

| Server | Result | Versions | As Nerva pins them |
| --- | --- | --- | --- |
| pyright | measured | pyright 1.1.389 | yes |
| pylsp | failed | python-lsp-server 1.12.0 | yes |
| typescript | measured | typescript-language-server 4.3.3, typescript 5.6.3 | yes |

## Times

| Server | File | What | Runs | Median | Slowest three | Not timed |
| --- | --- | --- | --- | --- | --- | --- |
| pyright | small.py | cold start | 5 | 398 | 570, 566, 398 | none |
| pyright | small.py | first | 5 | 1657 | 1960, 1872, 1657 | none |
| pyright | small.py | repeated | 25 | 754 | 950, 904, 901 | none |
| pyright | large.py | cold start | 5 | 431 | 637, 523, 431 | none |
| pyright | large.py | first | 5 | 5869 | 8498, 6020, 5869 | none |
| pyright | large.py | repeated | 25 | 3047 | 4511, 3901, 3880 | none |
| pylsp | small.py | cold start | 5 | 633 | 1106, 984, 633 | mistake not reported 30 |
| pylsp | small.py | first | 0 | - | - | mistake not reported 30 |
| pylsp | small.py | repeated | 0 | - | - | mistake not reported 30 |
| pylsp | large.py | cold start | 5 | 624 | 660, 655, 624 | mistake not reported 30 |
| pylsp | large.py | first | 0 | - | - | mistake not reported 30 |
| pylsp | large.py | repeated | 0 | - | - | mistake not reported 30 |
| typescript | small.ts | cold start | 5 | 206 | 242, 241, 206 | none |
| typescript | small.ts | first | 5 | 3103 | 6822, 4076, 3103 | none |
| typescript | small.ts | repeated | 25 | 1049 | 1960, 1913, 1810 | none |
| typescript | large.ts | cold start | 5 | 180 | 285, 230, 180 | none |
| typescript | large.ts | first | 5 | 3663 | 4075, 3692, 3663 | none |
| typescript | large.ts | repeated | 25 | 1697 | 2574, 2486, 2352 | none |
| no server | small.py | first | 5 | 173 | 312, 252, 173 | none |
| no server | small.py | repeated | 25 | 68 | 683, 298, 279 | none |
| no server | large.py | first | 5 | 156 | 805, 694, 156 | none |
| no server | large.py | repeated | 25 | 110 | 710, 586, 415 | none |
| no server | small.ts | first | 5 | 63 | 467, 68, 63 | none |
| no server | small.ts | repeated | 25 | 47 | 386, 232, 226 | none |
| no server | large.ts | first | 5 | 127 | 157, 131, 127 | none |
| no server | large.ts | repeated | 25 | 85 | 213, 170, 147 | none |

"Not timed" counts, for the server and file, the writes whose report was missing or wrong. `mistake not reported`: the server answered, and its answer did not name the planted mistake.

## The fixed files

| File | Lines | Bytes | SHA-256 |
| --- | --- | --- | --- |
| small.py | 30 | 852 | `13ae2987387bbde8` |
| large.py | 1218 | 41136 | `652a69173fee016f` |
| small.ts | 23 | 699 | `f5184d12c0bd07b1` |
| large.ts | 1310 | 41676 | `b166b441cffe1a9b` |

## Is a faster engine worth proposing?

Not decided: the numbers are past the limits, but the machine had more work than processors (load 9.0 on 4), which makes every one of them longer. Measure again on a quiet machine first. Past the limits here: pyright on large.py: first write with its cold start 6301 ms, limit 5000 ms; pyright on large.py: repeated write 3047 ms, limit 2000 ms.

The limits are 5 s for the first write with its cold start and 2 s for a repeated one, medians, without Nerva's own fixed wait. They are a working rule of this benchmark, not a decision of the owner.

Needed first: The owner's approval of the new dependency. This benchmark approves none.
