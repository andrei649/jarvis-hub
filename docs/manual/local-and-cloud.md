---
summary: When a message stays on this computer, when it goes to a provider, what goes with it, and where you see it afterwards.
pages: /v2/chat, /v2/console/network-monitor, /v2/console/usage, /v2/console/integrations, /v2/console/posture, /v2/trust
commands: nerva model, nerva config set, nerva config fallbacks, nerva usage
settings: llm.cloud_fallback, llm.chat_cloud_models, llm.hybrid_local_max, llm.bank_figures_cloud_ok, llm.daily_cost_cap_usd, security.website_blocklist
variables: NERVA_STRICT_LOCAL
tests: tests/test_chat_cloud_history.py, tests/test_h208_selected_model_proof.py, tests/test_no_telemetry_proof.py, tests/test_hybrid_router.py, tests/test_llm_egress_ledger.py, tests/test_h381_egress_ledger_persistence.py, frontend/src/test/chat-routing-policy.test.tsx, frontend/src/home/talk/cloud-history.test.tsx
---
# What leaves this computer

Without a key for a provider, every answer is written on this computer. With a key and a model chosen there, some messages go to that provider. This page says which, and how you decide.

## What it does

- **Stays here until you save a key.** Nerva has no servers of its own and reports nothing to anybody, unless you name a [collector for traces](../PRIVACY.md#no-telemetry-no-phone-home) yourself. Conversations, memory and settings are files on this computer.
- **Asks the model on this computer first**, for most agents. With a provider set up, it answers instead when no local model is running, or when a message is longer than 131,072 tokens, about 100,000 words. Nerva looks for local models when it starts and then every five minutes, and does not ask you when it changes over. It says so once in the conversation, with the setting that stops it.
- **Shows the rule before you send.** In the list under **To**, beside the name of each agent, stands **Local**, **Auto**, **Claude preferred** or **Cloud only**. Jarvis says **Orchestrated**, and works like **Auto**. Vision and Steve prefer Claude, and take another provider when you have no key for it. Athena uses only a provider.
- **Keeps some agents here always.** Frigga (family), Ultron (security) and Howard (your archive) never use a provider, whatever the settings say. Without a local model they do not answer.
- **Sends the message, not the conversation.** In the app and the terminal, a provider gets what you wrote now, together with the agent's instructions. The line above the message box says "Current message only."
- **Asks before older messages go.** Write your message, press **Review earlier turns**, and Nerva names the provider and the model. **Include and send** sends the conversation along, with known secrets masked, for this one message. The next message asks again.
- **Tells you afterwards.** Under each answer it says "Sent to …", with the provider and the model. **Trust → Network monitor** lists each request with its address, also those from before a restart.

## Example

Ask Nerva who would use a provider, before you choose it. Nothing is sent:

```bash
nerva model --try openrouter anthropic/claude-haiku-4.5
```

The answer names the agents. With a local model running it begins "Chats with steve and vision use it." Then it says of most others that they use it "when a message is longer than 131072 tokens or no local model answers". To choose the model, open **OpenRouter** under **Connect → Integrations**, type its name and press **use this provider**.

If a missing local model should mean no answer, and not an answer from the provider:

```bash
nerva config set llm.cloud_fallback never
```

For nothing at all to a provider, whatever is chosen anywhere, write `NERVA_STRICT_LOCAL=1` in the file `.env` (`nerva config env-path` says where it is) and restart Nerva. A message that names a provider's model is then refused: "this hub is strictly local … Nothing was sent."

Look at the result. In a chat, `/egress` counts the requests that left. **Home → Usage and cost → Where it ran** shows how many calls were answered here and how many elsewhere.

## Limits

- `llm.cloud_fallback` set to `never` does not hold the agents that are made for a provider. With an Anthropic key Vision and Steve still use Claude, and Athena still uses hers. Only `NERVA_STRICT_LOCAL=1` stops them all. Set to `always`, every agent that may use a provider does so.
- On Telegram nobody presses **Review earlier turns**. There a provider gets the earlier messages too.
- The agent's instructions that go along can hold your name, the date and the facts it carries. An attached passage, a picture and what a tool found go to the model that reads them; for pictures the message box names it first.
- Answers about bank balances and spending stay on this computer until you switch on `llm.bank_figures_cloud_ok`.
- Nerva sees where it sent a request, not where the model ran. LM Studio or Ollama may pass a message on themselves. When the name of a model says "cloud", the answer carries a warning.
- Web search, Telegram, mail and other connections send what they need to their own services. This page is about the models. Nerva itself fetches one public file, a list of word parts for counting tokens, when it starts and has none; it sends nothing of yours ([where from, and how to do without](../PRIVACY.md#one-public-file)). The network monitor counts what Nerva sends, not what other programs on this computer do.
- The tests use stand-ins for the providers. What a provider keeps, and whether it trains on it, is its own rule. Nerva asks you before you choose one that is known to train on messages. Where it does not know, it lets you choose, and says "data handling is unknown" under the answer.

## More

- [Models](models.md): saving a key, choosing a model, a list of stand-ins
- [Privacy](../PRIVACY.md): what is stored, and how to export or erase it
- [What it used, and what it cost](usage.md)
- [Behind a proxy](../PROXY.md)
