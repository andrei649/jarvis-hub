# The Hermes skill catalog

Nerva ships the skills of Hermes Agent (MIT, `NousResearch/hermes-agent`) as an **inert
catalog**: they sit on disk, pinned to one upstream commit, and do nothing until you install
one. This is the page Hermes keeps for its `optional-skills` (`hermes skills browse --source
official`, `hermes skills install official/<category>/<skill>`), for Nerva.

How it is built and refreshed (the vendor script, the manifest, how a skill with code is
checked) is in [`docs/hermes/ADOPT_LANE.md`](hermes/ADOPT_LANE.md) → "Skills (slice 3)".

## What is in it (pin `9c0560f8`)

185 skills: 44 from Hermes's `skills/`, 141 from its `optional-skills/`.

| Kind | Count | What you can do |
|---|---|---|
| installable (`instruction`) | 125 | install, repair. Instructions and plain data (`.md`, `.txt`, `.yaml`, `.yml`, `.json`, `LICENSE`) only |
| carries code (`upstream_only`) | 55 | read, install, repair, for 39 of them. The files are fetched, scanned and wait for your approval ([below](#a-skill-that-carries-code)) |
| excluded | 5 | browse only, with the reason (HTML templates, or a reference over 256 KB) |

By category:

| Category | Skills | Installable | Carry code | Excluded |
|---|---:|---:|---:|---:|
| `creative` | 40 | 24 | 13 | 3 |
| `mlops` | 23 | 21 | 0 | 2 |
| `productivity` | 19 | 11 | 8 | 0 |
| `software-development` | 18 | 16 | 2 | 0 |
| `research` | 16 | 7 | 9 | 0 |
| `autonomous-ai-agents` | 11 | 10 | 1 | 0 |
| `finance` | 9 | 5 | 4 | 0 |
| `devops` | 8 | 6 | 2 | 0 |
| `security` | 6 | 2 | 4 | 0 |
| `web-development` | 5 | 2 | 3 | 0 |
| `apple` | 4 | 4 | 0 | 0 |
| `blockchain` | 3 | 0 | 3 | 0 |
| `email` | 3 | 3 | 0 | 0 |
| `mcp` | 3 | 1 | 2 | 0 |
| `media` | 3 | 2 | 1 | 0 |
| `gaming` | 2 | 2 | 0 | 0 |
| `health` | 2 | 1 | 1 | 0 |
| `payments` | 2 | 2 | 0 | 0 |
| `social-media` | 2 | 1 | 1 | 0 |
| `communication`, `data-science`, `dogfood`, `note-taking`, `smart-home` | 1 each | 1 each | 0 | 0 |
| `web` | 1 | 0 | 1 | 0 |

Of the 125, Nerva leaves out 12 by [its own decision](hermes/ADOPT_LANE.md#what-nerva-recommends-offers-and-leaves-out-h337),
so 113 can be installed, and of the 55 with code 16, so 39 can. 33 of the 185 are not offered. The tables above count kinds of file, not decisions.

The live numbers are the catalog's own: `nerva skills catalog` prints them on its first line,
and `GET /skills/imported` carries them as `hermes_catalog.decisions` (and the kinds as `counts`).

## The Skills page

**Build → Skills** (`/v2/console/skills`) does by form what the rest of this page
does by command. It is the owner's page: every read of a skill's files and every write needs
the admin token.

- **Find.** Search the installed skills by any words of the name, description, category or
  origin, and filter by category. Each skill has its own switch.
- **Switch, and see what it reaches.** See [below](#switch-a-skill-or-a-tool-group-for-everybody-or-for-one-agent).
- **Open.** The text of `SKILL.md` and of the supporting files, whether the model is offered
  the skill and why not, the values and files it still needs, its pin and whether its updates
  are held.
- **Edit.** Change `SKILL.md` or a supporting file, add one, remove one. **Check** shows the
  difference and writes nothing; **save** writes exactly what was checked. If the skill
  changed in between, nothing is written and the page says so. A skill that ships with Nerva,
  one that waits for your review, one with a link inside and one whose name cannot name a
  folder are shown and not edited. The page shows no file behind a link.
- **New skill** writes the header of `SKILL.md` for you. **Learn a skill** opens the same
  dialog as the chat: the steps you give become a proposal that waits for your approval.
- **Uninstall** first shows what still names the skill, then asks again. If the skill
  or what names it changed in between, nothing is removed. A copy is kept in
  `skills/batch-archive` under the hub's data folder, and the page repeats what still names the
  skill: those jobs, bundles and texts are yours to change.
- **Updates.** What `nerva skills check` says, with a button for each skill and one for all.
  A held skill is left alone. A skill you changed is not replaced until you ask for that one.
  A file you added or deleted counts as a change. When you do ask, a copy of each file that is
  replaced is kept. An updated skill from outside waits for your review.
- **Find new skills.** Search every source or one of them. **Preview** reads the whole skill at
  the commit its source names, checks each file against the listed digest, scans it and writes
  nothing. The scan reads every line of every text file, prose too, for text that reads like an
  instruction to the model and for commands the approval queue would call dangerous, also when
  they go on over several lines or stand in quotes, after a prompt or inside a sentence. A command
  that the terminal never runs, such as `shutdown` or one that writes over a disk, is a finding where
  it stands as a command, not in a sentence such as "reboot the computer". An address
  with look-alike letters and a hidden character in a line are findings too, as they are in the
  queue. Lines are put together as a shell would, and
  a script, a Markdown block and a paragraph are each read as one command too (one of over 16,000
  characters in pieces that overlap). A list with an argument a line is followed over 50 lines. A
  Python, JavaScript, TypeScript, Go or HTML file is read for its language's risky code, any other
  file for that of all five. A file or a Markdown block that says it is of another kind (Ruby, a
  Dockerfile), a file that is not text and one it did not finish are listed as not scanned whole.
  A sentence that only mentions such a command is a finding too. It also lists what the skill needs
  and what it mentions without declaring. A clean scan is not a promise.
- **Toolsets**, under the tab **Tools**. What each group of tools does, which of its tools this
  hub has, a switch, and a drawer with its settings and providers. A variable of the hub's
  `.env` is named and shown as set or not set; it is still changed in `.env`.

### Switch a skill or a tool group, for everybody or for one agent

The switch on a row counts for every agent. Open the row for the rest:

- the tools a skill's header asks for, or the tools of the group, and which of them ask for
  your approval;
- who does the work: this computer, or a service, with the one in use and what is still to be
  set up;
- each agent, whether a turn offers it to that agent, and if not, why. Choose whose turn it is:
  yours at the desk, a guest's, one from a channel, or a job with nobody there. The hub asks
  the code that a real turn runs, so the list and the next turn agree;
- a switch for each agent.

**Off counts at once**: from the next message for a skill, from the next tool call for a tool
group. A request that already waits for your approval does not run once its group is off. **On
waits for your approval.** The page names the task, and nothing changes until you have approved
it. Such an approval needs the Action Kernel (`NERVA_ACTION_KERNEL=1` in the hub's `.env`); without
it the page says so and nothing is switched. If you switch the same thing off again before you
approve, the approval does nothing, and the page marks it as out of date. Switching on
for every agent also takes back what was off for single agents and channels.

A switch only takes away. An agent's own `tools:` list, `llm.channel_tools` and the rules for
guests and jobs stay as they are, and no switch gives an agent what those withhold. While
`llm.tool_loop_enabled` is off no agent uses a tool in a chat; the **Tools** tab says so and lets
you change it. The switches are for Nerva's own agents. What another program may call through
Nerva's MCP server, and a tool you start yourself from a page or a quick command, are not
decided here.

**Many at once.** **switch off all shown** and **switch on all shown** take the skills that the
search shows, and **switch off the unused** those that nobody ran or opened in 30 days. Each
shows the names first. A skill that is pinned, that came to this hub within that time or that must
stay on is never among the unused, and one that is used while you read the list stays on. Switching
many on is one approval. Its card names as many as fit and says how many more there are; the page
names them all.

In a terminal:

```bash
nerva skills off weather --agent frigga
nerva skills off --toolset web --agent frigga
nerva skills on --toolset web --agent frigga      # asks for your approval
nerva skills list                                 # shows where each skill is off
```

To switch a skill on one channel only, use `--channel`, or **Trust → Skill switches**.

## Browse

```bash
nerva skills catalog                          # at most 100 rows, like `hermes skills browse`
nerva skills catalog --search mail            # slug, name, category, description or tags
nerva skills catalog --category mlops
nerva skills catalog --kind upstream_only     # the skills that carry code and are offered, with their files
nerva skills catalog --limit 20 --json
```

A browse shows at most 100 rows (Hermes caps a browse at 100 results a source; `--limit` takes
1–100) and says `showing N of M` when it cut the list. Each row says `install`, `installed`,
`code` or `excluded`, the keys the skill declares (`needs AGENTMAIL_API_KEY`) and whether its
text was flagged as instruction-like. In the HUD, the **Skills Import** panel lists the same
rows with a filter.

## Install

```bash
nerva skills catalog install email/agentmail      # or: agentmail, official/email/agentmail
```

Installing is an **owner action**: the admin token (`JARVIS_ADMIN_TOKEN`), through
`POST /api/skills/catalog/install`, or the panel's **install** button. It does **not** need
`DEV_MODE`, unlike every other skill import, because these bytes are pinned to one upstream
commit and checked file by file before every write: against `agents/vendor/hermes/MANIFEST.json`
(a difference writes nothing and answers 503), or, for a skill with code, against the digests in the
catalog. A user token
cannot install; `POST /skills/import` (any source, the catalog's included) keeps its
`DEV_MODE` gate.

The skill is copied into your skills folder through the importer's usual checks: the SKILL.md
validator, a folder of that name that you or another source wrote is left alone (409
`exists`), a name another skill holds is refused (409 `name_taken`). The install is recorded in
the intent log as `skill.install`. An installed catalog skill has no more trust than any
import: its text is read as data until you vouch for it, and a key it declares is offered to
the code tool only after that.

### A skill that carries code

```bash
nerva skills catalog install excalidraw           # the same command, or the panel's buttons
```

The catalog ships the sha256 of every file of these skills, not the files. **Read it** in the
Skills Import panel fetches them and shows each file, what the package check found, what the skill asks for,
which of its programs Nerva could run and which it never runs. Nothing is written.

Installing fetches the files again from GitHub, at the catalog's commit, and refuses:

- a file that is not the one the catalog names (422 `digest_mismatch`);
- a package the check calls dangerous (403 `scan_dangerous`, with the line). `--force` does not change that;
- a package your review could not show whole, or with a file that would run inside the hub (422
  `package_too_large`, `package_unsafe`), or with a file that is not text (422 `invalid_skill`).

What is installed waits in **PENDING SKILLS**, with the text of every file. Until you approve it no model is
offered the skill and none of it runs. After that its Python scripts run only in the
[closed container](#skill-sources-taps-and-setup-values), which has no network and only Python's own library. The
reason beside each skill says whether one of its scripts is content with that. What a script writes is gone when it ends. Shell and JavaScript files are never run by Nerva.
Change a file and its scripts stop until you approve the files again. An update or a repair replaces the
whole folder, keeps a copy of the old one, and needs your approval again; a file you added counts as an edit.

## Repair

```bash
nerva skills catalog repair agentmail             # put back deleted files
nerva skills catalog repair agentmail --force     # also replace files you edited
```

Hermes's `repair-official --restore`. The install recorded the sha256 of every file it wrote;
a repair compares the folder with that record and:

- restores every **deleted** file from the vendored bytes;
- **refuses** (409 `local_edits`, with the list of files) when a file was **edited**, or when
  the catalog's newer version has a file where you added one of your own, unless
  you pass `--force` (HUD: **replace my edits**), which first keeps a copy of each file it replaces
  in `<data root>/skills/catalog-repair-backups/<skill>/<time>/`;
- answers `intact` and writes nothing when every file matches;
- brings the skill up to the catalog's commit when the catalog moved since you installed it.

Any other file you added to the folder is not the catalog's and is not touched. A link, a folder
where the catalog has a file, or a file where it has a folder is not replaced, `--force` or not
(409 `not_plain`): move it out of the skill's folder first. A skill the catalog
did not install (your own, another source's import, the older network import of Hermes) is
never repaired (409 `not_from_catalog`); one that is not installed answers 404
`not_installed`. Installing a skill that is already installed is a repair without `--force`,
so it never overwrites your edits. Each repair that writes is recorded as `skill.repair`.

A skill that carries code is repaired as a whole ([above](#a-skill-that-carries-code)): its files are fetched
again, so it needs GitHub, a file you added counts as an edit, the copy of the old folder is in
`<data root>/skill-update-backups/<skill>/`, and a repair that moves it to a newer version is recorded as `skill.update`.

## See what you changed, move a skill set, add a source

```bash
nerva skills diff agentmail                       # unified diff of your copy against stock (offline)
nerva skills snapshot export skills.json          # the installed skill set, to a private file
nerva skills snapshot import skills.json --dry-run
nerva skills snapshot import skills.json          # asks first; --yes when not on a terminal
nerva skills tap list
nerva skills tap add owner/repo --commit <40-hex sha> [--path skills] [--trust community|trusted]
nerva skills tap add https://docs.example.com --kind well-known   # a website's own skill list
nerva skills tap add https://example.com/SKILL.md --kind url      # one skill at an address
nerva skills tap add owner/repo/skill --kind skills.sh            # one skill skills.sh lists
nerva skills tap add owner/skill --kind clawhub                   # one skill published on ClawHub
nerva skills tap refresh owner--repo              # after you accept the card; declined or expired: add it again
nerva skills tap remove owner--repo
nerva skills search mail                          # every trusted source, ranked
nerva skills search mail --registry skills.sh     # ask a public registry (your words go to it)
nerva skills inspect agentmail --from hermes-catalog
nerva skills install lint --from owner--repo      # lands quarantined
nerva skills check                                # installed skills behind their source
nerva skills lock [--json]                        # what each of them is locked to
nerva skills update [name ...] [--force]          # move them to that commit, in place
nerva skills update lint --commit <40-hex sha>    # move one pinned skill to a commit you name
nerva skills opt-out lint                         # hold a skill at its commit (opt-in undoes it)
nerva skills list-modified                        # stock skills you edited
nerva skills reset agentmail                      # = catalog repair --force
```

Hermes's `skills diff`, `skills snapshot export|import` and `skills tap add|list|remove`
(H025), plus `search`, `inspect`, `install`, `check`, `update`, `list-modified` and `reset`
(H024; `update` never forces past your edits). `diff` and `list-modified` judge your edits against what the install recorded writing (the
same record `repair` uses), never against a newer stock copy: a skill you did not touch is
never "edited" after an upgrade, and what stock changed since is shown apart as "behind".
Nothing is written. `update` leaves a skill you edited (or added or deleted files of) alone unless
you pass `--force`; `reset` asks first (or `--yes`).

A tap or import-pin skill (H024) is updated through `POST /api/skills/taps/install` with
`update: true` and the commit you saw installed. It crosses the same two `skill.install`
checks and the same governed, digest-checked fetch as its first install. The hub then swaps
the whole folder. The new version is quarantined: its old signature and approval are gone and
you review it again in **Pending review**. Its install id stays, so your pin, its usage and
the setup values you stored for it stay with it. Look at what the new version asks for before
you approve it. The replaced folder is kept byte for byte under
`<data>/skill-update-backups/<skill>/`, and the command prints where. These copies are not
pruned. A failed fetch or write leaves the installed folder as it was. If the hub is killed in
the middle of the swap, the skill can be missing; the next start puts the old folder back.

The repository decides which tap updates a skill, not the name you imported it under. A skill
imported as `openclaw` or with a pin of your own is updated by a tap of the same repository. A
folder that came from another repository is refused, also with `--force`. When the tap now has
that name in another folder of the repository, it can be another author's skill: the update
names both folders and needs `--force`. To move a tap to a newer commit, remove the tap, add it
at that commit, accept the card and run `nerva skills tap refresh`. The installed skills stay in
place meanwhile.

A tap lists one folder of a repository, at most four levels deep and never the root, at most 100
skills of it, each with a SKILL.md and at most 16 references. A pin you import yourself can name
a skill outside those limits. `nerva skills update NAME --commit SHA` moves a skill that came
from a tap or a pinned import, and needs no tap (`POST /api/skills/imported/update`). The
repository is the one the install recorded. The hub reads the skill's own folder at that commit
through governed egress, records the digest of each file, and then does the same checked import,
swap, copy and review as above. An older commit works too. A skill of the
built-in import pin leaves that pin this way and follows its repository from then on. If the skill
moved to another folder, name that folder with `--path FOLDER` and `--force`. When a tap of the
repository is at another commit, the next `nerva skills update` without names moves the skill
there unless you opt it out, and the command says so. The limits here are those of one pin:
64 references, 8 MB a file, and file names under `references/` made of letters, digits, dots, dashes
and underscores that start with a letter or a digit. A skill with another file name there, such as
`.gitkeep` or `my rules.md`, stays at its commit.

Without an active tap the hub knows no newer commit of a repository. `check`, and `update`
without names, list such a skill as not checked, with a command to use.

`opt-out` takes installed catalog, tap and import-pin skills by name; without a name it lists
them. The hub keeps the choice on disk and refuses every update from its source, and
one to a commit you name, with 409 `opted_out`, also with `--force`, until `opt-in`. Restoring a
deleted file at the same commit is a repair and still works. A marketplace install is not such an
update: it can still replace a skill you installed or published there. The choice belongs to that
install: remove the skill, install it again, and it starts opted in.

A snapshot records each catalog, tap and optional skill with its commit and the
sha256 of its SKILL.md. Your own skills, and pinned skills that are at another commit than their
tap or in a folder no tap can list, are named as not exported. Importing one only
*requests* a missing tap (your approval card, never trusted by the file), installs each skill
through its own owner route one at a time, waits on taps whose card is still open, skips a
source that is at another commit on this hub, and checks every installed SKILL.md against the
snapshot. For a GitHub source `tap add` only queues the card; nothing is fetched until you accept
it. Skills of a website or a registry are named as not exported: a snapshot file holds GitHub
sources only.

### Websites and registries as sources

A website or a registry has no commit, so the hub pins what it serves (H335). `tap add --kind ...`
reads the source once, through the same governed egress as every other fetch and only on the
hosts of that kind, and the approval card names a *snapshot*: one sha256 over the source's
address and the address and sha256 of every file an install could take. After you accept the card
you search, preview, install and update from it like from a tap; there is no refresh to run first.
Each file is fetched again at that moment and taken only when its sha256 is the approved one.

| `--kind` | What the hub reads |
|---|---|
| `well-known` | the list a site serves at `/.well-known/agent-skills/index.json` or, when it has none, `/.well-known/skills/index.json`. A digest the list states must match. Skills packed as an archive are refused. |
| `url` | one SKILL.md, and the files under `references/` its text names and the site has |
| `skills.sh` | the skill skills.sh lists, from its GitHub repository at the commit the default branch is at now |
| `clawhub` | the latest version that owner published on ClawHub |

When the source serves something else later, `tap refresh ID` says so, an install or update of a
changed file is refused, and what you installed stays as it is. To take the new state, remove the
source, add the address again and accept the new card; then `nerva skills update`. With
`--snapshot SHA256` the hub asks for your approval only if the source still serves exactly that.

Anyone can publish on skills.sh and ClawHub, so their skills are always `community`. A registry
search trusts nothing and stores nothing: it prints the `tap add` command for each result. What
the limits of a tap are holds here too: at most 100 skills, 16 references a skill, 256 KB a file.
Code is named and never copied. Addresses are https with a public host name, and a redirect is not
followed.

### The lock

The hub records what it installs in the skill ledger: the source, the commit or snapshot, the path
and the sha256 of every file. The digest of each ledger line is in the hash-chained audit log. This
is the lockfile; `nerva skills lock` and `GET /api/skills/lock` print it. The `manifest.json` in the
skill's folder says the same, but any program can change that file. So an update of a tap, website,
registry, import-pin or catalog skill compares the two before it fetches or writes anything, and so
does the repair of a catalog skill:

- **locked**: they agree, and the update goes on.
- **changed**: another program changed the record in the folder. The update is refused, and
  `--force` does not help. Remove the skill (uninstall it on the Skills page, or discard it while it
  waits for your review) and install it again.
- **not locked**: the hub has no record of installing it: it was copied in by hand, or installed
  before the ledger was kept. The refusal names the source the folder claims; `--force` updates
  from there, keeps a copy and records it from then on.
- **not confirmed**: the audit log does not have the line. That happens to an install older than
  the audit log's retention (365 days unless you change it), and to a line that was added by
  someone else. `--force` works as above. When an older line that the audit log does confirm says
  something else, the record counts as changed.

Your edits of the skill's own files are not a changed record: they refuse an update as before, and
`--force` replaces them. Undoing an update from the history takes the lock back with the files. A
skill installed from the marketplace has versions of its own and no entry here.

## What it does not do

- It gives a skill's script no network and no extra packages, so many of these scripts cannot do
  their work here. You can read them, and run a copy yourself.
- 16 of the 55 skills with code are left out by decision, with the reason in the list.
- There is no uninstall verb here: remove the folder, or use the skill batch delete.

## Two official pins, on purpose

Nerva reaches Hermes's skills at two upstream commits, and the HUD says which one each row uses:

| Source | Pin | Why this pin |
|---|---|---|
| `hermes-catalog` (this catalog, offline) | `9c0560f8` (main, 2026-11-10) | The Adopt lane vendors one main-branch commit for every slice (providers, skills, MCP manifests); `agents/vendor/hermes/NOTICE.md`. |
| `hermes` (the network import, `POST /skills/import`) | `v2026.8.31` = `29112bef` | `hermes_pin_v2.json` must name a **release**: its loader refuses any other tag, and each page in `docs/skills/hermes/` cites it. |

They are not aligned because the catalog commit is not a release, and moving the import pin to a
main-branch commit would drop that guarantee; moving the catalog back would drop two months of
upstream fixes. `GET /api/skills/taps` measures the gap on the two records
(`pin_alignment`): of the 190 skills the import pin lists, 87 have byte-identical SKILL.md in the
catalog, 68 changed and 35 are not in it (renamed or removed upstream). When Hermes cuts a release
at or after the catalog commit, both can move to it together.

## Skill sources (taps) and setup values

**Taps** (`GET /api/skills/taps`, HUD → Skills Import → Skill sources) list every source the owner
trusts: the two official ones above (built in, cannot be removed) and GitHub repositories the
owner added.

- **Adding a tap** (`POST /api/skills/taps`, admin) takes `repo`, an exact 40-hex `commit`, a
  `path` (default `skills`) and a trust level (`trusted` or `community`; `official` is the
  built-ins' alone). It only queues an approval card at the irreversible tier, with the source
  URL on the card. Nothing is fetched or searchable until a person accepts the card. A branch or a
  tag is refused: a tap moves to another commit only by remove + add.
- **Refresh** (`POST /api/skills/taps/<id>/refresh`) reads the repository's tree and each
  `<path>/<skill>/SKILL.md` (and `references/`) at that commit, through the governed egress client
  (the kernel's `plugin.egress` for every request, only `api.github.com` and
  `raw.githubusercontent.com`, no redirects, 8 MB a refresh, 100 skills a tap). Entries that fail
  (an unsafe name or path, an invalid SKILL.md, a `name` that is not its folder) are listed as
  refused and are never installable.
- **Search** (`GET /api/skills/taps/search?q=`) covers every active source, ranked official >
  trusted > community.
- **Install** (`POST /api/skills/taps/install`, admin) hands the tap's pin (commit, path,
  sha256 of the SKILL.md and of each reference) to `POST /skills/import`'s own import: the bytes
  are fetched again at that commit and checked, `skill.install` is crossed before and after, and
  the skill lands quarantined pending your review. Code in a tapped skill's folder is not copied.

**Setup values** (`GET /api/skills/setup/<skill>`, HUD → Skill setup). A skill may declare the
environment variables it needs (`required_environment_variables`, `setup.collect_secrets`). The
panel lists which are set (stored for this skill, or in the hub's environment) and which are
missing; a value set there is stored encrypted, never shown again, never placed in the hub's
environment, and handed only to that skill's own commands and scripts, for the install you set it for. It never
reaches the code interpreter (`execute_code` runs code the model writes; it keeps reading only the
hub's `.env`), and a skill's error text is scrubbed of it (as is, URL-encoded, base64). Another
skill that later takes the same name does not get it, and removing the skill clears it. A runnable
skill with a required value missing refuses to run and says which. Managed provider keys and
control names (`PATH`, `JARVIS_*` …) cannot be set for a skill; the panel says only that they are
reserved, not whether the hub has them.

**Credential files.** A skill may also declare files it needs (`required_credential_files`: an
OAuth token, a client secret). Nerva looks for each one only in that skill's own folder inside the
hub's credential directory: `security/skill-credentials/<skill>/` under the hub's data folder
(`credential_folder` in the setup view gives the full path). You put the file there yourself; the
hub never writes, moves or deletes one, and removing the skill leaves your files in place. A file
counts only as a regular, non-empty file, with no link or junction on the way. The check is presence
only; the hub reads the content for one purpose, a run of that skill's own script (below). A declared path that could
point outside the skill's folder (an absolute path, a drive, `..`, a backslash, `~`) is refused
and never looked up, so that skill cannot run until its author fixes the path. While a declared
file is missing, the setup view lists it under `missing` and `credential_files` and says the skill
is not ready, `skill_view` tells the assistant which file is missing, and a runnable skill refuses
to run, naming the file and the folder (a refused path is only counted, not repeated). A guest
turn does not run such a skill unless you shared it, as for setup values.

**A skill's own scripts.** A Python file a skill ships under `scripts/` can run in a closed Docker
container: no network, a read-only filesystem, the skill's files at `/skill` as the working folder.
It is given the values stored for that skill as environment variables, and the credential files the
skill declares, in the folder `$NERVA_SKILL_CREDENTIALS` (`$HERMES_HOME` names the same folder).

- **You run one** under **Skill setup** on the Skills page, which lists the scripts, what each is
  given and what stands in the way (`GET /api/skills/scripts/<skill>`, `POST …/run`, admin).
- **An agent asks** with the `skill_run` tool. Each run is an approval card with the skill, the script,
  every argument, the names of the values and files it is given, and the fingerprint of the skill's
  files. If the files, the names of the stored values or the declared files are different when it is
  about to run, or a card does not name all three, that card does not count. An agent the skill is not
  for (`agents`) is told that there is no such skill, and no card is made.
- **Only files you approved run**, or those of a skill that ships with Nerva. After an edit the script
  waits for your review again. A clean package can be used as a page without an approval; its scripts
  cannot run until you approve its files, which the same place offers.
- **What is not given.** A variable that is set only in the hub's own environment was not set for this
  skill: when the skill requires it, the run refuses and says so. All credential files together may
  hold 128 KiB.
- **What it prints comes back** to you or to the agent that asked, up to 50 kB of each stream, with
  the values and the strings of the credential files replaced by `[REDACTED]`, also URL-encoded,
  escaped, in hex or in base64. A value of fewer than 4 characters, or a string of fewer than 8 in a
  file or in a value that is a JSON document, is left as it is. A script written to disguise a value
  can still print it, so read a script before you approve it.
- **Without Docker it does not run.** There is no way to run one on the host. The container has the
  Python of the sandbox image and its standard library, nothing else, and stops after
  `security.sandbox_timeout`. A script that has to reach a service cannot do so from there.
