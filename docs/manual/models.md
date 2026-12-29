---
summary: Which language models write the answers, on this computer or at a provider, and how you choose one for a chat, an agent or a task.
pages: /v2/console/model-setup, /v2/console/lm-studio, /v2/console/integrations, /v2/console/custom-endpoints, /v2/console/moa-presets, /v2/console/provider-quota
commands: nerva setup, nerva model, nerva config set, nerva config fallbacks, nerva config task-models, nerva agents config, nerva moa set, nerva auth add, nerva provider custom
settings: llm.backend_type, llm.default_model, llm.lm_studio_url, llm.ollama_url, llm.min_context_tokens, llm.cloud_fallback, llm.chat_cloud_models, llm.reasoning_effort
variables: NERVA_LM_STUDIO_URL, NERVA_OLLAMA_URL, NERVA_MODEL_PULL, NERVA_DEEP_MODEL, NERVA_STRICT_LOCAL
tests: tests/test_h630_first_run_journey.py, tests/test_h007_terminal_setup.py, tests/test_h364_message_model.py, tests/test_h606_fallback_chain.py, tests/test_h634_local_fitness.py, tests/test_model_setup.py, tests/test_h208_selected_model_proof.py, tests/test_h377_model_picker.py, tests/test_h599_multi_model_answer.py, tests/test_llm_backend_refresh.py
---
# Models

Nerva writes nothing by itself: a language model does. It can run on this computer, or at a provider that you give Nerva a key for.

## What it does

- **Uses a model on this computer.** Nerva finds LM Studio and Ollama where they usually listen, and takes LM Studio when both run. Another server with the same interface as LM Studio, such as llama.cpp or vLLM, can take its place.
- **Uses a provider when you want one.** **Connect → Integrations → Model providers** takes a key for Anthropic, Gemini, OpenRouter, xAI and others. **Find a model** shows which provider has a model, how much it reads and its list price. Anthropic and Gemini work as soon as the key is saved. For the others, type a model beside the key and press **use this provider**; until then the key does nothing. The row **ChatGPT plan** uses your sign-in at OpenAI instead of a key.
- **Lets you choose at every level.** One message (**Options → Model for this message only**), one conversation (`/model`, or Ctrl+K and **Choose a model…**), one agent (**Settings** on its page), or all of them (**set default** under **Settings → Models → Local models**). The narrowest choice wins. **set default** also makes the server of that model the only main one; `nerva config set llm.backend_type auto` lets Nerva choose the server again. A new chat that you start with `/new` keeps the model of the last one.
- **Keeps its word.** A model that you chose for a message or a conversation answers it, or the message is refused with the reason. No other model takes its place. Only the agents that always work on this computer keep to a local one.
- **Goes on with the next model** when one fails, if you made a list for that: up to four models, asked in your order. A model that failed rests for 30 seconds or longer.
- **Gives small jobs a model of their own**, such as naming a conversation. You find them under **Settings → Models → Model setup**.
- **Checks a local model on this computer.** **measure** finds out how much text it really reads, and how fast it is. A model that is known to be too small or too big is refused.
- **Asks several models at once** and has one of them write the answer. Put the models together under **Agents → Committees**, give the group a name such as `council`, and ask it: `/moa council Which one is cheaper?` The group has one budget for an answer: seconds, output tokens and, if you set it, dollars.

## Example

A new installation has no model. The first-run window (**Open assistant setup** on Home) lists the ones on this computer: press **use** beside one, then **do it** under **Your first task**, and read what it made of the note. `nerva setup` asks the same in a terminal, also over SSH.

If the list is empty, **Model setup** looks at this computer and names one that should fit, for example `qwen2.5:7b` for a graphics card with 8 GB. Install Ollama, get the model, and ask:

```bash
ollama pull qwen2.5:7b
nerva chat "What is tea?"
nerva model
```

`nerva model` lists "local  ollama  qwen2.5:7b", with a star beside the one in use. While no model runs, a chat answers "No language model is loaded yet. Start LM Studio (or Ollama) and load a model, then try again". A message that finds no model has Nerva look for one at once, so the next one after the start is answered.

With a second model you can choose per message, per conversation, and per agent:

```bash
nerva chat --provider ollama --model qwen3:8b "What is tea?"
nerva chat "/model ollama:qwen3:8b"
nerva agents config friday --model ollama:qwen2.5:7b
```

The second line answers "ollama:qwen3:8b now answers this conversation. … /model default undoes it." To name a stand-in for the day LM Studio is not running:

```bash
nerva config fallbacks add ollama http://localhost:11434 qwen3:8b
nerva config fallbacks list
```

If LM Studio is then closed, the next message is answered by `qwen3:8b`, and the list says until when the other one rests.

## Limits

- Nerva installs neither LM Studio nor Ollama, and starts no download by itself. The button **pull** in Model setup is off. It needs `NERVA_MODEL_PULL=1`, `NERVA_UNIFIED_ACTION_API=1` and `NERVA_ACTION_KERNEL=1`, works only with Ollama on this computer, and each download then waits for your yes.
- The proposal of Model setup goes by memory alone, so press **measure** afterwards; it takes minutes. A local model has to read 16,384 tokens (about 12,000 words) at once, or you cannot choose it. Ollama often starts with less: set `llm.ollama_num_ctx` to 16384 or more. LM Studio does not always say what it read, and then **measure** ends with "Not measured".
- The list of stand-ins is empty as shipped. Then a local server that stops means an error in the chat and not another model. Within five minutes Nerva notices, and with a provider set up most agents use that one. It does not ask you, and says so once in the conversation: see [What leaves this computer](local-and-cloud.md).
- `/model`, a message and an agent can name a provider's model only with `llm.chat_cloud_models` on, which it is not as shipped. Howard, Frigga and Ultron never use one; Athena uses nothing else.
- A second model for slow thinking answers for Frigga, Hercules and Hephaestus, and a question of yours with a word such as "analyse". It is `deepseek-r1-distill-qwen-32b` when your server has that one; without it the main model does all the work. To name another, write `NERVA_DEEP_MODEL=` with a model that you have in the file `.env` (`nerva config env-path` says where it is) and restart. One that you name and do not have leaves these agents without an answer.
- Saved keys are encrypted and never shown again. A Claude plan cannot be used, only an Anthropic key. Providers were tested with stand-ins on a computer, so send the test message once with your own account.

## More

- [Run a local model and check that it works here](../local-models.md)
- [Choose a cloud model and an order of fallback models](../model-fallbacks.md)
- [Keys, accounts and your own servers](../USER_GUIDE.md#integrations-keys-accounts-and-endpoints-in-the-hud)
- [What it used, and what it cost](usage.md)
