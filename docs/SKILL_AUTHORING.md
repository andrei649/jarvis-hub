# Write a skill

[User guide](USER_GUIDE.md) · [Try an update and go back](skill-versions.md) · [Use skills in a chat](SKILL_COMMANDS.md) · [Share a skill](skill-sharing.md) · [Skills from other people](SKILLS_CATALOG.md)

A skill teaches Nerva how you do one kind of task. It is a folder with a `SKILL.md` in it. This page goes the whole way: write one, check it, use it, give it code, package it, update it, and go back when an update is not what you wanted. A test runs every example on this page.

## Is a skill what you need?

| You want | Use |
| --- | --- |
| Nerva to follow your steps when a task comes up | a skill with instructions only |
| A step that must give the same result every time | a skill with code of its own (`main.py`) |
| Something to happen at an hour or after an event | a scheduled job; its prompt can name a skill |
| Several steps in a fixed order, with checks between them | a workflow |
| A new service connected to Nerva | a plugin: part of Nerva's own code, not something you add in a folder |

Start with instructions only. They need no approval, you can read all of them, and they work on every computer.

## The folder

`nerva config map` shows where your skills live: one folder for each, in `skills` in your data home. **Build → Skills → New skill** makes the folder and the header for you.

```text
water-plants/
  SKILL.md       what the skill is and what to do (required)
  references/    longer text that SKILL.md points to; the model opens it when it needs it
  scripts/       programs that a model can run with its own tools
  main.py        code that Nerva runs itself (only for commands of your own)
```

Keep keys, passwords and private notes out of it. Everything in the folder goes into the package when you publish the skill.

## Write the instructions

```markdown skill-example=water-plants/SKILL.md
---
name: water-plants
description: Use when I ask which plants to water today, or how much water one needs.
version: 1.0.0
author: The household
license: MIT
agents: [jarvis, frigga]
---
## Steps

1. Ask when each plant was watered last, unless I said so already.
2. Water the ones whose soil is dry two centimetres down. Skip the cactus in winter.
3. Answer with a short list: the plant, the amount, and the day to look again.

## What to avoid

Never guess the last watering. Say what you do not know.
```

The **description** is what the model reads to decide whether the skill fits, so say when to use it, not only what it is. Put the steps under `## ` headings. When the text grows past a few hundred lines, move the details to a file in `references/` and name that file in the steps.

There is a second, older way to write the header, with a heading instead of the `---` block:

```markdown skill-example=read-meter/SKILL.md
# read-meter
> Use when I give you a meter reading and want to know what changed since the last one.
**Version:** 1.0.0
**Author:** The household
**Agents:** jarvis

## Steps

1. Subtract the last reading from the new one.
2. Say the difference and the number of days between the two.
```

In that form use exactly one `# ` line and one `> ` line. Another one further down, also inside a code block, would rename the skill or change its description, so Nerva refuses the file. It holds only the fields shown here and a `## Commands` section.

## Check it and use it

1. `nerva skills lint PATH` reads the file as Nerva will. An error stops every way of installing it; advice does not. `--strict` makes advice an error too.
2. `/reload-skills` in a chat, as the owner, finds the new folder.
3. `/water-plants the balcony` loads the skill for one question. Without the name, the model takes the skill when the description fits what you asked.

If the skill does not appear, open it on the Skills page: it says whether the model is offered the skill, and why not.

## Let Nerva draft it, then edit it

When you can say what the skill should do, or have just done it in a chat, the local model can write a first version for you to correct.

- **Build → Skills → learn a skill**, or **Teach skill** under a reply in a chat: say what it should learn, choose steps to follow or facts to rely on, and press **Draft it for me**. In a chat, **Also use this conversation** is on. The draft fills the form; change any line, then propose it.
- `/learn` in any of your chats, also `/learn why a service is slow` or `/learn for pepper: how we sort the mail`. The reply shows the whole draft.
- A link `/v2/chat?learn=how we file invoices` (or `#learn=…`) opens the desktop chat with `/learn how we file
  invoices` written, and says that it came from a link. Nothing is sent before you press **Send**, and a
  message you had begun stays.
- `nerva skills learn "why a service is slow"` in a terminal opens the draft in your editor. `--session ID` reads a conversation too, `--facts` asks for facts, and `--blank` gives you the same rules without a draft.

Nothing uses the skill until you approve it under **Pending Skills**. While it waits you can still change its words there with **edit**, or with `nerva skills learn --edit "NAME"`. After an edit you approve the text as it is now; an approval of the text before it is refused. A skill with code or other files of its own is read there, not edited.

What a draft follows, and what a good skill does:

1. The description starts with "Use when" and says when the skill applies.
2. It is about a kind of task that comes back: no dates, order numbers or names of one case.
3. It says only what you or the conversation said, and names what has to be asked or looked up.
4. Steps are in order, one action in each, with the file, place or value they need, and the last one checks the result. Facts are one in a line, and say where to look again when they can change.
5. It holds no passwords, keys, addresses or phone numbers. Those the hub recognises are taken out of your request and of the conversation before the model reads them.

