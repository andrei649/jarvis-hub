---
summary: The sixteen agents of Nerva, how a message finds one, and how you change one, add your own, or give one its own model.
pages: /v2/agents, /v2/chat, /v2/console/agent-autonomy, /v2/console/sub-agents, /v2/console/prompts, /v2/console/templates, /v2/console/heartbeat, /v2/console/rooms
commands: nerva agents list, nerva agents create, nerva agents rename, nerva agents retire, nerva agents restore, nerva agents config, nerva inspect, nerva rooms discuss, nerva rooms show, nerva rooms stop
settings: llm.agent_overrides, llm.delegate_task, llm.tool_loop_enabled, autonomy.subagent_timeout_seconds, autonomy.subagent_model, autonomy.subagent_worktrees, autonomy.heartbeat_weather_news, autonomy.heartbeat_channels
variables: NERVA_PUBLIC_PROFILE, NERVA_DEEP_MODEL
tests: tests/test_h227_one_conversation.py, tests/test_agent_roster_routes.py, tests/test_h260_agent_overrides.py, tests/test_soul_edit_route.py, tests/test_agent_chat_routing.py, tests/test_agent_opinions.py, tests/test_subagents_h20_6.py, tests/test_h402_child_tree_terminal.py, tests/test_heartbeat_rounds.py, tests/test_heartbeat_delivery.py, frontend/src/test/agent-roster.test.tsx, frontend/src/test/soul-edit.test.tsx, frontend/src/test/seeded-corpora-honesty.test.tsx, frontend/src/test/agent-page-runs.test.tsx, tests/test_h244_agent_card.py, tests/test_h656_room_discussion.py
---
# The agents

An agent is a persona with a subject of its own: how it speaks, what it looks after, and which skills it knows. All of them use the same models and the same memory.

## What it does

- **Jarvis answers by default.** He takes what nobody else takes, and puts the answers together when several agents work on one question.
- **Fifteen others have a subject**: Friday (the news of the day), Pepper (your day and your papers), Jerome (leisure and music), Athena (advice from outside), Stark (business), Veronica (texts and messages), Vision (research), Steve (technology), Oracle (workflows), Ultron (security), Gecko (money), Hercules (fitness and food), Hephaestus (building and repairs), Frigga (family) and Howard (your own archive).
- **A message finds its agent by its words.** Written to Jarvis, "How did I sleep?" goes to Hercules. Begin with a name to choose: "Frigga, what is for dinner?" Jarvis still writes the final answer, so it stands under his name. To talk to an agent directly, pick it under **To** beside the message box. **Options → Compare agents** shows two answers side by side.
- **You can change each one.** On the page **Agents**, open an agent. **Edit persona** shows the text that it lives by. **Preview** counts the changed lines and checks them, **Apply** uses the text from the next message on. Every earlier text is kept under **Agents → Prompts**, where ⟲ brings one back.
- **You can add your own**, up to 32, empty or from a template: researcher, coder, analyst, assistant, ops. You can rename an agent, turn it off, or retire it. Nothing of a retired agent is deleted, and **Restore**, under **Show retired agents**, brings it back.
- **The page of an agent says how it runs**: under **Runtime** the model, the channel, the heartbeat and the model policy, then its last runs and its plugins. A fact that Nerva does not have is left out. What could not be read says so, with the reason.
- **One can have its own model**, everywhere or only in one place such as Telegram or scheduled jobs.
- **Helpers for one task.** **Agents → Sub-agents** starts a copy of an agent with one task and nothing of your conversation. You see what it does, and can **steer** or **stop** it.
- **Agents can discuss a topic among themselves.** Open a room on the page **Rooms**, write the topic, name two to eight agents and say how many turns and minutes they have at most. They speak in that order, and each reads what the others said. Nerva leads it, so you can close the page or restart Nerva and read the room later. It ends at the limit, when a whole round has nothing to add, or when you press **stop**.

