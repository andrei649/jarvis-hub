# Choose a cloud model and an order of fallback models

## Choose a model

`nerva model` lists the models the running hub can use: local ones, custom
endpoints, signed packages, and the built-in cloud providers that have a key on
the hub. Providers without a key are named on their own line.

```bash
nerva model            # list
nerva model --pick     # choose one
nerva model --find NAME                   # which providers serve a model
nerva model --try PROVIDER MODEL          # what choosing it would do; sends nothing
nerva model --try PROVIDER MODEL --send   # the same, with one real test message
nerva model --measure MODEL   # check a local model: context, memory, speed
```

`--try` names a cloud provider that has a key on the hub, such as `deepinfra`. It
says which agents' chats would use the model, at which host and with which key,
what would be asked before the choice, and what answers there now. Nothing is
chosen and running chats go on as before. `--send` sends one short fixed sentence
through that route, billed like any message, and says whether the saved key left
with it and what the provider answered. Where no chat could go, nothing is sent.
Your own endpoints, signed packages and the ChatGPT plan are checked after you
activate or choose them, with the test message on the Integrations page.

### Names instead of IDs

Every provider writes the same model another way. The hub has a list of the models
of its cloud providers, so you can use the name you know:

```bash
nerva model --find "opus 5.5"          # the model, and each provider's ID, limits and list price for it
nerva model --find openrouter:glm      # only at one provider
nerva model --try claude opus          # the newest released Opus, at Anthropic
nerva model --refresh-catalog          # read the public list at models.dev once
```

- An exact ID always means itself, and a model's own name means that model. A family's name
  ("opus", "glm") that is not also an ID there means its
  newest released model: not a preview, not one its maker retired, and not a special
  version such as "fast". Where Nerva sends only some of a provider's models (Gemini, xAI,
  OpenAI Responses) it means the newest of those, even a retired one. A name that fits
  several models is answered with their IDs.
- Providers have names too: `claude`, `kimi`, `glm`, `qwen`, `hf`. Each means one provider.
- A choice is always of one exact model. `--pick` shows the ID that a name means before
  you accept it. The Integrations page puts the ID in the field and waits for you to
  press the button again. `/model anthropic:opus` answers with the ID it chose.
- The settings `llm.compatible_model`, `llm.claude_model` and `llm.gemini_model`, the
  fallback rows and a job's own model take the exact ID.
- An ID the list does not have is sent as you typed it. Providers add models first. So is
  every ID for a provider you pointed at your own address (`OPENROUTER_BASE_URL`).
- One exception: an unknown ID that is a family's name, alone or with "-latest"
  ("qwen-max-latest"), is read as that family. If your account has a model of that very name,
  press "test" on the provider first: a model in the account's own list is always itself.
  Not every provider's check reads such a list; the setting `llm.compatible_model` takes
  the ID as it is.

