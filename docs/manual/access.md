---
summary: Where your keys are kept, who counts as you and who as a guest, separate profiles, and how to open Nerva from another device.
pages: /v2/console/integrations, /v2/console/settings, /v2/console/secrets, /v2/console/posture, /v2/console/profiles, /v2/console/profile-files
commands: nerva secrets list, nerva secrets command set, nerva secrets keychain on, nerva auth add, nerva config set, nerva config env, nerva profile create, nerva profile start, nerva profile export
variables: NERVA_HOST, NERVA_ALLOWED_HOSTS, NERVA_TRUSTED_PROXIES, NERVA_ALLOW_INSECURE_SIGNIN, NERVA_PROFILE
tests: tests/test_h187_os_keychain.py, tests/test_h290_tool_credentials.py, tests/test_h271_secret_source_adapters.py, tests/test_h159_sign_in_from_another_device.py, tests/test_h435_transcript_surfaces.py, tests/test_h621_admin_parity.py, tests/test_g12_guest_context.py, tests/test_h496_guest_owned_keys.py, tests/test_h155_profile_screen.py, tests/test_profile_lifecycle_cli.py
---
# Keys, and who may use it

Nerva answers only on the computer it runs on until you decide otherwise. This page says where your keys are, who counts as you, and what you do before another device or person may use it.

## What it does

- **Keeps your keys encrypted** in its data folder. You type a key once, on **Connect → Integrations** or in a terminal; after that Nerva shows at most its last four characters.
- **Shows where each key comes from.** **Where each key comes from** on the same page names the place in use and every other place that holds the key too.
- **Says which keys still work.** **State of your keys**, also there, says for each tool whether its key or sign-in is not set, working, expired, revoked or refused, and what to do about it; `nerva config env --credentials` says the same in a terminal. It goes by what the service last answered, so a key that Nerva has not used yet reads "set".
- **Reads keys from a password manager** instead: 1Password, Bitwarden, KeePassXC, `pass`, the keyring of the desktop, the macOS keychain, or a vault server. The key then stays there.
- **Tells you from others.** The **owner token** is you: it approves, changes settings and reads everything. The **user token** is for guests. When both are set, guests chat in conversations of their own and never see yours, your calendar, your mail or your memory.
- **Does not spend your keys on guests.** They get a model on this computer. Under **Trust → Posture**, **share with guests** opens one service to all of them. A guest who writes over Telegram can also be given a share or a key alone.
- **Signs in another device without the owner token.** **SIGN IN ANOTHER DEVICE**, on **Settings → All settings** under **Configuration**, gives a code that works once, within five minutes.
- **Keeps several profiles apart**: work and private, for example, each with its own settings, memory, keys and address. On **Settings → Profiles** you manage the jobs, skills and conversations of all of them.

## Example

Store a key for web search. Nerva asks for it and does not show what you type:

```bash
nerva config set EXA_API_KEY
nerva secrets list
```

The list answers "EXA_API_KEY: hub, in use". If Nerva says instead that the key is set in an `.env` file, run `nerva config unset EXA_API_KEY` first. To read the key from `pass` instead, where it is filed as `search/exa`:

```bash
nerva secrets command set EXA_API_KEY --adapter pass --param entry=search/exa
nerva secrets list --check
```

A second profile, on its own port. The third line shows what would start; without `--check` it starts:

```bash
nerva profile create work
nerva profile describe work "Everything for the office"
nerva profile start work --port 8123 --check
```

To let another device in your network use Nerva, set three values in the window you start it from, and start it again. On Windows write `set` in place of `export`. Use two different long random texts:

```bash
export NERVA_ADMIN_TOKEN=OWNER_TEXT
export NERVA_USER_TOKEN=GUEST_TEXT
export NERVA_HOST=0.0.0.0
```

On this computer the page now asks you to sign in with the owner text. On the other device open the address of this computer with `:8080/v2`, choose **I have a guest token** and type the guest text. If nothing opens there, let port 8080 through the firewall of this computer.

## Limits

- As shipped there is no owner token. Every person and program on this computer then counts as you. Once you set one, a terminal needs it too: set `NERVA_ADMIN_TOKEN` there before a `nerva` command. The page at `localhost` then sends the token with settings and approvals, but not with an ordinary message: `/new`, `/compress` and the other commands that are only yours are refused there. Give them in `nerva chat`.
- With a user token and no owner token Nerva keeps nobody apart: whoever has the user token sees your conversations. Always set both. Without any token Nerva refuses to start on an address that others can reach.
- Everybody who has the user token shares one side: Nerva cannot tell them apart, and they see each other's conversations. On your own phone that token opens the guests' side too, not your conversations.
- Signing in as the owner from another device needs `https`, for example with Tailscale or Caddy, and so does the microphone. You set that up yourself. Do not open Nerva's port to the internet.
- The key that opens the encrypted store lies in a file beside it. A copy of the folder can be opened with it until you run `nerva secrets keychain on`. Then write down what `nerva secrets keychain recovery-key` shows: on another computer your stored keys do not open without it.
- Profiles share the program and the emergency stop, and each one runs only while you start it. An export with `--share` holds no keys and no memory; one without it holds everything, encrypted.
- The password managers were tested with stand-ins for their programs. Run `nerva secrets list --check` after you set one up.

## More

- [Keys from a password manager](../SECRET_SOURCES.md)
- [Where every setting and secret lives](../CONFIGURATION.md)
- [Nerva from your phone or another device](../PHONE_ACCESS.md): `https`, names, one-time codes, lost tokens
- [Several profiles](../profile-lifecycle.md)
- [The web pages and the terminal, compared](../ADMIN_PARITY.md): what only you may do, where, and why you need no account at an outside service
- [Telegram](telegram.md): how a person there becomes a guest
