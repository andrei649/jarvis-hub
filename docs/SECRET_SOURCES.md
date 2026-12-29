# Keys held outside Nerva

Nerva can take a provider key, the Telegram bot token, or any secret an approved action uses from
a password manager or a vault instead of `.env` or its own encrypted store. You set this up on the
machine Nerva runs on, with `nerva secrets`. The HUD (Integrations, "Where each key comes from")
shows the result and can ask the sources again; it cannot add a source, a reference or a program.

Off until you map a name. Code: `agents/core/security/secret_sources/`.

## Supported sources

| Source | Command | A reference looks like | Bootstrap |
|---|---|---|---|
| 1Password | `nerva secrets onepassword` | `op://vault/item/field` | service-account token, or your own session |
| KV version 2 vault over HTTP (HashiCorp Vault, OpenBao) | `nerva secrets vault` | `mount/path#field` | a vault token that can read those paths |
| The password manager on this machine | `nerva secrets command` | an adapter and its parameters (next table) | per adapter |
| Bitwarden Secrets Manager | `nerva secrets bitwarden` | none: the whole project, by variable name | access token |

The adapters of the third row. This list is closed; an adapter fixes the program and its arguments,
and a reference only fills in the named parameters.

| Adapter | Program | Parameters | Stored unlock value |
|---|---|---|---|
| `bitwarden-cli` | `bw` (Bitwarden or Vaultwarden) | `item`, `object` (`password`, `notes`, `username`) | session, passed as `BW_SESSION` |
| `keepassxc` | `keepassxc-cli` | `database` (its whole path), `entry`, `attribute` | database password, on standard input |
| `pass` | `pass` | `entry` (its first line is used) | none: your GnuPG agent unlocks it |
| `secret-service` | `secret-tool` (GNOME Keyring, KWallet) | `service`, `username` | none: your desktop session unlocks it |
| `macos-keychain` | `security` | `service`, `account` | none: the login keychain |

`nerva secrets command adapters` prints the same list with what is installed here.

## Set one up

A vault. Plain HTTP is accepted for this machine only; anything else needs HTTPS with a certificate
this machine trusts.

```
nerva secrets vault setup --address https://vault.example:8200
nerva secrets vault token
nerva secrets vault set OPENROUTER_API_KEY secret/models/openrouter#key
nerva secrets list --check
```

The password manager on this machine:

```
nerva secrets command set OPENROUTER_API_KEY --adapter pass --param entry=ai/openrouter
nerva secrets command token --adapter bitwarden-cli
nerva secrets command set TELEGRAM_BOT_TOKEN --adapter bitwarden-cli --param item=nerva-bot
```

A running hub notices these within a few seconds, without a restart, also when it was using a copy in
`.env` until then. From when it notices, model, plugin and Telegram requests with that copy are refused, also while the
source has not answered yet. (A bot token bound for the first time, when Telegram was not set up at the start,
opens the bot at the next restart.)

## Which place wins

1. A value your administrator pinned.
2. The source you mapped the name to. When several sources map it, the first of 1Password, vault,
   command. For a provider or bot key **it is then the only place read**: with no value there, the
   key is unset, even when `.env`, the HUD or another source has a copy. (For any other name, and for
   the one key a library reads by itself, see "Other names" below.) Some providers read a key under two
   names, or several keys from one variable (`GEMINI_API_KEYS`, `OPENROUTER_API_KEYS` and so on). Mapping one
   name of such a provider puts its other copies out of use too, and the list says so. The keys you added to that
   provider with `nerva auth add` are not used either, and none can be added, until you take the name off the source.
3. `.env`, or the environment of the hub.
4. A key typed in the HUD.
5. The Bitwarden Secrets Manager project, for names nothing above supplies, and only after
   `nerva secrets bitwarden setup --project-id ID --hub-keys`. Without `--hub-keys` the project serves
   approved actions only, so a provider key that lies there does not turn that provider on.

