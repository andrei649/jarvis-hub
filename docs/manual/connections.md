---
summary: Give Nerva the tools of other programs and services, and let other programs ask Nerva, each with only what you allow.
pages: /v2/interop, /v2/console/mcp, /v2/console/integrations, /v2/console/webhooks, /v2/console/hooks, /v2/console/extensions, /v2/console/ui-plugins, /v2/console/channels-config
commands: nerva mcp catalog, nerva mcp install, nerva mcp add, nerva mcp choose, nerva mcp inbound on, nerva mcp inbound token, nerva webhook subscribe, nerva webhook outbound add, nerva hooks add, nerva hooks events, nerva extensions install, nerva extensions source add, nerva extensions consent, nerva extensions rollback, nerva extensions remove, nerva extensions api, nerva extensions pack install, nerva channels packages, nerva backends, nerva plugins list, nerva plugins review, nerva plugins off
settings: llm.tool_loop_enabled, mcp.server_enabled, mcp.exposed_agents, openai_api.enabled, openai_api.rate_limit_per_min, webhooks.receiver_enabled, acquisition.enabled
variables: NERVA_MCP_HTTP_CLIENT, NERVA_MCP_AUTOCONNECT, NERVA_MCP_ROUTE_TOOLS, NERVA_HOOKS, JARVIS_CORS_ORIGINS
tests: tests/test_h651_mcp_guide.py, tests/test_h558_client_scopes.py, tests/test_h355_mcp_catalog_install.py, tests/test_mcp_trust.py, tests/test_google_sign_in_mail_and_calendar.py, tests/test_spotify_skill.py, tests/test_g12_openai_compat.py, tests/test_h476_runs.py, tests/test_h477_toolset_discovery.py, tests/test_h153_webhook_subscriptions.py, tests/test_h479_webhook_transform.py, tests/test_h409_outbound_webhooks.py, tests/test_g17_hooks.py, tests/test_h567_lifecycle_events.py, tests/test_h080_lifecycle_dispatch.py, tests/test_h211_ui_plugins.py, frontend/e2e/ui-plugin-isolation.spec.ts, tests/test_h405_verification_gate.py, tests/test_h091_channel_package.py, tests/test_h148_git_plugin.py, tests/test_h028_extension_lifecycle.py, tests/test_h356_extension_catalog_packs.py, tests/test_h566_extension_host_api.py, tests/test_h571_extension_recovery_and_origin.py, tests/test_h637_extension_full_cycle.py, tests/test_h357_provider_families.py, tests/test_h610_permission_inventory.py
---
# Tools from other programs

Other programs can lend Nerva their tools, and Nerva can answer other programs. MCP is the common way for programs to offer tools to each other.

## What it does

