# How long diagnostics take after a file write

Written by `python scripts/bench_lsp_diagnostics.py`; do not edit by hand. Every number is a whole
`file_write` in milliseconds, with the check before the write, the write and the check after it. Each write
plants one new unknown name, and only a write whose report names it is timed.

Taken 2026-12-24 13:42 UTC on Linux x86_64, 4 processors, load 11.4 before and 10.2 after, Python 3.12.3, Node v22.24.0, sandbox `bwrap`.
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
| pyright | small.py | cold start | 5 | 524 | 651, 616, 524 | none |
| pyright | small.py | first | 5 | 2160 | 2623, 2620, 2160 | none |
| pyright | small.py | repeated | 25 | 823 | 1043, 980, 940 | none |
| pyright | large.py | cold start | 5 | 413 | 768, 517, 413 | none |
| pyright | large.py | first | 5 | 6532 | 8790, 8450, 6532 | none |
| pyright | large.py | repeated | 25 | 3503 | 6567, 5299, 4182 | none |
| pylsp | small.py | cold start | 5 | 841 | 894, 892, 841 | mistake not reported 30 |
| pylsp | small.py | first | 0 | - | - | mistake not reported 30 |
| pylsp | small.py | repeated | 0 | - | - | mistake not reported 30 |
| pylsp | large.py | cold start | 5 | 577 | 614, 608, 577 | mistake not reported 30 |
| pylsp | large.py | first | 0 | - | - | mistake not reported 30 |
| pylsp | large.py | repeated | 0 | - | - | mistake not reported 30 |
| typescript | small.ts | cold start | 5 | 176 | 197, 185, 176 | none |
| typescript | small.ts | first | 5 | 3009 | 4055, 3594, 3009 | none |
| typescript | small.ts | repeated | 25 | 849 | 907, 906, 869 | none |
| typescript | large.ts | cold start | 5 | 206 | 304, 241, 206 | none |
| typescript | large.ts | first | 5 | 3689 | 4426, 4386, 3689 | none |
| typescript | large.ts | repeated | 25 | 1413 | 2041, 2006, 1909 | none |
| no server | small.py | first | 5 | 34 | 47, 42, 34 | none |
| no server | small.py | repeated | 25 | 22 | 37, 31, 30 | none |
| no server | large.py | first | 5 | 51 | 69, 68, 51 | none |
| no server | large.py | repeated | 25 | 36 | 50, 49, 49 | none |
| no server | small.ts | first | 5 | 30 | 51, 30, 30 | none |
| no server | small.ts | repeated | 25 | 19 | 27, 25, 23 | none |
| no server | large.ts | first | 5 | 41 | 74, 47, 41 | none |
| no server | large.ts | repeated | 25 | 29 | 65, 40, 35 | none |

"Not timed" counts, for the server and file, the writes whose report was missing or wrong. `mistake not reported`: the server answered, and its answer did not name the planted mistake.

## The fixed files

| File | Lines | Bytes | SHA-256 |
| --- | --- | --- | --- |
| small.py | 30 | 852 | `13ae2987387bbde8` |
| large.py | 1218 | 41136 | `652a69173fee016f` |
| small.ts | 23 | 699 | `f5184d12c0bd07b1` |
| large.ts | 1310 | 41676 | `b166b441cffe1a9b` |

## Is a faster engine worth proposing?

Not decided: the numbers are past the limits, but the machine had more work than processors (load 11.4 on 4), which makes every one of them longer. Measure again on a quiet machine first. Past the limits here: pyright on large.py: first write with its cold start 6946 ms, limit 5000 ms; pyright on large.py: repeated write 3503 ms, limit 2000 ms.

The limits are 5 s for the first write with its cold start and 2 s for a repeated one, medians, without Nerva's own fixed wait. They are a working rule of this benchmark, not a decision of the owner.

Needed first: The owner's approval of the new dependency. This benchmark approves none.
