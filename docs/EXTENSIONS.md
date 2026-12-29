# Declarative extensions, and how one becomes callable

S1 (HA-4i) supplies the data-only authoring contract and read-only diagnostics.
**S2 adds the part that makes a declaration real:** an owner consents to exactly
what a descriptor declares, the declared surface is proved from inside the existing
acquisition sandbox, and only then do its tools appear on the tool surface.

The rule the whole design hangs on: **the host never imports third-party code, and
never trusts a declaration it has not seen the code make from inside the sandbox.**

**S3 adds the other half a declaration can ask for:** an extension may be *told* that
something happened. What it still cannot do is act on it — see "Watching, not hooking"
below, which is the most important section on this page.

Declared commands now bind to the shared chat registry after isolated activation.
They are owner-only and run in the same sealed sandbox as tools. Extensions do not
receive a host `ctx` capability object and cannot override a core command or tool. The acquisition pipeline
remains the only authority for signed packages, quarantine, approval, promotion and
revocation — an extension **is** an acquired package, so there is deliberately no
second store, no second signing key and no second sandbox it could arrive through.

## The four gates

An activation crosses all four, in order, and each refuses on its own:

| gate | refuses |
|---|---|
| **enabled** | the acquisition runtime is off |
| **consent** | the owner never agreed, or agreed to a *different* declared surface |
| **signature / attestation** | unsigned, unknown package, wrong sandbox image, wrong version, source bytes that moved since signing |
| **isolated registration** | the code registers a surface that is not the one declared |

Consent and the package signature are re-read on **every dispatch**, not remembered
from activation: withdrawing consent or swapping the package underneath a live
extension refuses the next call without anyone having to deactivate it first.

## Describe and check an extension

Save a UTF-8 JSON descriptor, for example `boats.json`:

```json
{
  "manifest_version": 1,
  "api_version": 1,
  "id": "boats",
  "version": "1.0.0",
  "capabilities": ["tools", "commands", "events.observe"],
  "tools": ["summarize"],
  "commands": ["boats_summary"],
  "events": ["tool.completed"],
  "requires": {"extensions": {}, "python": {}}
}
```

```console
nerva extensions doctor boats.json --json
nerva extensions doctor base.json boats.json
```

The doctor is offline and reads only the named descriptors plus installed Python
distribution metadata. Exit 0 means the declarations and exact dependencies check
out; it does not grant trust or enable execution. Exit 1 reports malformed input,
collisions, cycles, missing dependencies or version mismatches. Dependencies are
checked in this interpreter, not in any future sandbox image. Nothing is installed.