The list comes with Nerva and works without a network. It is a copy of
[models.dev](https://models.dev) (MIT license) for the providers Nerva knows, and shows
its date. `--refresh-catalog`, or the button under **Find a model** on the Integrations page,
reads the public list once and sends nothing of yours. To have the hub do that once a day, turn
on `llm.model_catalog_refresh` (off as shipped, and off in safe mode):

```bash
nerva config set llm.model_catalog_refresh true
```

A chat message never waits for that read and never starts it. After a failed read the hub waits
six hours. A list that arrives damaged or without Nerva's providers is not used. A provider
that is missing there, has another address or lost most of its models keeps the rows it
had, with the day they were read. If this computer's clock is behind the date of the list that
came with Nerva, nothing is read and the message says so.

### Where a model's size and price come from

The hub uses the first of these that says something:

| | How much the model reads at once | Price of a call |
|---|---|---|
| 1 | what the server of the model reports, or the size you set | what you declared for your own endpoint; nothing on this machine |
| 2 | the model list, for the exact model at that provider | the model list or Nerva's own price table: the one that was read last |
| 3 | Nerva's table of model families | the other one of the two |
| 4 | 32,000 tokens | the price of the model's family, if Nerva knows one; else unknown |

Conversations, tool results and a job with its own model are cut to that size. Where a provider
limits the question more than the whole exchange, the smaller number counts, so `nerva model`
can show less than **Find a model**. A size taken from the list is never shown as measured.

`/context`, `/compress --preview` and the Context meter panel say how much the model reads at
once and where the number comes from. Rows 2 to 4 are marked **estimated**: the provider did not
report a limit. What happens then depends on **Compress long context** (Settings, Memory):

- On: older messages are compacted for that size. The hub also asks LM Studio or Ollama which
  context size the model is loaded with, at most once a minute (every five seconds while the model
  is not loaded, and at once after a refusal), and uses that number instead of an estimate. Ollama lists it only while the
  model is loaded, so the first message after a start can still go out with the estimate.
- Off: nothing is shortened, and no message asks the server (`/context` does). When a request passes
  60% of a size the provider did not report with the model, the reply carries a notice that names the
  size and where it comes from: once in a conversation, and again only if the model or that source changes.

If a provider refuses a request as too long, Nerva plans that model smaller for an hour: with the
limit the refusal names, or else with three quarters of what was sent, marked as an estimate. The
next message is then compacted, if compression is on. The refused message itself is not sent
again. A model that the server reports with another loaded size, or that reads a longer request,
ends this sooner, and so does a restart of the hub.

Some vendors ask more for the whole request once the question is long: Claude Haiku 5.5 costs five
times as much above 100,000 tokens. The list has these prices and where each starts. The daily
total and the cost line price every request by its own size, and `nerva model`, `/model` and
**Find a model** say the higher price beside the first one. Where Nerva knows that there is a higher
price but not how much, or has a price only from its own table, a long request has an unknown price,
never the lower one.

A price of 0 in the list means a plan or a trial, so Nerva treats it as unknown. Calls without a
known price are counted, and hold a [daily limit](DAILY_USE_P0.md#check-daily-cloud-spending) until the next day. A reply's
cost line carries the day its price was read, also for rows kept from an earlier list.

An old list stays in use, because the size of a model hardly ever changes and a dated price
says more than none. After 30 days, or when its date is in the future, `nerva model --find` and
**Find a model** say that it may be out of date. If the saved list is damaged, the one that came
with Nerva answers and both places say so.

A built-in provider also has a row marked `(type a model ID)`. Gemini, xAI and
OpenAI Responses accept only the listed models. The command shows the
destination host and the provider's data policy, and writes only after you type
`accept`. If the model is expensive, has no known price, or its vendor may train
on your prompts, the hub says so and asks a second time. The choice applies from
the next turn.

When the chosen provider has no key, a chat that goes to a cloud is answered by
Gemini if that has one. With DeepInfra, the ChatGPT plan or a provider this build
does not know, the message is refused instead.

Ramp Router (`router`) and Tencent TokenPlan (`tencent-tokenplan`) are off until you save
a key for them, and choosing one asks you to accept that its data handling and prices are
not verified. Ramp Router has other models for each account: after "test" on the
Integrations page the first of them are offered, with the efforts the account's list names.
Until that list was read, a message to it carries no reasoning effort.

Gemini and Claude each keep their own model setting. Every other built-in
provider uses the compatible route, which replaces an active custom endpoint or
signed package there. The ChatGPT plan is chosen in the HUD, where its account is
connected.

## See a reply that uses tools as it is written

With tools on (`llm.tool_loop_enabled`), a cloud model often says a few words, uses a
tool, and then answers. In the desktop chat, `nerva chat -i`, an editor and a Telegram
chat whose replies are written in place, you see those words while the model writes them.
Between two requests to the model there is an empty line. When the turn ends, the chat
keeps the answer alone, as before.

- This works for Claude and providers with Claude's interface, Gemini, OpenRouter and
  compatible servers (your own too), DeepInfra, OpenAI Responses, xAI and Ramp Router.
  With a model on LM Studio or Ollama, a reply that may use tools still appears whole.
- A tool runs only after its whole call has arrived, and the checks and approvals are the
  same. If the connection breaks in the middle of a call, nothing runs and the chat says so.
- When `security.guardrails_mode` is `REDACT` or `BLOCK`, a reply is read whole before
  any of it is shown, so it does not stream.
- OpenRouter, or a server with its interface (your own too), that refuses to stream a
  request with tools is asked again for the whole answer. Until the hub restarts or
  changes provider, it is then asked that way.

## Order the fallback models

The list holds up to four rows and is empty at first. After a rate limit, an
overload, a server error, a refused key, a failed connection or a model the
provider no longer has, the next row continues the same reply. So does the next row
after a model that answered with nothing: no word, no tool call, and not because the
output limit cut it off. Tools that already ran are not run again.

```bash
nerva config fallbacks list
nerva config fallbacks add anthropic claude-haiku-4-5 --accept-cloud
nerva config fallbacks add ollama http://localhost:11434 qwen3:8b
nerva config fallbacks move 2 1
nerva config fallbacks remove 1
nerva config fallbacks edit      # several changes, one confirmation
nerva config fallbacks clear
```

The desktop has the same list under Model Setup, Local conversation fallbacks.

### A model that failed rests

A model that failed is passed over for 30 seconds. If it fails again within 15 minutes
after its rest, the next rest is twice as long, up to 15 minutes. If the provider names
a wait itself, that wait is used, within the same limit. A refused key or account rests
every model of the provider.
During a rest the next message starts at the first model in the list that does not
rest, and the reply's notice names the model that answered, the one that rests, and
until when. So while a local model rests, a cloud row under it gets the messages.

A model that rests is still asked when no other model in the list can answer. An
answer ends the rest, and so does a reset of the provider's keys. The rest after a
refused key also ends when the hub reads its keys again, as it does when you add one.
Rests belong to the profile and survive a restart. `nerva config fallbacks list` and
the desktop show them; `nerva config fallbacks retry`, or **Ask them again now** on
the desktop, ends them all.

A provider that takes too long to answer is not asked twice for one message, but it
rests, so the next message does not wait for it. That also holds when the turn's own
time limit ends the wait first. A turn you stop yourself starts no rest.

With an empty list nothing rests, and the chosen model is asked every time.

### What is checked for each row

Each row is checked again when it is needed. A row is skipped, and the reply's
notice says why, when:

- the agent only uses local models, `JARVIS_STRICT_LOCAL` is on, the turn holds
  private memory, `llm.cloud_fallback` is `never`, or the saved model choices of the
  conversations cannot be read (cloud rows);
- the model is not approved for the agent, or a managed policy pins another one;
- the daily spend cap is reached (cloud rows);
- the provider has no key, refused its key earlier in the turn, or now answers
  from another host than the one you accepted;
- the turn uses tools and the model cannot;
- the conversation does not fit the model's context window. If the window is not
  known, Nerva assumes one for the model family. A reply limit you set is lowered
  to a quarter of a smaller window, and an automatic limit is taken from the
  fallback model's own window;
- a local model already ran a tool or wrote a draft in this turn (cloud rows);
- an earlier model already called tools in this turn, and the row is an xAI model
  or a Gemini 3 model behind a gateway such as OpenRouter. Those cannot continue
  another model's tool calls. Gemini 3 with its own key can.

A web chat sends a cloud fallback the current message, not the earlier turns. If
you allowed earlier turns for one cloud model, that permission does not carry
over to another. Every other channel, Telegram included, sends a cloud fallback
the same prompt the first model got, earlier turns included. A local fallback
gets the whole conversation. A fallback model that cannot read images from tool
results gets their text description.

When a specialist answers, or several agents do, one more model call joins the
answers into a single reply. That call uses the same list. A web chat joins
answers with local rows only, and a cloud row never joins an answer that a local
model wrote. When no model can join them, each answer is shown as it was given
and a notice says so.

Background jobs, scheduled reflection, kanban workers and sub-agents use the same
list, so a cloud row can turn a free local job into a paid one. A sub-agent that a
web chat starts uses local rows only.

Each request has its own row in the Network Monitor. The security audit log
records which provider and model answered, after which failures. In a turn, a
background job or a sub-agent, each model that answered or asked for a tool is
counted at its own price. A cloud model's rounds count toward the daily cap even
when a local model finishes the work, or when the work is stopped halfway. When a
provider reports no usage, the cost of its answer is estimated. A request that was
stopped before the provider sent its usage keeps the most it could cost set aside
against the daily cap ([how the cap counts](USER_GUIDE.md#what-cloud-models-cost-and-the-daily-limit)).

The list is not used when:

- the reply already started;
- the provider rejected the request itself (HTTP 400, 404 or 413), unless it says
  that it does not have the model;
- the provider took too long to answer, or dropped the connection without an
  answer. The request may still be running there, so it is not sent twice;
- a job or a caller pinned the model or chose a reasoning level;
- the message, the conversation or its channel has a model or a reasoning level of its
  own, set with `/model`, `/reasoning` or the channel settings;
- a managed policy pins the model that failed;
- the agent is Howard, which keeps its own local route;
- the opt-in `memory.context_compression` prepares the turn;
- the call is a helper task, such as naming a conversation. Those have their own
  lists, below.

A custom endpoint, a signed package or the ChatGPT plan cannot be a fallback row.

## Order the fallback models of a background task

Naming a conversation, rewording a memory search, reviewing a chat and the other
background tasks each have a list of their own, empty at first. It holds up to four
rows and is never mixed with the conversation's list, so you can put small, cheap
models here and strong ones there.

```bash
nerva config task-models                  # the tasks, and the model of each
nerva config fallbacks --task session_title add ollama http://localhost:11434 qwen3:1.7b
nerva config fallbacks --task session_title add anthropic claude-haiku-4-5 --accept-cloud
nerva config fallbacks --task session_title list
```

`--task` goes before the action, and every action above works with it. The desktop
has the same list under Model Setup, Task models, **If its model fails**. That page
adds models of the task's own local server; the terminal also takes a model of the other
local server.

### Give a task its own local server

A task runs on the local server that serves the chat until you name one for it. Under
Model Setup, Task models, choose **Server** and a model, or in the terminal:

```bash
nerva config task-models --edit           # asks for the task, the model and the server
nerva config set llm.auxiliary_models.review '{"provider": "ollama", "model": "qwen3:8b"}'
```

The review then stays on Ollama while the chat uses LM Studio, even if both have a model
of that name. The address is the one the hub has for that server and must be on this
computer. If the server does not answer, the task fails and nothing is sent to the other
one, unless a row of its list names it. The page shows what failed: the time, the
server, the model, the address and the reason.

The model chosen for the task is asked first, then the list. When you gave the task a
cloud provider on the Model Panel, the order is that provider, the list, then the
task's local model. The next model is asked only after a failure that produced
nothing, under the same rules as above. After a cloud request that may still be
running, only local models are asked. Failed models rest in the same way, in both kinds
of list.

Some tasks also have a time limit of their own: a few seconds to reword a memory search,
a minute to describe an agent or to look for facts in a message. When that limit ends the
wait, the task ends without an answer. The list does not move on and nothing rests: the
model may only be slow, and a rest would also take your conversation away from it. A
model that sends nothing of a summary for `memory.compression_summary_idle_seconds`
does rest.

Only three tasks can have a cloud row: `session_title`, `query_rewrite` and
`compression`. The others read whole conversations, identity files or code to run,
and a list that names a cloud for them is refused. A cloud row is used only when all
of this holds, judged for that row each time:

- every agent of the conversation may use a cloud, and the model is approved for it;
- the hub allows a cloud, today's cloud limit is not reached, and the turn is not a
  guest's and holds no private memory;
- you accepted the provider's data terms under Trust, if it asks for that;
- the provider still answers from the host you accepted;
- the text is what that task may send: your own message, or for a summary a
  conversation held on a channel. A summary of a web chat stays on this computer.

Otherwise the row is passed over. The desktop shows which model did the task last,
and what became of each one before it. A policy that fixes the task's model or
provider turns the list off, unless it fixes the list too.

Reading images and judging approvals have their own settings and no list here.
