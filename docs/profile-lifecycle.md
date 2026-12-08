# Local named profiles

Named profiles give separate local data roots to separate Nerva processes. The default installation stays at its existing data root. A named profile lives beside it, at `<install-root>-profiles/<name>`. Each root has its own settings, memory, credentials, audit trail, and hub lock. The install identity and emergency stop remain shared.

```text
nerva profile list
nerva profile create demo
nerva -p demo profile status
nerva -p demo config path
nerva -p demo config set llm.tool_loop_max_iterations 12
```

`profile create` makes an empty directory. It does not copy settings, secrets, `.env`, or data from another profile. Names are 1–32 lowercase letters, digits, `-`, or `_`, beginning with a letter or digit. `default` is reserved. Existing and linked profile paths are refused.

`-p NAME` selects a profile for that command, before its stores are imported. `JARVIS_PROFILE=NAME` selects it for a process launched with that environment. `profile status` identifies the selection and whether its root exists; `profile list` marks the selection for the current command. There is no stored active-profile marker, implicit fallback, or change to the default. Start each hub with its intended profile environment and a distinct listen address when running several hubs.

Archive and restore are not exposed yet. They would move private state, so they must refuse an active hub or headless runtime and preserve the original if a move fails. On Windows, renaming a profile directory while its `hub.lock` is held fails with access denied; releasing the lock first leaves a race with hub startup. A future archive needs coordination with startup and an atomic, reversible move. Until then, stop the relevant processes and use the existing backup workflow for a profile's data; do not delete its directory to simulate archive.