- **Connects a tool server.** **Connect → MCP servers** has a catalogue of 66 servers, and **add a server** for one of your own: a program on this computer or an address. The page says what keeps a server down, and **revoke…** ends everything you allowed it.
- **Takes only the tools you choose.** Nerva lists what the server offers before anything is saved. A new server is at **read-only tools**: a tool that can make changes is not used. With **all tools (changes ask for approval)** each change waits for your yes.
- **Answers other programs.** An editor or a desktop assistant can put questions to the agents you name, each with a token of its own that lasts 30 days. A token can also be for less: only to read, or only to hear that a request waits for you or a conversation went on ([how](../MCP_GUIDE.md#follow-approvals-and-answer-them-from-an-editor)).
- **Stands in for OpenAI's API.** A chat app that takes an address and a key can use Nerva as its model. A program can also ask which tools and skills it gets with its key.
- **Works for a program of yours.** It hands Nerva a long task, gets a number for it and may go away: the work goes on, and the program asks later, or reads on where it stopped ([how](../RUNS_API.md)).
- **Reads your Google mail and calendar, and controls Spotify.** Under **Connect → Integrations** you connect one Google account. When you ask about your mail or your agenda, the agent gets the five newest mails or the events of today. To add events, or to play music on Spotify, install the skill **calendar** or **spotify** under **Build → Skills → Import skills** and approve it.
- **Starts work when another service calls.** A webhook is an address of Nerva. What arrives goes to one agent or workflow; the answer goes to the log, to Telegram or to voice. A small [script of yours](../automations-operations.md#drop-or-rewrite-a-webhooks-deliveries-with-your-own-script) can first rewrite what arrives, or drop it. It needs Docker.
- **Tells another service when something happens.** Under **Connect → Webhooks → Outbound webhooks** you register an address and choose events, such as a finished answer or tool. Each is a signed message with names, states and ids, never what was said.
- **Shows who does what.** **Who does what** on **Connect → Integrations**, or `nerva backends`, lists for searches, pictures, videos, speech, the browser and your search memory who does the work now, who else could, and [what is missing](../PROVIDER_FAMILIES.md).
- **Puts a chat box on a web page.** On the first page of **Connect**, open **Put a chat box on a web page**, make one and copy its line into the page. Whoever opens that page can write to Nerva. **withdraw** ends it.
- **Runs your own program at a moment you choose.** Such a program is called a hook. It runs before or after a tool, before a slash command or a messenger's message, when a message arrives or a turn ends, when a model is asked or fails, when a job ran, when a request waits for you, or when a sub-agent or a card begins or ends. `nerva hooks events` lists every moment. It can stop a tool, a command or a message, never allow one, and it can replace the words of a message or of a few commands. `/stop`, `/pause` and `/approve` never wait for it. It can also hold an answer while the code that was changed is not as you want it.
- **Takes an extension**: tools and commands in a sealed container. You give a folder, or the address of a public Git repository, whose code you read first. Then you approve the install, and agree to all of what it declares or a part. You can update it, go back to an earlier version that Nerva kept, and remove it with everything that belongs to it. A repository you approve as a source lets you search what it offers; being listed there does not mean that anybody checked it. An extension can also add a [messenger](../EXTENSIONS.md#add-a-messenger-h091): it stays off until you turn it on under **Connect → Channels** or in a terminal (`nerva channels packages` says how), and whoever writes there is a guest whom you let in. Nerva ships none. To write an extension yourself, start with [what it can count on](../EXTENSIONS.md#the-host-api-version-1-h566) (`nerva extensions api`) and [an example to copy](../examples/extensions/tide_notes/README.md).
- **Adds a page made by somebody else.** Under **Build → UI plugins** you name a repository on GitHub, read every file of the plugin and ask to install it. After you approve the card on **Decisions** you can open it there. It runs in a sealed frame.

- **Shows what each plugin may do.** **What plugins may do** on **Build → Extensions**, or `nerva plugins list`, says for the plugins that come with Nerva, extensions and UI plugins which addresses they may ask, where your data goes and whether they are on. When an update gives one more, that [waits for you](../PLUGINS.md#when-an-update-asks-for-more). `nerva plugins off news` switches one off, and it stays off.

## Example

`notes_server.py` is the small server from the [guide](../MCP_GUIDE.md#tutorial-a-server-of-your-own-from-start-to-finish). It offers the text files of one folder. Put your own paths in place of these, and on Windows `py` in place of `python3`:

```bash
nerva config set llm.tool_loop_enabled on
nerva mcp add notes --command "python3 /path/to/notes_server.py /path/to/notes" --tools list_notes,read_note
nerva mcp test notes
```

Nerva starts it, shows three tools and takes the two that only read: "'notes' installed and connected with 2 of 3 tools". The third, `add_note`, stays "not callable at this trust". Then ask in a chat: "Which notes do I have, and what does the first one say?"

A webhook that tells an agent how a build ended. The answer shows the address and a token, once. `HOOK` is the short name that `list` shows, and the test runs nothing:

```bash
nerva webhook subscribe jarvis --name builds --prompt "Build {status} on {branch}: say in one sentence what happened"
nerva webhook list
nerva webhook test HOOK --payload '{"status": "failed", "branch": "main"}'
```

The test prints the text that the agent would get: "Build failed on main: say in one sentence what happened".

## Limits

- As shipped no agent uses tools in a chat. Switch on `llm.tool_loop_enabled`, and use a model that can call tools.
- After a restart of Nerva a server stays off until you press **connect** on its row, or run `nerva mcp connect notes`. With `NERVA_MCP_AUTOCONNECT=1` all of them come back by themselves.
- The servers of the catalogue are reached by an address, almost all on the internet. Nerva connects to none of them until you set `NERVA_MCP_HTTP_CLIENT=1` and restart it. Most ask you to sign in, and what the agent asks them goes to them.
- A server says itself which of its tools only read. Connect servers that you trust, and take few tools: each one is described to the model in every message.
- Other programs, the OpenAI way in and extensions are off as shipped. A program that asks over MCP speaks as a guest, with a conversation of its own. For the OpenAI way in you make a key in a terminal; a key for somebody else speaks as a guest too.
- Google and Spotify first need an app of your own, which you make on their page for developers. You type its client ID and secret under **Integrations**, and then **connect** appears. Nerva sends no mail and saves no draft at Google. Spotify plays only with a Premium account. The tests use stand-ins, not real accounts.
- A webhook can be reached only by what can reach this computer. A service on the internet needs a public address that you set up.
- A chat box works only on a page that can reach this computer, and only after you name that page in `JARVIS_CORS_ORIGINS` and restart Nerva.
- Hooks need an owner token first. You approve each hook with its exact files, and a changed file stops it. Extensions need Docker and `acquisition.enabled`.
- A UI plugin gets only what its page lists: the look, the language, how many agents there are, how many chats you used today. You can take each of them away. It can still draw something false in its own box, so type no password there. If one makes the window hang, close the window: a plugin never opens by itself.

## More

- [Connect tools over MCP](../MCP_GUIDE.md): the whole way, and what each error means
- [What an MCP server may do](../mcp-negotiation.md)
- [Nerva for other programs](../OPENAI_COMPATIBLE_API.md): the key, the address and the limits
- [Long runs for your own programs](../RUNS_API.md): start, follow, stop and approve
- [Outbound webhooks](../OUTBOUND_WEBHOOKS.md), [Hooks](../HOOKS.md) and [Extensions](../EXTENSIONS.md)
- [Write a UI plugin](../developer/ui-plugins.md)
- [Keys, and who may use it](access.md)