`nerva secrets list` and the HUD name the place in use for each key and every other place that also
holds it, and say so when something still reads that other copy. Remove the copies you no longer
want. The Bitwarden project is only looked at for this list with `--hub-keys`.
`nerva secrets vault remove NAME` takes a name off its source, and the places below apply again; a
bot that was closed because the source refused its token opens again.

A key that ended at its source is refused under every name: when `.env` holds the same text for another
name, the list shows that name as refused too.

### Other names

Nerva's own code takes these names from a source: the keys of the Integrations and Channels panels
(not the client id and secret of your own app for a Google, Spotify or Nous sign-in),
and `ELEVENLABS_API_KEY`, `FISH_AUDIO_API_KEY` and `KREA_API_KEY`. You can map any other name too, and
an approved action then gets it as `{{secret:NAME}}` from the source and nowhere else. But a plugin
that reads such a name itself (`GITHUB_TOKEN`, `SPOTIFY_CLIENT_SECRET` and the like) still reads `.env`,
also after you revoke it at the source: `set` and `list` say so. Take the copy out of `.env` to end it.

`HF_TOKEN` is both. Nerva's own requests to Hugging Face take it from the source, but the library that downloads
the speech model reads the environment, so it uses a copy in `.env`; `set` and `list` say that as well.

### A name in the configuration

The value of a key does not have to be in `.env` or in a setting. Store it in the hub (Console, Trust,
Secrets) or map its name to a source, and write the name:

```
OPENAI_API_KEY={{secret:openai}}
nerva config set plugins.tuya_secret '{{secret:tuya}}'
```

- It works for a variable named like a credential (key, token, secret, password, client id), a key saved with
  `nerva config set` or in the HUD, and a setting that holds a credential. Anywhere else a write is refused and a
  line in `.env` reads as unset, because such a value is shown on screens. An MCP server has a form of its own
  on its screen, for the same purpose.
- The places that keep a value of their own, encrypted, take the value and refuse a name: the secret store itself, a key
  added to a provider's pool (`nerva auth add`), a secret of an MCP server or a skill, the key of a provider package
  or a custom model address, the token of another agent (A2A), the key and headers of another hub, a source's own token
  (`nerva secrets … token`) and the mail password of Nerva Workspace.
- It is read each time it is used. A stored value you change or delete counts from the next request; the model
  provider and the Telegram bot reconnect within seconds, and a request with the old value is refused, unless you gave
  the same key to something else too (another variable, a key pool, an MCP server, a setting).
  A part that reads its key once, at the start (the end-to-end sync key, for example), takes a new one at the
  next restart.
- A secret that is missing or does not decrypt, and a name that is misspelled, read as unset. The hub's log names
  the variable once; the text itself is never sent in place of the key. Two braces and the word `secret` are what
  makes it a name: `{secret:openai}` or `{{sceret:openai}}` is taken as the key itself.
- A variable that lists several keys (`OPENROUTER_API_KEYS={{secret:one}},{{secret:two}}`) reads as unset as a whole
  while one of them has no value.
- The admin and user tokens, the A2A key, the skill signing key and the room fencing key may be written so. The hub
  does not start while one of them cannot be read, and deleting such a secret in a running hub shuts everyone out who
  used it. The four keys that open or prove the hub's own files (`NERVA_SECRET_KEY`, `NERVA_BACKUP_KEY`,
  `NERVA_AUDIT_KEY`, `NERVA_TOKEN_KEY`) may not be written so.
- Settings, their export and the environment page show the name as you wrote it, never the value.
- A mapped name comes from its source only, as above. A program Nerva starts finds the text, not the value, in an
  inherited environment; a local MCP server gets the value of a variable you listed in `NERVA_MCP_STDIO_ALLOWED_ENV`.
  A library that reads the environment by itself (`HF_TOKEN`) also finds the text: write that one out. So do the
  scripts that take a token from your shell (`scripts/hermes_control.py`, `scripts/soak_report.py`) and
  `apps/jarvis-os/server.py` run by itself: give them the value. `nerva`, `nerva doctor` and `scripts/nerva_mcp_stdio.py`
  read the name from the store of the hub on this machine.