What to know:

- Only the local model drafts. Without one you are told so, and you can write the skill yourself in the same form.
- The draft reads the newest part of the conversation, about 12,000 characters. A conversation with a picture, or imported from another assistant, is not used.
- For an agent that may use a cloud model, messages that Frigga, Ultron or Howard took part in are left out, and the draft says how many.
- If the conversation also read web pages, files or other people's messages, the draft says so. Read it with that in mind.
- At most 20 lines of 300 characters can be saved. A longer draft is shown whole with what to shorten.

## Make one from a document

When the procedure is already written down, let Nerva turn that document into a skill: **Build → Skills → Skills from documents**, or

```sh
nerva skills document make runbook.md --agent pepper     # shows the whole skill, then asks
nerva skills document list
nerva skills document withdraw backup-runbook
```

1. Choose a file (`.md`, `.txt`, `.pdf`, `.docx`, `.pptx`, `.xlsx` or `.csv`) and the agents the skill is for. Other agents are not shown it.
2. Read the preview. The document's first numbered list becomes the steps, when it has at most 40 entries of at most 500 characters, holds no code block and is not interrupted by other text. Otherwise the skill has no steps of its own and tells the agent to look in the document; write the steps yourself if you want them. The whole text goes into files under `references/`, cut at its headings, and `SKILL.md` says which file holds what, so the model opens the part it needs and not the document. No model writes any of it. Change the title, the description or the steps if you like, and preview it again.
3. Approve it. Your approval counts for exactly the files you were shown, and the skill is in use from then on.

When the document changes, do the same with the new file under the same title. The preview then also shows what changes, line by line, and the version you use stays in use until you approve the new one. A copy of the old one is kept.

What to know:

