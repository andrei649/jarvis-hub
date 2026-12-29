# page-skins (backlog family HM-27, documentation page "skins")

## The check that must hold (this is the acceptance sentence)
Check a custom Nerva CLI skin changes visible colors and labels while preserving command behavior.

## What is true today (two readers checked the code)
A custom skin file is validated and can be selected, and skins change 'nerva skin render' and the older console program, but the normal terminal chat never reads the selected skin. H230 (light and dark legibility) and H420 (terminal displays) are open and close to this, but neither acceptance sentence asks that the selected skin be used there.

## What is missing (behaviour is missing)
Make 'nerva chat' use the selected skin for its prompt, speaker labels, tool lines and colours, with plain output when colour is off or output is redirected. Build it together with H230 and H420, which touch the same code. Test one custom skin file: the visible text and colours change while the requests sent, the answers and the exit codes stay the same.

## Where to start
agents/cli/repl.py; agents/core/skins.py; agents/cli/skins.py; tests/test_lot4_hermes_equivalents.py

## How to report it
Use `page-skins` as the requirement id. Say closed only when the whole check holds and a test shows it. Name the main test as `path::test_name`.
