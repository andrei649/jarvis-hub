# small-manual-2 · more faults that the second readers of the manual met while they tried the program

Each point below was seen by a second reader of the pages in docs/manual/. Newer slices may have repaired some since (small-manual-control has the neighbours of most of these: look at what it landed first). For each one: check on today's code whether it still holds, with a test or a command. If it does, repair it with a test that fails first. If it does not, say what repaired it. If a repair needs the owner or a decision, or costs more than it is worth, say so in one sentence. The acceptance is: every point has one of these three answers, and what is repaired is proved. When a sentence of docs/manual/ becomes untrue, change it in the same commit. Line numbers are those of the day the fault was seen.

## Setting NERVA_AUDIT_KEY on an installation that has run with mediation breaks every new request

agents/core/autonomy/mediation_preflight.py:154 and agents/core/autonomy/queue.py:1197: on an install that already ran with NERVA_TASK_MEDIATION=enforce, setting NERVA_AUDIT_KEY makes every new request fail with 'mediation chain head is invalid'. The chat only says enqueue_failed. After the key was taken out again it still failed, and the audit chain read 'broken at entry 37'. A key that is added later has to begin a new, keyed part of the chain that names where the old part ended; a chain that somebody changed must still be found broken. What cannot go on says what to do, in the chat too. Do this one first.

## A request approved while the mode is Ask or Off is called accepted and then fails

A terminal, checkpoint or browser request that is approved under Ask or Off is marked accepted and fails at the next round ('not run: the approval mode is ask ...'). `nerva approvals accept`, the Decisions page and the chat print only that it was accepted. Say at the moment of the yes that nothing will run in this mode and what to change, before the decision is taken; do not run anything that the mode forbids.

## `/rollback` answers with raw JSON in the chat

agents/core/checkpoint_commands.py: '/rollback', '/rollback diff ID' and '/rollback ID'. Answer in words, with the files and what will change.

## 'Stop all agents' leaves background programs running

agents/core/environments/processes.py:468: the kill switch of the app does not end background programs, only the other emergency stop does. Outside agents and sub-agents do end with both (docs/OUTSIDE_AGENTS.md). Whoever presses 'Stop all agents' expects every program an agent started to end: let it end them, or let the button say which ones go on and how to end them.

## The board names no reason when a model ends without finishing its card

agents/core/kanban/dispatcher.py:1210: `nerva kanban show` gives only 'ValueError', not 'worker returned without a terminal board transition'. Say it in words that a person understands, with what to do.

## Which settings of code need a restart is said in one guide only

docs/FLAGS.md is the only place that says a restart is needed for switching llm.execute_code on. Check what `nerva config set llm.execute_code true` prints today and correct it if it says something else.