## The key to what Nerva stores

A key typed in the HUD, the sign-ins of your accounts and the secrets for approved actions are kept encrypted in
Nerva's data folder. One key opens them. As installed, that key is stored in plain text in
`security/secrets.enc.key`, a file only your user can read. A copy of the disk or of the folder has it
together with what it opens. You can keep it in the keychain of the computer instead:

```
nerva secrets keychain status
nerva secrets keychain on
```

The same choice is in the HUD, in Integrations under "The key to your stored secrets".

| Keychain | `--store` | Needs |
|---|---|---|
| The login keychain of a Mac | `macos-keychain` | nothing |
| The Credential Manager of Windows | `windows-credentials` | a hub that runs as your own signed-in user |
| The keyring of a Linux desktop (GNOME Keyring, KWallet) | `secret-service` | `secret-tool` (package `libsecret-tools`), and that you are signed in to the desktop |
| `pass`, for a Linux computer without a desktop, or a Mac | `pass` | `pass` with a GnuPG key that its agent can use |

- Nothing is encrypted again, and a running hub goes on. Every other key file of the folder is encrypted with the one in the keychain.
- The key is written, read back and compared before the file is changed. A stop in the middle leaves every stored secret readable.
- **A locked keychain** means that Nerva cannot read its stored secrets. It starts, says so, and goes without them. It never makes a new
  key in that case. Unlock the keychain and start the hub again. On Linux a service that starts before you sign in finds the keyring locked: use `pass`, or start it after the sign-in.
- **Backups** made from then on do not hold the key, and older ones still do. On this computer a restored folder opens as before. For another
  computer keep the recovery key, in the place where you keep passwords: `nerva secrets keychain recovery-key` shows it, in the terminal only.
  There, `nerva secrets keychain recover` asks for it. Without it, type the secrets in again.
- **What it does not do.** A program that runs as your user can ask the keychain as Nerva does.
- `nerva secrets keychain off --plain-text` puts the key back into the file, where it is stored in plain text.
- With `NERVA_SECRET_KEY` set, that variable is the key and the keychain is not used.

### Move a key out of `.env`

A key in `.env` is stored in plain text. `nerva secrets move` lists those that the encrypted store can take, and moves the ones you name
(`--all` for every one). The HUD has a button for each, in the same place.

```
nerva secrets move
nerva secrets move OPENROUTER_API_KEY
```

The key is stored and read back first; then its line leaves the file, and a copy of the key in a comment there becomes `(moved)`.
The rest of the file stays as it is. When another line holds the same key, the answer names that line, and the command ends with
exit code 1. It does the same for a comment when the key has fewer than 16 characters, because such a key can be a word of a sentence.
When another line is made with the key (`${OPENROUTER_API_KEY}`), or your other `.env` file has a different key under the same name,
nothing moves until you change that line. The hub
goes on with the same key. An older copy of the file, in a backup or a synced folder, still has it: if such a copy left your
computer, replace the key at its provider. A variable that lists several keys (`OPENROUTER_API_KEYS`) stays: give those to the
provider's pool with `nerva auth add`.

## Rotation, expiry, revocation

- **Rotate** at the source. The hub asks again after half the lease time (`--lease-seconds`, 5 to 900,
  300 unless set), after 30 seconds when the last answer was a refusal, or at once from the HUD. The
  Telegram bot reopens with its new token. When a part of Nerva cannot take the new key at once
  (Telegram does not answer, the old session does not close), it goes without the key, the list in
  the HUD names it, and Nerva tries again after 5 seconds, then less and less often, at least every
  5 minutes.
- **Expiry.** A vault secret with a deletion time ends at that time. For any mapped name you can also
  set `--expires 30d` (or `12h`, or a date) on `set`; after it the source is not even asked.
- **Revoke.** Delete it at the source, or `nerva secrets vault revoke NAME` here. The second is
  noticed within seconds and does not need the source: it also works while a source hangs. The same holds for
  `remove`, `disable`, an end date and a name you map to another entry. Mapping the name again lifts a revocation.
