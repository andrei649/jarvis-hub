---
summary: How many tokens Nerva used, what it cost, how much was answered on this computer, and a daily limit for paid models.
pages: /v2/console/usage, /v2/console/provider-quota, /v2/console/context-meter, /v2/console/sessions, /v2/chat
commands: nerva usage, nerva insights, nerva traces list, nerva traces export, nerva sessions stats, nerva config set
settings: llm.daily_cost_cap_usd, llm.cost_confirm_usd_per_mtok, observability.trace_export_enabled
variables: NERVA_BUDGET_MAX_TOKENS, NERVA_BUDGET_MAX_WALL_SECONDS
tests: tests/test_h220_usage.py, tests/test_h417_learning_insights.py, tests/test_daily_spend.py, tests/test_daily_spend_routing.py, tests/test_cost_measurement_and_cap.py, tests/test_h002_turn_usage.py, tests/test_h282_trace_export.py, frontend/src/test/daily-spend.test.tsx, frontend/src/panels/usage.test.tsx
---
# What it used, and what it cost

Nerva writes down each request to a model: which one, how many tokens went in and came out, and what they cost. A model on this computer costs nothing here.

## What it does

- **Shows one answer.** Under an answer, open **Tokens and cost**: the number of requests, tokens in and out, and the estimated price. The line above it says where the request went.
- **Shows one conversation.** `/usage` in a chat adds it up.
- **Shows a day, in dollars.** `nerva usage` has a line for each model at a provider. In the app it is **Settings → Models → Provider quota → Daily spend**, with **Requests to cloud providers**.
- **Shows a longer time.** **Home → Usage and cost** begins with **Insights** for up to a year: tokens and cost by model, the tools, the hours when you write, and for each agent how often it finished without an error and how long it took.
- **Shows what each turn cost.** `nerva traces list --by-cost` names the dearest turns of the last 14 days, with their agents and models, without what was said. You can also have them sent to an OpenTelemetry tool of your own; that is off as shipped.
- **Shows what was decided for a turn.** Under **Insights**, **Recent turns** has the last 50 since Nerva started: which agent and model answered, and how long each step took. There you can also erase the record of all turns.
- **Shows how much stayed here.** On the same page, **Where it ran** compares this computer and the providers, by tokens and by cost.
- **Keeps a daily limit.** Before a request leaves, Nerva sets aside the most that it can cost. If that does not fit any more, the request is not sent. An agent that may use a local model answers with that instead, and the app says so.
- **Asks before a dear model.** One whose answers cost 40 dollars or more for a million tokens has to be confirmed when you choose it.
- **Checks the bill at OpenRouter.** **Check with OpenRouter**, or `nerva usage --check`, compares its figure for today with that of Nerva.

## Example

Look at today, then set a limit of two dollars a day:

```bash
nerva usage
nerva config set llm.daily_cost_cap_usd 2
nerva usage
```

After one question to Claude Haiku through OpenRouter, the last `nerva usage` prints, among others:

```
openrouter anthropic/claude-haiku-4.5: $0.0020 (1 request, 1,000 tokens in, 200 out)
daily limit: $2.0000, today so far $0.0020
```

When the limit is used up, a question to a paid model that you chose by name is refused: "The daily cloud limit was reached. Check Provider Quota or wait for the next UTC day. Nothing was sent." To raise it, set a higher number; 0 means no limit.

For the last month, and for one conversation:

```bash
nerva insights --days 30
nerva chat -c "/usage"
```

`/usage` answers, for example, "This conversation: 2 model calls, 1,007 tokens in, 202 out, about $0.0020". It also names the calls that were stopped or failed, which nobody counted. In the app, **usage** at a conversation in **Work → Sessions** shows the same and how full the conversation is.

## Limits

- There is no limit as shipped. A key that you save can be used until the provider stops it.
- The amounts of a day, a UTC day, are estimates from the prices that Nerva knows, except at OpenRouter, which reports its own. They are not a bill. The figures of the other providers you compare yourself, under **Compare with**.
- With a limit set, a model without a known price is refused, and one request of that day without a known price stops all paid models until the next day. Take the limit away, or wait. A message that no model took, and an answer of a model on this computer, cost nothing and stop nothing.
- A small limit can refuse the first question, because Nerva sets aside the price of the longest possible answer. The last request of a day can end a little above the limit.
- Not counted: voices, pictures and videos made by a service, web search, other programs that use the same key, and your other Nerva profiles.
- One piece of work may use any number of tokens and take any time. `NERVA_BUDGET_MAX_TOKENS` and `NERVA_BUDGET_MAX_WALL_SECONDS` set a limit, but only for work that the Action Kernel supervises (`NERVA_ACTION_KERNEL=1`, off as shipped).
- **Insights** leaves out conversations that you deleted. The tests use stand-ins with known prices, so compare your first paid day with the page of your provider.

## More

- [What cloud models cost, and the daily limit](../USER_GUIDE.md#what-cloud-models-cost-and-the-daily-limit)
- [What you use Nerva for, in figures](../USER_GUIDE.md#what-you-use-nerva-for-in-figures)
- [What one turn did and cost, and traces for a tool of your own](../USER_GUIDE.md#what-you-use-nerva-for-in-figures)
- [What leaves this computer](local-and-cloud.md)
- [What fills the model's window](../SESSION_COMMANDS.md#context--what-fills-the-models-window)