## Example

Make an agent from a template and ask it something:

```bash
nerva agents create Gardener --template assistant
nerva chat --agent gardener "When do I plant tulips?"
```

The first line answers "created gardener  Gardener  (created from assistant, rev 1)". In the app the same is **Agents → + New agent**. Then open **Gardener**, press **Edit persona**, and write in your own words what it should know and how it should answer.

Give it a model of its own, look at what it can do, and put it away again:

```bash
nerva agents config gardener --model ollama:qwen3:8b
nerva inspect gardener
nerva inspect gardener --session "Tulips"
nerva agents retire gardener
nerva agents restore gardener
```

`config` prints a line for each place where the agent works, with its model and who set it. `inspect` shows the tools, skills, MCP servers and system prompt of the agent; with `--session` they are the ones the next message of that conversation would find, with how full its context is. In `nerva chat -i` type `/inspect`, in the app open **Settings → Inspector**. `retire` asks you to type the name first.

## Limits

- As shipped an agent answers from what it knows and from what Nerva puts beside your message. It cannot search the web or open a file by itself until you switch on `llm.tool_loop_enabled`, with a model that can call tools.
- Do not count on **Work → Heartbeats** yet. It lists rounds that twelve agents make at fixed hours, but Nerva can answer only the checks about the weather, the news, your calendar, your mail, your health, this computer and its security; the others say "not run". The page shows when each round runs next and what the last one said since Nerva started; **▶ now** runs one at once. The weather and the news stay off until you turn on `autonomy.heartbeat_weather_news`, and nothing is sent to you until you name a place in `autonomy.heartbeat_channels`, and never in your quiet hours: see [what a heartbeat found](../automations-operations.md#get-what-a-heartbeat-found). For a regular look at something else, make a job: see [Automations](automations.md).
- The choice by words knows English and Romanian, and only the words that are listed for each agent. Your own agents have no such words: write their name first, or choose them under **To**.
- Frigga, Ultron and Howard use only a model on this computer. Athena uses only a provider, so without a key she does not answer. A model that you give to an agent cannot change this. See [What leaves this computer](local-and-cloud.md).
- If Frigga, Hephaestus or Hercules answer only "Ollama does not have the model …", the file `.env` names a second model that you do not have. [Models](models.md) says what to change. The model under each agent on the page **Agents** is the one that a new conversation in the app would use now; a dash means that none can answer.
- The shipped personas speak of somebody else's work, house and projects. Read them and write your own into them. Howard knows only the messages that you give him.
- A persona changes how an agent speaks, not what it may do. The shared rules, your approvals and the emergency stop stand above it. A text that reads like an attempt to get around them is refused.
- Jarvis cannot be turned off or retired. With `NERVA_PUBLIC_PROFILE=1` Nerva starts with four agents only: Jarvis, Athena, Veronica and Vision.
- An agent does not start helpers by itself: that needs `llm.delegate_task` as well. At most three helpers work at once, each for five minutes, and a page that starts one waits until it is done.
- With `autonomy.subagent_worktrees` on, a helper changes a copy of the project on a branch of its own. A command that it asks for names that copy and branch on its card, and can write nothing else on this computer. It has no network. This needs Linux with `bubblewrap`; elsewhere such a helper has no terminal.

- A discussion uses only a model on this computer, so Athena cannot take part. What an agent says is content for the others and no order: an action that needs your approval is not taken without it. One turn that a restart cut off is left out, not repeated. **Off** as the approval mode, the kill switch and the emergency stop end a discussion. Everybody who can open Nerva reads the room; only you start or stop a discussion, or delete the room.

## More

- [Skills](skills.md): what an agent can be taught
- [Models](models.md): one model for all, or one for each
- [Give Howard your message history](../USER_GUIDE.md#give-howard-your-message-history)
- [Coding agents that are not Nerva's](../OUTSIDE_AGENTS.md)
