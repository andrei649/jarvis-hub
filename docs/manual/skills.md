---
summary: Teach Nerva how you do one kind of task, take over what others wrote, and go back when an update is not what you wanted.
pages: /v2/console/skills, /v2/console/pending-skills, /v2/console/skill-history, /v2/console/marketplace, /v2/console/device-sync
commands: nerva skills list, nerva skills off, nerva skills on, nerva skills catalog, nerva skills lint, nerva skills learn, nerva skills document make, nerva skills update, nerva skills history, nerva skills restore
settings: cognition.enabled, cognition.review_enabled, learning.review_daily_budget, llm.skills_in_prompt, llm.tool_loop_enabled, skills.template_vars
variables: NERVA_ACTION_KERNEL, NERVA_E2E_SYNC, NERVA_E2E_SYNC_DIR, NERVA_REQUIRE_SIGNED_SKILLS, NERVA_REQUIRE_REVIEWED_SKILLS, NERVA_SKILL_ENVIRONMENTS
tests: tests/test_h647_skill_guide.py, tests/test_h147_skill_manager.py, tests/test_h204_capability_hub.py, tests/test_hermes_skill_catalog.py, tests/test_h619_document_skill.py, tests/test_h332_skill_package_scan.py, tests/test_h346_mutation_ledger.py, tests/test_h345_skill_mirror.py
---
# Skills

A skill is a folder with written instructions for one kind of task. You call it by its name in a chat. When agents may use tools, Nerva also opens one by itself when the task fits.

## What it does

- **Lists what you have.** **Build → Skills → Skills** shows every installed skill with its text, what it still needs, and a switch. Five come with Nerva.
- **Switches a skill or a group of tools**, for every agent or for one. An opened row shows which tools it uses, who does the work, and which agents get it or why not. Off counts at once; on waits for your approval. The tab **Tools** holds the groups.
- **Finds what nobody uses.** **switch off the unused** shows the names first and leaves pinned skills alone.
- **Finds and installs more.** A catalogue of 185 skills is on your computer already; 152 of them can be installed. You can also add a GitHub repository or a website as a source, and that waits for your approval.
- **Checks a skill before it is placed.** **preview** reads all of it and writes nothing. A skill with a dangerous line is refused, and nothing overrides that. One that comes from a repository or a website always waits under **Pending skills** until you have read it.
- **Runs no code that you have not approved.** A skill with a program in it waits until you have read its files. Your approval counts for exactly those files; after an edit it waits again.
- **Helps you write one.** **new skill** makes the folder and the header. **learn a skill**, or **Teach skill** in the **More** menu of a reply, opens a form with the steps. Correct them, send the form, and approve the result under **Pending skills**.
- **Makes one from a document**, for the agents you name. You see the whole skill before it is used.
- **Keeps every change.** **Skill history** lists each install, edit, approval and removal, and can undo it. **Marketplace** keeps up to 20 earlier packages of a skill you published there.
- **Shares a skill with another hub.** The other owner reads it and approves it there. Until then it is only an offer.

## Example

Find a skill and install it, in a terminal:

```bash
nerva skills catalog --search meeting
nerva skills catalog install productivity/meeting-action-items
```

In a chat, type a slash and the name of the skill, then your text: "/meeting-action-items We ship on Friday. Dana writes the notes, Mark tells the customers." The skill tells the model to list the decisions and the tasks, each with its person, and to write "unresolved" where a person or a date is missing.

A skill from a document you already have. Here `runbook.md` holds a numbered list of three steps:

```bash
nerva skills document make runbook.md --agent jarvis
```

Nerva prints the whole skill and "package check: safe", then asks "Install exactly this skill and switch it on?". The three steps are the steps of the skill, and the text of the document lies beside it.

Look at what changed and take one change back. `ENTRY` is the long name at the start of a line of the list:

```bash
nerva skills history
nerva skills restore ENTRY
```

## Limits

- As shipped agents use no tools in a chat, so a skill is read only when you call it. Switch on `llm.tool_loop_enabled`, with a model that can call tools, and Nerva chooses one by itself.
- A message that calls a skill is answered only by a model on this computer; a cloud model is refused there. **Draft it for me** in the form needs one too. Without it you write the steps yourself, at most 20 lines.
- Switching on needs `NERVA_ACTION_KERNEL=1` in the file `.env` and a restart, because only then can Nerva ask you for that approval. The line also lets other steps that can be undone run without a request.
- A clean check is not a promise. It knows many dangerous lines, not every one, so read a skill from somebody else. Until you approve its text, Nerva treats it as information and not as your order.
- Of the catalogue, 39 skills carry programs. Installing one fetches its files from GitHub. Only its Python scripts can run, in a closed container without the network, and that needs Docker. Many of these scripts cannot do their work there.
- Nerva learns nothing by itself as shipped. With `cognition.enabled`, `cognition.review_enabled` and `llm.tool_loop_enabled` all on, it looks back after an answer and may propose a skill. Each proposal waits for you.
- Sharing is off as shipped. Both hubs need `NERVA_E2E_SYNC=1`, the same key, and a shared folder or an address. Nerva sends and fetches only when you say so.
- A skill you copy into the `skills` folder by hand is found after `/reload-skills` or a restart. An edit made with another program is not in the history until Nerva changes that skill itself.

## More

- [Write a skill](../SKILL_AUTHORING.md): the header, code, keys and files it may ask for
- [The skill catalogue](../SKILLS_CATALOG.md) and other sources
- [Skills in a chat](../chat-skills.md): several at once
- [Versions of a skill](../skill-versions.md): the check in detail, going back, publishing on GitHub
- [Share a skill between your hubs](../skill-sharing.md)