Both version fields must be integer 1 (`api_version` is the [host API](#the-host-api-version-1-h566)). Every field in the example is required.
An extension that adds a messenger also has `channels`; see [Add a messenger](#add-a-messenger-h091).
The optional `command_requires_args` list may name only commands declared in
`commands`; absent or empty means no commands have this metadata. Other
unknown fields, JSON duplicate keys, executable hooks, source paths and URLs are
refused. Files are capped at 64 KiB; a batch at 128 extensions; each declaration
or dependency category at 64 entries. Names use lowercase letters, digits and
underscores, start with a letter and contain at most 64 characters. Package versions
use `major.minor.patch` with an optional bounded prerelease/build suffix. Python
requirements use exact numeric versions with optional a/b/rc/post/dev suffixes;
range expressions and direct URLs are unsupported.

`boats.summarize` is the qualified tool declaration. Commands cannot collide with
the core command registry or another descriptor in the batch. Capabilities must
exactly match non-empty declaration categories. Events are those of the table under
[Events and exactly what they carry](#events-and-exactly-what-they-carry). Only activated, consented sandbox observers receive
events; descriptor inspection alone delivers none. Extension dependencies are exact versions, sorted before
dependents; cycles fail the batch, and missing or failed dependencies propagate to
dependents. `validate_registration` is what S2's activation compares the isolated
registration against — validating a descriptor still registers nothing and authorizes
no dispatch, so a clean `doctor` run is not permission.

## The host API, version 1 (H566)

What an extension can count on is one contract with a number, `api_version`. This is version 1:

```console
nerva extensions api           # what this Nerva gives an extension, for a person
nerva extensions api --json    # the same as docs/extension-host-api-v1.json
```

[`extension-host-api-v1.json`](extension-host-api-v1.json) is the published contract. Both come from the code that
keeps it, and a test fails when the file and the code differ.

| Nerva calls | with | reads back |
|---|---|---|
| `register()` | nothing | the declared tools, commands, events and channels; exactly the ones in `extension.json` |
| `call(tool, payload)` | `<id>.<tool>` and an object | any value that JSON can hold |
| `command(name, args)` | the command and the text behind it | a text |
| `on_event(event, payload)` | a declared event and its fixed fields | nothing |
| `channel(name, step, data)` | one step of a messenger, see [Add a messenger](#add-a-messenger-h091) | what the step asks for |

Each call is a new Python process in a sealed container, with the arguments in that order. Nothing is kept from one
call to the next. The code may import only the modules that the contract lists, and has 30 seconds, 128 MB, 64 KiB
of input and 32 KiB of output. It never gets the network, a file of this computer, a key or an object of the host.

### What may change

- **Inside version 1 Nerva only adds:** a field of the descriptor that may be left out, an event, a field of an
  event, a module, a higher limit. Your code should skip what it does not know in a payload.
- **What takes something away needs version 2:** a handler with other arguments, a field that is gone or newly
  required, a lower limit, another reason for a refusal. A test compares the contract with the one of the first day.
- **Version 2 comes beside version 1, not in its place.** `supported_api_versions` in the contract says which ones
  this Nerva takes. An extension for one that is not in the list is refused before anything of it runs, with
  `unsupported_api_version`. When a version is to leave the list, the changelog says so at least two releases before.

## Declarations in installed Python distributions

A Python distribution can declare an extension through the `nerva.extensions`
entry-point group, which Nerva reads from installed metadata **without importing it**:

```toml
[project.entry-points."nerva.extensions"]
boats = "nerva_boats:extension"     # the descriptor is nerva_boats/extension.json
```

```console
nerva extensions doctor --installed --json
```

The doctor reads `entry_points.txt`, `RECORD` and that one JSON file. The descriptor
must be listed in the distribution's `RECORD`, must be a regular file (a symlink is
refused), must be at most 64 KiB, and its `id` must equal the entry-point name. A bad
entry is reported with its reason and skipped on its own. `EntryPoint.load()` is never
called. A declaration found this way grants nothing and makes nothing callable: code
runs only as a signed acquired package.

## Inspect acquired packages

```console
nerva extensions list --json
```

This calls user-guarded `GET /api/plugins/extensions` using the normal CLI hub
configuration and user/admin credentials. Missing hub composition returns 503;
disabled acquisition or an uncomposed package store gets a named status. The endpoint
accepts no local paths. Reading never calls `ensure_promotion`, installs a package,
runs a backend or creates acquisition stores. The existing public `/plugins`
response does not expose this acquisition projection.

For `extensions list`, exit 0 means inspection succeeded, including explicitly
disabled/uncomposed states. Unreadable or oversized registries, failed active-package
integrity, unknown failure states and malformed responses return exit 1. Hub/auth
failures use the normal CLI connection and authorization exit codes. JSON output
preserves a valid diagnostic report even when its inspection failed.

An acquired entrypoint is projected as a declaration from its existing manifest.
Active records undergo the package store's existing signature/integrity check;
tampered and revoked records advertise no callable handlers. A row reads
`execution_available: true` only when that record is signature-verified and currently
activated in this hub's runtime. `callable_tools` and `callable_commands` are checked
separately: a command namespace collision can remove command callability while valid
tools remain available. Exact live manifests supply declared commands, required
arguments and observation events. Inspection reads an already-composed runtime and
never composes one. `signature_verified` does not prove approval or sandbox availability:
`approval_verified` remains false and `quarantine_state` is `not_inspected`. Package
paths, source code, signatures, receipt content and signing keys are not returned.
The projection does not change persisted state.

Build → Extensions and the mobile Status screen's collapsed Extensions
section display this read-only inspection. Mobile reads only after the section opens;
closing it or changing connections discards the snapshot. Both views distinguish
manifest declarations, currently callable handlers, signature verification and approval.
Failed refreshes hide old results. Existing acquisition screens retain their package
lifecycle functions. No native UI injection, install-from-Git surface or raw-shell
lifecycle hook is included. Live browser/device acceptance remains unverified.

## Consent: agree to a surface, not to a name

Each activation also pins the exact persisted consent grant. Repeating an unchanged,
unrevoked grant preserves it; revoking and granting again requires explicit reactivation.
Pending registration and tool/command replies cannot reuse the older grant. Consent
mutations are serialized across processes; inspection remains read-only. Deactivation
also invalidates pending registration and waits for existing tool retirement before a
replacement exposes its bindings. These paths have offline regression coverage. The
sandbox-isolation CI job runs the owner's whole path (install, decline a capability,
activate, a changed manifest, restart, revoke) against a running hub with a real Docker
container; Windows acceptance remains a separate check.

```console
nerva extensions doctor boats.json          # what does it declare, and is it well formed
nerva extensions consent boats.json --preview   # the consent screen; records nothing
nerva extensions consent boats.json         # the screen, then "Agree to exactly this? [y/N]"
nerva extensions activate boats.json        # prove it in the sandbox; its tools go live
nerva extensions consent boats.json --revoke
```

### The consent screen and the capability registry (H570)

Every capability a descriptor may declare has one entry in
`agents/core/extensions/capabilities.py` (`CAPABILITY_REGISTRY`): a title, the risk
sentence the owner reads, and the host mechanism that enforces it. A test pins the
registry to the parser's vocabulary, so a capability without a risk sentence cannot
ship. The guardian approval events carry an extra sentence because they carry masked
excerpts of the command under review.

| capability | the owner reads |
|---|---|
| `tools` | the assistant may call the extension's code with arguments from the conversation; it runs sealed (no network, host files or credentials) and its output reaches the model fenced as untrusted data |
| `commands` | the owner can run the extension's code by typing its slash commands; owner-only, never replacing a core command, replies sanitized |
| `events.observe` | the extension is started once per delivered event with fixed summary fields; nothing it answers is read |
| `channels` | people you let in can write to the assistant through this messenger, and the answers go to the service it names; Nerva makes the requests, the code never sees your key, and it stays off until you turn it on |

Hermes' `tools.override` and `llm.*` capabilities have no
Nerva counterpart because the parser refuses the surfaces they would unlock: an
extension cannot override a core tool, a core command or a model call.

`nerva extensions consent` first asks the hub for the screen (`"preview": true` on the
same route records nothing), prints every capability with its risk sentence, the exact
tools, commands and events, and — when the owner agreed to a different surface before —
each added and removed declaration. Only then does it ask `Agree to exactly this?`.
Without a terminal it refuses with `confirmation_required` unless `--yes` is given:
a pipe never agrees. The risk sentences come from the local checkout; only the state
and the diff come from the hub, and each diff item is shape-checked before printing.

Consent is recorded as the **SHA-256 of the declared surface** — capabilities, tools,
commands and events — not as a boolean against the extension id. Agreeing to "the
boats extension" would be agreeing to whatever boats declares next. So an update that
declares one more command reads as `changed`, with the difference, and is refused
until the owner agrees to the new document. The extension's *version* is deliberately
not in the digest: a bugfix that declares the same surface is the same agreement, and
re-asking on every patch is how an owner learns to click through a consent screen.

### Leave a capability off

You can agree to part of what an extension declares. Name each capability to leave
off; everything else it declares is granted:

```console
nerva extensions consent boats.json --decline events.observe
nerva extensions activate boats.json
```

The screen marks each declined capability `(declined: stays off)` and ends with
`Left off: ...` before it asks. The CLI refuses a `--decline` that names a capability
the descriptor does not declare, one that leaves nothing to grant, or one combined
with `--revoke`, and sends nothing. The route takes the same choice as
`"capabilities": [...]`, the ones to grant, and only on a grant: with `preview` or
`revoke` it answers `capabilities_only_when_granting`.

The extension's `register()` must still return its whole declaration, so a partial
grant proves the same code as a full one. Activation then exposes only the granted
part. A declined tool is not on the tool surface. A declined command is not
registered, and a restart does not restore it. A declined event is never delivered.
`nerva extensions list` reports only granted handlers as callable.

A partial grant records the whole document you reviewed and the part you agreed
to. Any later change to the declaration asks again, even one that drops what you
declined. Changing which capabilities you grant is a new grant: a running activation
refuses its next call until you activate again. Running `consent` again without
`--decline` shows `You agreed before to all of this except: ...`, so agreeing cannot
widen the grant unnoticed. A hub that predates partial grants reads one as
`changed` and activates nothing.

Consent defaults to off and **fails closed**: a missing, unreadable, oversized,
symlinked or wrong-version consent store reports `not_granted`. There is no "unknown"
state, because a runtime cannot act on one. A partial grant whose fields are missing
or malformed grants nothing.

`--revoke` withdraws consent *and* takes the extension's tools off the surface in the
same call, with in-flight calls cancelled. The activation is dropped even if
unregistering fails — an extension the owner took back must not stay callable because
a removal raised.

## What an extension package looks like

An extension is a signed acquired package whose `main.py` exposes two functions:

```python
def register():
    # Declaring is data. There is no `ctx`, and no arguments: this function gets
    # nothing from the host, and every effect goes back through a governed kind.
    return {"tools": ["boats.summarize"], "commands": [], "events": []}


def call(tool, payload):
    return {"summary": payload["text"][:80]}
```

`register()` runs in the sealed container and must return **exactly** the manifest's
declared sets — qualified tool names (`<id>.<tool>`), commands and events. Declaring
one surface and registering another activates nothing; that mismatch is the attack the
sandbox round trip exists to catch, and it is why activation is not a file read.

`call(tool, payload)` receives the qualified name. The sandbox checks the name against
a fresh `register()` before calling, so a tool the extension no longer declares is
refused (exit 97, reported as `tool_not_declared`) even if the host's view were stale.
Anything the extension prints is swallowed; only the result envelope is read, so an
extension cannot forge a result by printing one.

## Install an author's extension (H566)

[`docs/examples/extensions/tide_notes`](examples/extensions/tide_notes/README.md) is a whole extension to start
from: a tool, a command, an observer and tests, without a line of Nerva's code.

An author ships a folder with three files — `extension.json` (the descriptor),
`main.py` (`register()` plus `call`, `command`, `on_event` and/or `channel` for what it declares)
and `test_extension.py` (a unittest module that calls a handler and asserts). Or a
Python distribution ships the same three files beside the descriptor it declares under
`nerva.extensions`, listed in its `RECORD`.

```console
nerva extensions install ./boats            # or: nerva extensions install --installed boats
nerva approvals accept 42                   # the card the install printed
nerva extensions consent boats/extension.json
nerva extensions activate boats/extension.json
```

`install` reads the files locally and sends them as text (`POST
/api/plugins/extensions/install`, admin; the hub never reads a path from a request).
The hub then runs the acquisition pipeline, unchanged, refusing at the first step that
fails:

1. **static checks** — the generator's own rules: stdlib allowlist, no file, process,
   network, dynamic import or `__` introspection, no `SystemExit`/`exit`/`quit`, no secret
   or personal data, a real `register` and one handler per declared capability, a test
   that asserts; and an id that is not a name the hub owns (any registered tool that is
   not an acquired package's, the tool-search bridge names, the core commands — read from
   the live registries, checked again when the card is applied);
2. **quarantine** — an encrypted record whose package hash binds the source, the tests,
   the descriptor and the version the package will install as;
3. **sandbox verification** — in the acquisition profile's sealed container: the
   author's tests, then a system-owned contract that `register()` returns exactly the
   declared surface (it must exit 0 *and* print a marker with a nonce chosen for that
   run), then the same contract with `register` replaced, which must fail;
4. **proposal** — the verified receipt crosses the `skill.install` kernel gate;
5. **the card** — an `extensions.install` card at the irreversible tier showing each
   capability's risk sentence, the tools/commands/events, the service, kinds and keys of a
   messenger, the sha256 of `main.py` and of
   the tests, the owner-asserted provenance, and everything the install removes (the
   package it replaces and any generic acquired tool of that name).

Nothing is installed until a person accepts that exact card: a machine decider, an
edited card, a payload that moved, a replayed card and a card for an unknown proposal
are refused. A newer card for the same extension supersedes older waiting ones, a card
is refused if the installed package changed since it was computed (no silent
downgrade), and a card that is no longer waiting expires with its proposal. Acceptance
records the permanent owner decision and runs the existing
install (receipt re-check, signing, rollback archive). The signing key is made once, on the
console's **Build**, **Acquisition** page. If it is lost while something it signed is
there, the page names the folder to put back and makes no other. A card accepted without a
usable key installs nothing and says so; ask for the extension again once the key is there. The package installs as the
descriptor's version and with provenance `owner-submitted`, which is never registered
as a generic acquired tool: **installing grants nothing**, and the extension's surface
appears only after `consent` and `activate`.

After the install, `consent` and `activate` take the id of the extension as well as its file
(`nerva extensions consent boats`): the hub keeps the descriptor beside the package and gives it out
only while it hashes to what the hub signed.

## Install one from a Git address (H148)

```console
nerva extensions install --git https://github.com/acme/boats --path extensions/boats
nerva extensions install --git acme/boats --ref v1.2.0 --preview   # read it, ask for nothing
nerva extensions update boats                                       # read the same address again
```

The same is on the desktop, under **Build**, **Extensions**. The repository holds the three files of an author's
folder, at its top or in a folder that you name with `--path`. Any public Git server that speaks protocol version
2 over HTTPS will do; `owner/repo` is short for GitHub.

You see, before anything is asked for: the commit, what the extension declares with each risk, and all of its code,
with every character that a screen hides or reorders written out as `\uXXXX`. The first of the static checks run on
it at once, so what cannot be installed says so there. Your yes then sends the commit and the sha256 of all you
saw. The hub reads that commit again, refuses anything else, and hands it to the pipeline above: sandbox, card,
signature. An address is never a direct install, and an approval card stays the only way in. The card names the
address, the commit and the folder as the hub's own finding.

What it says is where the code was served. It does not say who wrote it, and a Git server may serve, under the
address of a repository, a commit out of somebody's copy of it. No signature of an author is checked: "signed" is
the hub's own signature on the bytes you accepted.

How it is read (`agents/core/extensions/git_read.py`): no `git` program, no checkout, no hook, no submodule, no
filter. The hub asks for one commit with its folders and then for the three files, and checks each object
against the name that Git gives it. Every request goes through the Action Kernel (`plugin.egress`) and the
**Network monitor** as `extension-fetch`, to the one host of the address. That host has to be public: for a Git
server on your own network give Nerva the folder. No name or password goes out, so a private repository cannot be read,
and a redirect is not followed. A link in place of a file, a file over 64 KiB and a commit with more than 32 MiB of
folders are refused.

`update` without a folder reads the address again: the branch or tag you named the first time, or the default one.
An extension that was installed at a commit has no branch, so say `--ref`, or it reads the default branch. It
shows and asks like the first time, and refuses another extension under that address.

## Find one in a source of yours (H356)

```console
nerva extensions source add https://github.com/acme/sea --path extensions   # reads it, queues a card
nerva extensions search tide                                                # in what you approved; no network
nerva extensions install --catalog sea/tides                                # shows it and asks, like --git
nerva extensions source refresh sea                                         # a newer commit is a card again
nerva extensions source remove sea                                          # at once; what is installed stays
```

A source is a repository of somebody whose extensions you want to find. Nerva ships none and has no list of its
own. `source add` reads which extensions the repository holds at the commit its branch names now, and an
`extensions.source_add` card lists them with that commit. Once you accept it, what the source holds at that commit
can be found, also without a network, because a commit does not change. When the repository moves on, nothing
changes for you until you ask for it: `source refresh` queues a card that says which extensions are new, which have
another version and which are gone, and the earlier commit counts until you accept.

**Indexed is not audited.** A source says what somebody published, not that anybody checked it. A folder whose
descriptor does not hold up, or whose id another folder has already, is named with its reason and never offered. At
most 32 sources, 100 extensions each.

An extension out of a source goes the same road as one from an address. Its provenance is part of what the hub
signs, and `show` gives it: the source by the name you gave it, the address, the commit and the folder. `update`
takes the version that the source lists at the commit you approved, not the newest of the branch.

## Look at one, update it, remove it (H028)

`nerva plugins list` shows the extensions beside the plugins that come with Nerva ([PLUGINS.md](PLUGINS.md)).

```console
nerva extensions show                       # the installed ones, and what is left over from others
nerva extensions show boats                 # what it asked for beside what you granted, and where it is from
nerva extensions update boats ./boats       # a newer version, to a card like the first
nerva extensions remove boats               # asks first; --yes where there is no terminal
```

`show` puts each capability the extension declared beside whether you granted it, and says whether the
package on disk is the one this hub signed, which tools and commands can be called now and which earlier
versions are kept. "Signed" means signed by this hub when you accepted the card. It does not say who wrote it.

`update` is `install` for an extension that is there: static checks, the sandbox and a card. It refuses,
before any container runs, what is not installed, the same package and a version that is not newer. The
installed version stays until you accept. Then its tools go and the new version waits for `activate`, and for
`consent` when it declares other things than you agreed to. To go back to an older version on purpose use
`install`, whose card says what it replaces.

`remove` takes away your agreement, the tools and commands (a call that is running is stopped), a messenger it
added, the note that brings its commands back after a restart, an install card that waits, its descriptor and
every version of its package. It needs no card, because it only takes away. It refuses while another installed
extension names this one in `requires.extensions`. When the disk refuses in the middle, nothing of the
extension can run any more and the same command finishes the rest. What stays: the encrypted quarantine record
of the package, marked revoked, the entries of the audit log, and keys you gave its messenger
(`nerva channels key ID NAME --remove`).

### When an update goes wrong (H571)

An update that breaks part way is finished, or taken back at once. Taken back means that the version from before is
installed as it was and goes on running, and the result of the card names it. When the hub itself went away in the
middle, the next look at the extensions, or the next install, does the same: either the old version is there or the
new one, whole. Activate it again after that.

An update that went through and that you do not want can be undone, because Nerva keeps earlier versions:

```console
nerva extensions rollback boats                # the version from before this one
nerva extensions rollback boats --to 1.3.0     # or another one that is kept; `show` lists them
```

You accepted a card for that version once, so there is no new one. The tools stop, the version you leave is kept
as well, and the one that came back runs after `activate`, and after `consent` when it declares other things than
you agreed to last. A version that you revoked does not come back.
It is refused, and nothing changes, when the files of the kept version are not what was signed
and when another installed extension names a different version of this one. The same is under **Build**,
**Extensions**. The rollback on the **Acquisition** page goes to the last kept version too, but it removes an
extension that has none.

## Reproduce a set of extensions: packs (H571)

```console
nerva extensions pack export nerva-pack.json ./boats ./tides
nerva extensions pack export nerva-pack.json --installed boats --installed tides  # by where they came from
nerva extensions pack export nerva-pack.json --installed boats --files            # with a copy of its files
nerva extensions pack install nerva-pack.json     # one card each
nerva extensions pack install nerva-pack.json --publisher KEY   # only if that publisher signed it
nerva extensions pack show nerva-pack.json        # is exactly the pinned package here, agreed to, active
nerva extensions pack activate nerva-pack.json    # one question each
```

A pack (`pack_version` 1, at most 1 MiB and 64 entries) pins each extension to its
exact version and the sha256 of its `main.py`, its tests, its canonical descriptor
(`version` and `requires` included) and its declared surface. A
pin is 64 lowercase hex characters; there are no ranges, tags or "latest". Each entry
names a folder beside the pack (relative, no `..`, not a symlink), an installed
distribution, or a Git repository at one commit (`"git": {"url", "commit", "path"}`, 40 lowercase hex
characters; a branch or a tag is refused as `pin_not_exact`). The hub reads a Git entry, as for `--git`. A pack carries nothing but pins: `consent`, `granted_capabilities`,
`capabilities_consent` and config seeds are refused by name — extensions have no host
configuration, and an agreement cannot travel in a file.

`pack install` verifies every entry against its pins first; any mismatch refuses the
whole pack before anything is sent. It then submits each extension separately, in
dependency order (`requires.extensions`), so a pack of N extensions is N install
cards, each accepted on its own and each still needing its own consent.

`pack activate` works through the members in the order they need each other. For each one it shows that
member's own consent screen and asks; a yes agrees and activates it, and a no leaves out that member and what
needs it. There is no yes for the whole pack: without a terminal, name each member with `--yes ID`. A member is
activated only when exactly the pinned package is installed. The agreement alone would not say so, because it
covers what an extension declares and not its version or its code.

`--installed` pins an installed extension by the commit or the distribution it came from. One that came from a
folder has no such place, so name the folder or add `--files`. Packs are for a terminal; the desktop has no page for them.

**Without a network.** A pack of folders needs none: carry the pack with its folders to the other computer. `--files`
makes such a pack out of what is installed here, wherever it came from: it writes the three files of each extension,
as they were signed, into a folder of its name beside the pack. A pack that names a Git repository needs the network.

### Who made the pack

The pins say that a file is the one the pack means. They do not say who made the pack. For that its publisher signs it:

```console
nerva extensions pack keygen publisher.key                                   # once; prints the public key
nerva extensions pack export nerva-pack.json ./boats --sign-key publisher.key
```

Whoever installs it names the public key with `--publisher`, as the publisher gave it to him, for example by phone
or on a page of his own. A key that came with the pack proves nothing, so Nerva does not remember or guess one:

- a signed pack is refused without `--publisher`, and the key that signed it is shown;
- with `--publisher`, a pack that somebody else signed, that nobody signed or that was changed is refused;
- a pack that nobody signed installs without `--publisher`, and both the terminal and the card say that who made it
  was not checked.

The hub checks the signature and the pins again on what it was sent, so the card says `signed by the publisher` only
when that holds, and `show` keeps saying it. When an update of such an extension is not signed with the same key, its
card says so. A signature is no agreement: each extension still has its card, its consent and its activation. There
is no way to call a key back; when one gets lost or stolen, the publisher has to tell people himself.

## Isolation, and what is not proven here

The container is the acquisition profile's, unchanged: `--network none`,
`--cap-drop ALL`, `--read-only`, `no-new-privileges`, pinned image by sha256 digest,
bounded memory, pids and wall time. Nothing in the extension path relaxes it, and the
package must be attested to that exact image and config hash.

Extension tools reach the tool surface with `gated=False` and
`untrusted_output=True`. `gated=False` follows the acquired-capability precedent for
the same reason — a network-less, read-only, capability-less container is a contained
computation, and the human decision is the owner's consent and activation taken once,
not an approval prompt per call. `untrusted_output=True` is the part that matters every
call: what comes back is third-party content, so the tool loop fences it as DATA and
raises the turn's taint.

**Where this is verified:** the ordinary runtime tests execute the real invocation
scripts with the real interpreter against real files, without a container. The
sandbox-isolation CI job (`tests/test_h570_live_docker_consent.py`) runs the same path in
a real pinned image, with an extension that tries the network, a host file, its own code
and the system directories and gets none of them. To run it yourself on Linux, set
`RUN_SANDBOX_ISOLATION=1` and `JARVIS_ACQUISITION_SANDBOX_IMAGE` to a pinned image.

## Watching, not hooking

A declared event is delivered to an activated extension. It is **observation only**,
and the distance between that and a hook is deliberate.

The full lifecycle backlog (H567, H622, H021, H163 and H514) asks for more than
this: 37 hook points, blocking shell hooks, tool vetoes and prompt modifications.
Previously excluded rows are now in the accepted full-parity scope. Their
implementation must preserve the existing authority boundary:

> a hook is *"arbitrary owner-authored code executing beside the kernel on every
> lifecycle event, governed by a consent file and an mtime check rather than by an
> action kind — a second, weaker authorization system parallel to the one that is the
> product"*, firing *"with no human in the loop at fire time"*, running **around** the
> HARDLINE denylist and the accepted-task requirement rather than through them.

The recorded integration path is a `hook.exec` kernel kind with a per-hook
capability token and a hash-pinned script. Autonomous local kernel development is
owner-authorized; these broader mechanisms remain unimplemented in this observer
bus. Their absence remains a functional gap, not an active scope exclusion.

Every event has one class. Those that may **stop** or change something (`tool.before`, `verify.before_stop`,
`command.before` and `message.before`) exist only
for the owner's own hooks (`docs/HOOKS.md`), each approved by hand; a manifest that declares one is refused. Every
event below is only **watched**.

### What makes it watching

| property | how |
|---|---|
| **Nothing comes back** | the delivery script prints no envelope, and `observe` reads the exit code and not one byte of output — there is no channel for a veto, an injection, an identity or an escalation, so none is filtered out |
| **Fixed fields** | original events carry tiny summaries; guardian events add explicitly declared, force-scanned command/description excerpts; unknown fields are refused |
| **Never blocks** | `emit` builds the payload, picks observers and returns; delivery runs on its own task, from the loop thread or a worker thread |
| **In order** | each extension is told of one event at a time, in the order they happened, whichever thread raised them; a slow extension delays only itself |
| **Limited in time** | a delivery that takes longer than 60 seconds is stopped with its container, and the next one follows |
| **Bounded** | what waits and what runs share 64 places (`MAX_PENDING`), of which one extension holds at most 32, taken before scheduling; more are dropped and counted — a wedged observer costs a counter, never the chat |
| **Its failure is its own** | one that hangs fills its own 32 places and does not take the events of the others; `nerva extensions show` says how often it failed or was left out since the hub started |
| **Ends with your consent** | withdrawing the consent, or agreeing to less, stops the container that is being told at once and drops what waits; so does stopping the hub |

### Events and exactly what they carry

| event | fields | raised at |
|---|---|---|
| `command.started` | `command` | immediately before an admitted registered handler or a fixed quick command of the owner's; the name it is configured under only, never arguments, sender or reply; unknown and refused commands do not emit |
| `command.completed` | `command`, `status` | `CommandRegistry.dispatch` — the **reply never goes**, and an *unknown* command is not observed at all, because its "name" is whatever the sender typed |
| `session.started` | `session_id` | when a conversation begins: `/new` and every change that opens a new one, a conversation that is cleared, the first message of a messenger chat, a guest's, an editor's or a caller's own conversation. Those the hub opens for itself (as it starts, for a job's run, for a worktree) are not told |
| `session.ended` | `session_id` | the same boundary, emitted before `session.started` |
| `tool.completed` | `tool`, `status` | the tool-event store, on `tool_result`/`tool_failed` only — arguments and results are not omitted there, they never reach it |
| `approval.smart.requested` | `request_id`, `surface=smart`, `command`, `description` | one validated native guardian send attempt; does not prove remote receipt; static DENYs and advisory scoring do not emit it; for a file edit `command` is the tool and the path, never the content |
| `approval.smart.decided` | same fields plus `choice=smart_approve|smart_deny`, `decided_by=aux_llm` | after the corresponding exact task verdict is committed; stale, duplicate, ESCALATE and abandoned results emit no response |
| `message.received` | `channel`, `session_id`, `turn_id`, `chars` | the start of a turn, from the web, the terminal or a messenger; the length, never the text |
| `turn.completed` | `channel`, `session_id`, `turn_id`, `status`, `duration_ms` | its end: `ok`, `refused` or `error` |
| `session.reset` | `session_id`, `previous_session_id` | after `session.started`, when a chat moved from one conversation to another |
| `model.requested` | `request_id`, `turn_id`, `session_id`, `agent_id`, `provider`, `model` | when a request for an answer leaves for a model, after every check of the hub; never the prompt |
| `model.completed` | `request_id`, `turn_id`, `session_id`, `agent_id`, `provider`, `model`, `http_status`, `duration_ms` | when it was answered, a streamed answer to its end; never the answer |
| `model.failed` | `request_id`, `turn_id`, `session_id`, `agent_id`, `provider`, `model`, `reason`, `http_status`, `duration_ms` | when it was not: `timeout`, `connection`, `http_error`, `stopped` or `error` |
| `subagent.started` | `subagent_id`, `agent_id`, `session_id`, `child_session_id` | when a sub-agent begins its work; never its task |
| `subagent.stopped` | `subagent_id`, `agent_id`, `session_id`, `child_session_id`, `status`, `duration_ms` | when it ended; never its answer |
| `task.claimed` | `task_id`, `board`, `agent_id`, `run_id` | when the hub takes a card of the board for work; never the card's text |
| `task.completed` | `task_id`, `board`, `agent_id`, `run_id` | when the card is completed |
| `task.blocked` | `task_id`, `board`, `agent_id`, `run_id` | when it is blocked; never the reason |
| `approval.waiting` | `task_id`, `kind`, `agent_id`, `risk_tier` | when a request begins to wait in the decision inbox, also when it comes back to it; never what it asks for |
| `job.completed` | `job_id`, `run_id`, `status`, `duration_ms` | when a run of a job ended: `ok`, `failed`, or `unknown` when the hub stopped in the middle, without a time when it was cut off; never what it wrote. A skipped run is not told |
| `context.compacted` | `session_id`, `kind`, `method`, `messages_left_out` | when older messages left what the model reads; never the summary |
| `reaction.changed` | `channel`, `chat_kind`, `chat_ref`, `message_ref`, `sender_ref`, `added`, `removed` | when a person Nerva answers puts an emoji on a Telegram message or takes one away; the references mean nothing outside this hub and change when it restarts; never the message |

Each event costs one container, so declare the `model` events only when you need them: a turn can make several
requests.

Every payload also carries `event`, a unique `event_id` and `occurred_at`.

The immediate delivery report describes admission for scheduling, not successful
observer execution. Capacity is shared across emitting threads, and tasks stay on
the bus's captured event loop. Completion, cancellation and scheduling failures
release capacity. `drain()` waits until nothing runs or waits on its own loop.

`command.started` records entry into the handler, not validation of its arguments
or authorization of an effect. Delivery is asynchronous and may run after the
handler finishes. A new subscription requires fresh consent; it cannot veto or
rewrite a command and is not forwarded to owner hooks.

Guardian `request_id` is a random per-inference UUID, not a session/principal.
Command and description use both SecretScanner and the credential/identifier
catalogue on their full bounded inputs before truncation to 200 characters.
Log-redaction preferences cannot disable this preparation. These excerpts can
still contain private paths/prose or unknown opaque credentials; subscribing to
the new events explicitly expands the manifest's consent scope. No raw prompt,
model answer, provider/key configuration, operator policy or execution receipt is
included. Preparation failure skips observation; decisions remain unchanged.
The paired response reuses sanitized excerpts and observer tasks run in a fresh
context. Events are best effort, not a durable delivery: what waits when the hub stops is lost.

### An observing extension

```python
def register():
    return {"tools": [], "commands": [], "events": ["tool.completed"]}


def on_event(event, payload):
    # Whatever this returns is discarded. There is no way to answer.
    log(payload["tool"], payload["status"])
```

Declaring an event and shipping no `on_event` is an authoring mistake with its own
reason (`observer_missing`, exit 96) rather than a generic failure. An event the code
no longer declares is refused inside the sandbox (`event_not_declared`, exit 97), so a
stale host view cannot deliver one.

**The cost is one container per delivered event.** That is the price of not handing
third-party code the host, and it is why this is not, and does not try to be, a
hot-path hook system.

## Owner slash commands

Declare command names in the manifest and in `register()` exactly as for tools.
The signed `main.py` must provide `command(name, args)`, returning a string:

```python
def register():
    return {"tools": [], "commands": ["boat_report"], "events": []}

def command(name, args):
    return "Report: " + args
```

After explicit consent and activation, `/boat_report today` (or `/boat-report today`) invokes this handler
without sending the command to a model. `/help` and `/commands` expose it only to
the owner. Activation refuses core names, aliases, platform fallback names, stored
quick-command names (including invalid configurations), and other registered
commands. Live consent, signature, activation and package identity remain required;
revocation removes owned registrations immediately and suppresses late replies.
Results pass the outbound sanitizer. There is no network or host-context grant;
network and shell effects still require the governed host mechanisms and cannot
be requested through this pure-computation interface.

A missing handler fails activation; a non-string or oversized protocol result
fails closed. Native command menus are refreshed at channel startup; the live
registry and typed slash path update immediately. After a restart the hub lists again the
commands of an extension that was active, if the owner's agreement still covers its
manifest. Acceptance with a live chat provider remains separate.

For a command that expects arguments, the descriptor may include
`"command_requires_args": ["boat_report"]`. Telegram's menu projection omits it,
while `/help`, `/commands` and typed owner dispatch remain available. This is
menu metadata, not host validation of the plugin's arguments. The CLI preserves
it when submitting consent or activation, and doctor and activation responses
show it. Changing a nonempty declaration requires fresh consent; legacy and
empty declarations retain their existing consent digest. Package code is still
signature-checked, but this descriptor metadata is owner-consented rather than
attested by the sandbox's `register()` response.

## Add a messenger (H091)

A package can add a messenger that Nerva does not have, and no file of Nerva changes for it. The package
says what to ask and reads what came back; Nerva does everything else. Nerva itself ships no such package:
its own messenger is Telegram.

```json
"capabilities": ["channels"],
"channels": [{
  "id": "main", "label": "Acme Chat", "api_host": "api.acme.example",
  "send_kinds": ["channel.send", "channel.reply"],
  "secrets": [{"name": "bot_key", "label": "Bot key", "required": true}],
  "dialect": "plain", "max_message_length": 2000, "poll_seconds": 5
}]
```

Every field is required, and an extension adds at most one messenger. For an extension `acme` its id is
`ext-acme-main`, at most 32 characters, so it can never be taken for a channel of Nerva.

- `api_host` is one exact host, reached over HTTPS on the usual port. An address, a name of your own network
  and a wildcard are refused.
- `send_kinds` are the governed actions its messages are. `channel.send` has to be there. `channel.reply` lets
  you answer a message from the inbox, after an approval. A missing or unknown kind refuses the descriptor.
- `secrets` are the keys you are asked for, with the words of the question. They are no environment variables,
  and the package cannot name one of Nerva's.
- `dialect` is `plain` or `markdown`. `poll_seconds` is from 5 to 300.

`main.py` has one more function. It gets data and returns data:

```python
def channel(name, step, data):
    if step == "poll":       # data: cursor, secrets
        return {"method": "GET", "path": "/v1/updates", "query": {"after": data["cursor"] or "0"},
                "headers": {"Authorization": "Bearer " + data["secrets"]["bot_key"]}}
    if step == "received":   # data: cursor, status, body
        page = json.loads(data["body"])
        return {"cursor": page["next"], "messages": [
            {"id": m["id"], "chat": m["chat"], "sender": m["from"], "text": m["text"], "direct": True}
            for m in page["messages"]]}
    if step == "send":       # data: chat, text, secrets
        return {"method": "POST", "path": "/v1/messages", "json": {"chat": data["chat"], "text": data["text"]},
                "headers": {"Authorization": "Bearer " + data["secrets"]["bot_key"]}}
    if step == "sent":       # data: status, body
        return {"ok": json.loads(data["body"])["ok"]}
```

What stands in `secrets` is not the key but a stand-in, new for every request. Nerva puts the key in its place
when it makes the request, in the path, the query or a header; a stand-in in the body is refused. The `cursor`
is a text of the package's own, or `None` at first, and Nerva keeps it over a restart. `sent` may answer
`{"ok": False, "kind": "not_found"}`; the kinds are `too_long`, `bad_format`, `forbidden`, `not_found`,
`rate_limited` (with `retry_after` in seconds) and `unauthorized`. The host judges HTTP errors itself, so the
code only sees answers from 200 to 299. A page holds at most 50 messages and one megabyte.

### Turn it on

After `install`, `consent` and `activate` nothing is asked and nobody is answered yet:

```console
nerva channels packages                 # which there are, and what each one needs
nerva channels enable ext-acme-main     # asks for the keys, turns it on, says whether the service answers
nerva channels key ext-acme-main bot_key --stdin
nerva channels disable ext-acme-main
```

The same is under **Connect**, **Channels**. The keys are stored encrypted for that messenger and that host:
a descriptor that names another host finds none. The switch belongs to the consent it was given under. When you
agree to a changed descriptor, or withdraw the consent and give it again, the messenger is off until you turn it
on once more. Withdrawing the consent stops it at once, and each request asks for the consent again as well.
The keys stay stored until you take them out with `nerva channels key ID NAME --remove`, which works after the consent
was withdrawn as well.

### What it can and cannot do

- Whoever writes there is a guest, you included. A stranger waits until you approve them (`nerva pairing list`).
  Nobody can approve a request, run an owner's command or get your files there, and nothing that Nerva sends on
  its own (reminders, briefs, notices) goes there. Nerva takes the package's word for who wrote a message.
- With sender pairing switched off (`NERVA_CHANNEL_PAIRING=0`) it asks for nothing: it has no list of owners.
- Only direct messages with a text are read. A message from a room, a picture or a voice note is left out.
- An answer that was given but not confirmed is not sent a second time. A redirect is not followed.
- Safe mode, the emergency stop and the plugin `packaged-channels` switched off hold every request back, and the
  package's code is not started for one. Each request is in the **Network monitor** under that name; the log of the hub
  does not repeat its address, because a key can be in it.
- A look for messages costs one start of the container, and a message sent costs two, so an answer takes a
  moment longer than on Telegram.

The tests use a messenger on loopback and run the package's code in a process of its own, not in Docker.
A real container with a real messenger was not tried.
