---
summary: Put work on cards, let agents do it next to each other after your yes, and check what they hand in.
pages: /v2/projects, /v2/console/decision-inbox
commands: nerva kanban create, nerva kanban list, nerva kanban show, nerva kanban dispatch, nerva kanban schedule, nerva kanban swarm, nerva kanban complete, nerva kanban request-changes, nerva kanban reclaim, nerva kanban diagnostics, nerva kanban boards
settings: llm.kanban, llm.kanban_dispatch, llm.tool_loop_enabled, llm.kanban_max_workers, llm.kanban_max_workers_per_agent, llm.kanban_failure_limit, llm.kanban_planning_daily, llm.kanban_auto_subscribe
tests: tests/test_h167_kanban_board_journey.py, tests/test_hermes_kanban_parallel.py, tests/test_h468_kanban_review_claims.py, tests/test_h467_kanban_reclaim_breaker.py, tests/test_h469_kanban_triage.py, tests/test_h470_kanban_swarm.py, tests/test_h685_board_move.py, tests/test_h466_kanban_across_restarts.py
---
# The board

A card holds one piece of work: what to do, who does it, and what came out. You move cards by hand, or let agents take them.

## What it does

- **Gives each card a place**: an idea in **Triage**, then **Todo**, **Ready**, **Running**, **Review** and **Done**. **Blocked** means that it waits for you. A card can wait for another one.
- **Lets an agent do a card.** You name the agent and move the card to **Ready**. Nerva asks you for each start and shows the text that the agent will get.
- **Works on several cards at once**, two as shipped, one for each agent. With **New swarm**, up to eight agents work on one goal, another one checks them, and one writes the answer.
- **Lets you check the result.** An agent can finish a card by itself, or hand it in. Then the card waits in **Review**, where you press **Accept as done** or **Request changes**. With **Goal mode** the agent cannot finish it alone: a judge, a model on this computer, compares the result with the card first.
- **Plans an idea.** For a card in **Triage**, **Specify** writes a clearer text and **Decompose** splits it into two to five cards.
- **Starts later.** A card can be parked until a date.
- **Keeps limits.** A start has 30 minutes unless the card says otherwise. After two failures in a row a card stops and waits for you.
- **Keeps boards apart.** Each board has its own cards and files. You can pause one, or move it to another computer.
- **Tells you how a card goes on**, if you ask for it: type `/kanban notify-subscribe CARD` in a chat, or press **Subscribe channel** on the card for [Telegram](telegram.md).

## Example

Switch on the board, its workers and the tools of the model. Nerva follows within half a minute:

```bash
nerva config set llm.kanban true
nerva config set llm.kanban_dispatch true
nerva config set llm.tool_loop_enabled true
```

Make a card for one agent. In the app, this is **New task** under **Work → Projects**:

```bash
nerva kanban create "Compare two routers for a flat of 90 m2" --assignee jarvis
nerva kanban list
```

Within a minute the start waits under **Work → Decisions**. **Request dispatch**, or `nerva kanban dispatch`, asks at once. After your yes the agent works, and the card shows the result. `CARD` is the number that `list` shows, such as `t_f004ca09`:

```bash
nerva kanban show CARD
```

```
Task t_f004ca09: Compare two routers for a flat of 90 m2
  status:    done
  assignee:  jarvis

Latest summary:
Router A, for its range
```

Three more: park a card, send one back that is in **Review**, and give one goal to several agents. The names are those of [the agents](agents.md):

```bash
nerva kanban schedule CARD --at "tomorrow at 9"
nerva kanban request-changes CARD "Say what each one costs"
nerva kanban swarm "Compare two routers" --worker "vision:Read about router A" --worker "veronica:Read about router B" --verifier athena --synthesizer jarvis
```

All of it works in your own chat too, with `/kanban` in place of `nerva kanban`.

## Limits

- As shipped the board is off, and so are its workers. The page says which of the three switches is missing. With **Approval mode** on **Off**, no agent starts a card.
- An agent has no more rights on a card than in a chat. A command or a change to a file asks you once more.
- A small model may answer in words without marking its card as finished. That counts as a failed start, and the card says only `ValueError`. Use a model that is good with tools.
- There is no limit in money for one card. If you set a daily limit for cloud models, it covers cards too: see [What it used](usage.md).
- **Specify**, **Decompose** and the judge need a model on this computer. All planning together may ask it 40 times a day. The judge reads words; it opens no file and can be wrong.
- Parking a card until a date does not approve it. The start still waits for your yes.
- When you stop a worker, what it already did stays done. The card is then blocked until you release it.
- On another computer a moved board starts nothing by itself: cards that could run are blocked until you release them.
- One person uses a board. Agents share it, other people do not.

## More

- [Cards, step by step](../USER_GUIDE.md#plan-a-task-and-review-the-result): planning, swarms, the judge, stuck cards, moving a board
- [Tasks and approvals](tasks-and-approvals.md)
- [Automations](automations.md), for work that comes back
- [The agents](agents.md)
