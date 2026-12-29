---
summary: What Nerva keeps from one conversation to the next, where each fact came from, and how you approve, correct or remove it.
pages: /v2/memory, /v2/console/long-term-memory, /v2/console/memory-write, /v2/console/memory-hygiene
commands: nerva memory status, nerva memory approval, nerva memory pending, nerva memory approve, nerva memory provider, nerva memory move, nerva import apply, nerva journey list, nerva journey delete
settings: cognition.enabled, memory.recall_enabled, memory.fact_extraction, memory.vector_backend, llm.tool_loop_enabled
variables: MEMORY_EMBED_TURNS, QDRANT_URL, NERVA_PUBLIC_PROFILE
tests: tests/test_h447_fact_memory.py, tests/test_h314_memory_tool.py, tests/test_h488_direct_memory_review.py, tests/test_h424_every_memory_write_waits.py, tests/test_h605_memory_across_providers.py, tests/test_h432_recall_across_stores.py, tests/test_sw02_imported_memory_review.py
---
# Memory

Nerva can carry what you told it into later conversations. You see everything it holds, and you can change or remove it.

## What it does

- **Keeps the facts you save.** There are two lists: **User profile** for what is true about you, and **Agent notes** for how you want things done. Each holds up to 20 short facts. With **Cognition master switch** on in Settings, every new conversation starts with them.
- **Files facts about people and things** that you mention in a chat, with the time it heard them. A new home or employer closes the old one, which stays in the timeline. You can also add one yourself: **Add a fact**, on the page **Memory**.
- **Shows where a fact comes from**: heard in chat, stated by you, pasted text, a file or another user. A fact that you save with **More → Remember message** under your message leads back to that message.
- **Asks you when a change is in doubt.** What Nerva would learn from a web page, an attached file or somebody else's message waits for your yes. So does a sentence that would replace a fact you marked **Right**. With write approval on, everything it wants to remember by itself waits.
- **Corrects and forgets.** Before you retract a fact you see what comes back in its place. A saved fact that you removed can be brought back until that list changes again.
- **Finds a text again by its meaning**, when you save it under **Memory → Write to memory**. The text is kept in a file on this computer, or in a Qdrant service of yours.
- **Takes over what another assistant kept** on this computer, such as Claude Code or Codex, with `nerva import apply --only memory`. You read each line with the file it came from, then approve or reject it.

## Example

To have Nerva keep something about you: switch on **Cognition master switch** under **Settings → All settings**. Under **Memory → Overview**, choose **User profile**, write "I like short answers." and press **Save fact**. Start a new chat with `/new`. The model gets that line from now on.

To see how facts about people work, say this in a chat, the second sentence after the first:

```
Dana lives in Cluj.
Dana lives in Iasi.
```

**What Nerva holds true**, further down on the same page, now shows "Dana lives in Iasi · trust 60% · heard in chat". Press **Right** and its trust goes to 70%. If a chat later says "Dana lives in Oradea", nothing changes. The sentence is listed under **Waiting for you** with **Approve** and **Decline**. Press **Correct or retract** and Nerva first says what happens: "Comes back: Dana lives in Cluj".

From a terminal, you can have every change wait and then decide each one. `PROPOSAL` and `ENTRY` are the names that the lists show:

```bash
nerva memory approval on
nerva memory pending
nerva memory approve PROPOSAL
nerva journey list
nerva journey delete ENTRY
```

## Limits

- Saved facts are off as shipped. Until **Cognition master switch** is on, saving is refused and no chat gets them. The switch also gives the agents a mood and a personality, so look at the other cognition settings first.
- Facts about people and things are filed from the first day, but a chat gets them only with `memory.recall_enabled` on, or when the model may use tools and looks them up.
- On its own Nerva understands a few plain English sentences with a name in them, such as "Dana works at Acme" or "Dana's sister is Ioana". With `memory.fact_extraction` on, a model on this computer also reads your messages and proposes facts. Each one waits for you.
- The model saves something to the two lists by itself only when it may use tools (`llm.tool_loop_enabled`, off as shipped). "Remember that I like tea" alone does nothing without it.
- The two lists are small: 300 characters for one fact, 1,375 for the whole user profile and 2,200 for all agent notes. When a list is full, Nerva refuses the next fact and drops none.
- Forgetting a fact does not change old chats, your notes or backups that mention it. An answer from a cloud model can come without your saved facts.
- To find a text by meaning, Nerva needs an embedding model in LM Studio or Ollama. Without one it looks for the words.
- Qdrant is the only outside service. On another computer it gets nothing until you agree to its address. It was tested with a stand-in, not with a real Qdrant.
- A new install starts with a few facts about people and places that are not yours. Set `NERVA_PUBLIC_PROFILE=1` before the first start to leave them out. You then also get only the public set of agents.

## More

- [What Nerva remembers](../memory-write-review.md): every way into memory, write approval, and where search memory is kept
- [Facts and where they come from](../memory-facts.md): trust, names that belong together, held changes
- [Make Nerva forget](../memory-removal.md)
- [Your notes in Obsidian](obsidian.md)