- A document of more than 320,000 characters (about 150 pages) or 8 MB is refused, not cut. So is one with something in it that looks like a key or password. Pictures, layout and pages without readable text are not in the skill; the preview says how many pages that is.
- An agent that uses a cloud model sends the parts it opens to that model, as with any file it reads.
- **Withdraw** takes the skill out of use for every agent and conversation, also after a restart. Its files stay and wait under Pending Skills; approve them there to use it again. An answer that is being written at that moment can still use what it already read, and an old conversation keeps the answers it holds.
- If you [shared the skill](skill-sharing.md#take-a-skill-back) with another hub of yours, that hub stops using it at its next sync.

## Give it code

Add `main.py` only for a step that must not depend on a model. Each command is an `async` function with the text after the command word and a `context`, and it returns the text of the answer. When its service gave it nothing, it returns the reason as a `str` with an attribute `no_answer = True` so that a heartbeat does not count the check as done. An answer that came only in part has an attribute `missing` instead, such as `{"weather": "why there is none"}`: a check that names that word is then not done. `skills/brief/main.py` has both.

```markdown skill-example=litres/SKILL.md
---
name: litres
description: Use when I want to know how much water a number of plants needs.
version: 1.0.0
commands:
  - command: litres
    args: how many plants
    description: litres of water for that many plants
---
## Steps

Run `litres` with the number of plants. Do not work it out yourself.
```

```python skill-example=litres/main.py
async def litres(args: str, context: dict | None = None) -> str:
    """`litres <number>` — half a litre for each plant."""
    try:
        plants = int(args.strip())
    except ValueError:
        return "Say how many plants, for example: litres 4"
    return f"{plants * 0.5:g} litres"


def register(skill):
    skill.register_command("litres", litres)
```

- A message that starts with the word, here `litres 4`, runs the command. The word is taken from every message that begins with it, so choose one you do not use otherwise.
- **Code runs inside Nerva, with everything Nerva can reach.** So a skill with a `main.py` waits in **Pending Skills** until you have read its files and approved them. That holds for one you wrote yourself, one you installed and one an agent wrote. Until then neither its code nor its text is used.
- Your approval counts for exactly those files. After an edit the skill waits again; put the approved files back and it is used again without a new approval.
- `register` runs when the skill is loaded. Do not read files or call services there.

## Ask for a key or a file

A command that needs a key says so in the header. Nerva then asks you for the value, stores it encrypted, and gives it only to this skill's own commands and scripts.

```markdown skill-example=garden-weather/SKILL.md
---
name: garden-weather
description: Use when I ask whether to water today because of the weather.
version: 1.0.0
required_environment_variables:
  - name: GARDEN_WEATHER_KEY
    prompt: The key of your weather account
    help: Your account page, under Keys
  - name: GARDEN_WEATHER_STATION
    prompt: The station nearest to you
    optional: true
required_credential_files:
  - path: station.json
    description: The file you downloaded from the weather service
commands: [dry_days]
---
## Steps

Run `dry_days`. With two or more, water today.
```

```python skill-example=garden-weather/main.py
async def dry_days(args: str, context: dict | None = None) -> str:
    """`dry_days` — says only whether the key arrived; ask your service here."""
    values = (context or {}).get("skill_env", {})
    return "ready" if values.get("GARDEN_WEATHER_KEY") else "no key"


def register(skill):
    skill.register_command("dry_days", dry_days)
```

You set the values on the skill's page or under **Skill setup**. While a required one is missing the command does not run and says which. The names that Nerva uses itself, such as a model provider's key or `PATH`, are never given to a skill.

A Python file under `scripts/` gets the same values as environment variables and the declared files in the folder `$NERVA_SKILL_CREDENTIALS`. It runs in a closed container without network, each time with your approval. [More about values and files](SKILLS_CATALOG.md#skill-sources-taps-and-setup-values).

## Every field

A field that is not in this table is ignored, and the lint says so. "Shown before an install" means that the owner reads it there; it changes nothing in how the skill runs.

| Field | Value | Effect |
| --- | --- | --- |
| `name` | up to 64 characters: letters, digits, `.`, `_`, `-`, spaces | Required. The skill's name and its folder. |
| `description` | up to 1,024 characters | Required. The model decides by it. |
| `version` | text | Shown. Two packages can carry the same one; Nerva compares their contents. |
| `author` | text or a list | Shown. |
| `license` | text or a list | Goes along when you [share the skill](skill-sharing.md). |
| `agents` | a list of agent ids | Only these agents are offered the skill. Without it, or with `all`, every agent is. |
| `commands` | a list of words, or of `command`, `args`, `description` | The words that run a command of `main.py`. |
| `platforms` | `macos`, `linux`, `windows` | On another system the skill is not offered and does not run. |
| `environments` | `docker`, `s6`, `kanban`, or a tag of yours | Offered only there. Named by you, it still works. |
| `required_environment_variables` | names, or `name`, `prompt`, `help`, `required_for`, `optional` | Values Nerva asks you for and gives to this skill's commands and scripts. |
| `required_credential_files` | paths, or `path` and `description` | Files you put in the skill's own credential folder. |
| `setup` | `help`, `collect_secrets` | Another way to ask for the same values, as in Hermes. |
| `prerequisites` | `env_vars` | The oldest way to ask for them. |
| `requires` | a list of tools or packages | Shown before an install. |
| `requires_apps` | a list of programs | Shown before an install. |
| `dependencies` | a list of packages | Shown before an install. Nerva does not install them. |
| `related_skills` | a list of skill names | Links the skills. Nerva updates the list when a named skill is removed. |
| `tags` | a list | Found by a search in the skill sources. |
| `triggers`, `homepage`, `compatibility` | a list, or text | Kept, without effect. |
| `allowed-tools`, `allowed_tools` | anything | Read by other programs. Here it gives the skill no tool. |
| `metadata` | a map; Nerva reads `hermes` in it | See below. |

Under `metadata.hermes`:

| Field | Effect |
| --- | --- |
| `category` | Where the skill is listed. |
| `tags`, `related_skills` | As above; these win over the ones at the top. |
| `requires_tools`, `requires_toolsets` | Not offered in a conversation that lacks the tool. |
| `fallback_for_tools`, `fallback_for_toolsets` | Offered only in a conversation that lacks the tool. |
| `session_platforms` | Offered only on these channels. |
| `config`, `supersedes`, `upstream_skill` | Kept with the skill, without effect. |

Nothing in a header gives a skill a right. What a skill may do comes from its files, from your approval, and from the approvals that every tool call needs anyway.

## Package it and install it

1. **Build → Marketplace admin**: publish the folder by name. The package goes into this installation's catalog. Nothing leaves the computer.
2. **Marketplace**: choose **review revisions** and approve the revision you published.
3. Read what the page says before you type `INSTALL`: the files that change, what the package check found, and **what it may do or needs**. The last one names its code, the programs in it, the values and files it asks for, the packages and tools it expects, who is offered it and which words it answers. The code and the programs are read from the files, so a package cannot leave them out. The rest is what the package says of itself.
4. A skill with code then waits in **Pending Skills**. Approve it there.

To give the skill to somebody else, see [Share a skill](skill-sharing.md). A ZIP that somebody gives you goes through **Marketplace Admin → Install package**. The page reads it first and shows the same things before anything is installed. `SKILL.md` has to be at the top of the ZIP or in the one folder that holds everything else, which is taken off when the skill is placed. A ZIP with files beside that folder is refused; only the `__MACOSX` folder that a Mac adds is left out.

## An update you did not write

Treat an update like a new skill. The page starts with **New in this version**: code where there was none, a key the installed version did not ask for, another program. Below it stands which code changed.

After the install the new version waits for your approval if it carries code, or if you had approved the old one. Its code has not run at that point.

If you do not want it:

1. **Marketplace**, on the skill's revisions: choose the earlier one, restore it to the catalog, approve it if the page asks, and install it. The folder then holds exactly the old files. An approval you gave those files still counts.
2. Or **Skill History**: undo the install. This also brings back files that were never published. The skill then waits for your approval once more.

With `JARVIS_REQUIRE_SIGNED_SKILLS=1` and a signing key of yours, an update that your key did not sign is refused, and the installed version stays.

[Try an update and go back](skill-versions.md) has a rehearsal you can do on a throwaway profile.