- **Source unreachable.** The value in memory is used until its lease ends, never longer, and it is
  not written to disk. After a restart with the source down there is no value.
- **Refused** means the key is unset, and a request that still carries it is stopped before it leaves. For a model
  provider and the Telegram bot the address and the headers are checked, not the text of the conversation. For a plugin
  (web search, for example), an MCP server over HTTP and a connected second hub the whole request is, so one that only
  quotes an ended key is stopped too. An upload that is read while it is sent is stopped before the key itself
  goes out. A key is recognised as plain text, percent-encoded, JSON-escaped or in base64, from 8 characters on; not when a plugin compresses or encrypts
  it. `nerva secrets list --check` asks every source and exits with 1
  when any mapped name is refused, those only approved actions use included.

There is no stored "last good" copy, on purpose: it would keep a revoked key working.

## Add an adapter

If your password manager is not in the list, describe it in a JSON file. This adds one program with
one fixed argument list; it is not a way to run a command.

```json
{
  "version": 1,
  "id": "acme-keys",
  "label": "Acme password manager",
  "program": "acme-keys",
  "argv": ["read", "--plain", "{entry}"],
  "params": {"entry": []},
  "token_env": "ACME_KEYS_SESSION",
  "missing_exits": [4],
  "first_line": true
}
```

- `argv`: each item is a plain word or one `{parameter}`. A parameter is always one whole argument. A file
  the program needs, such as a database, is written here with its whole path.
- `params`: the accepted values of each parameter. An empty list accepts an entry's name: letters, digits,
  spaces and `. _ @ : + / -`, starting with a letter or digit. It may not be a path, and its first word may not
  be the name of a program on this machine; list an entry that is called like one ("mail account") here instead.
  A listed value has the same characters, or is a data file's whole path.
- `not_programs` (optional): a word of `argv` or an accepted value may not be the path of a program or script, nor
  start with the name of a shell, an interpreter, a launcher or a program on this machine. When your password
  manager takes such a word as plain text ("view", "mail account"), repeat it here, exactly. That is not possible for
  paths of programs, shells and interpreters. The names of this machine's programs are looked up when you check and
  approve the description, not again at each use.
- `token_env` (optional): the variable the stored unlock value is passed in.
- `missing_exits` (optional): exit codes that mean "no such entry". Any other failure is a refusal.
- `first_line` (optional): use the first line of the output only.

Look at what it would run, every value it accepts and the words listed as `not_programs`, then approve that exact description and program:

```
nerva secrets command check-extension acme-keys.json --program-path /usr/local/bin/acme-keys
nerva secrets command approve-extension acme-keys.json --program-path /usr/local/bin/acme-keys --digest DIGEST
nerva secrets command set OPENROUTER_API_KEY --adapter acme-keys --param entry=ai/openrouter
```

The approval covers the description, the program's path and its content. After an update of the
program its keys are refused until you approve it again. `remove-extension` withdraws it.

## Limits

- No shell, and an adapter's program runs in an empty folder. Well-known shells, interpreters, launchers and
  network tools cannot be an adapter's program. That list is not complete, so a reference cannot give
  any extension a path, a file, a program's name or shell text either, and a description only a data file's path
  or a word it lists under `not_programs`.
- What the check does not cover: it cannot know what a program does with an entry's name, or what the fixed
  words you approve make it do. Approve only your password manager, and read the `runs:` line.
- One call takes at most 10 seconds, and at most 64 KiB of output are read; a program that goes over
  either is stopped and the key is refused. Its error text is discarded.
- The program gets a short list of variables (`PATH`, home, locale), not the hub's keys.
- A mapping cannot set any other of Nerva's variables ("Other names" above).
- The hub answers from memory between checks, so a key deleted at the source stays in use until the
  next check, or until its lease ends when the source does not answer. `revoke` ends it within seconds.
  Asking again in the HUD does as well, when the source answers.
