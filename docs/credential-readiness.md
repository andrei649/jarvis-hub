# Offline credential states

Run `nerva config env --credentials` for a readable list or add `--json` for scripts.
`--set` limits either view to credentials that are set.
In a source checkout, substitute `python -m agents.cli.nerva` for `nerva`.
For example, inspect one named profile with
`python -m agents.cli.nerva -p work config env --credentials`.
Keep key values out of the command line, terminal history and shared reports.

The view lists the credentials this build declares: the services of the Integrations
panel (search, models, video, images, voices), the Google, Spotify and Nous sign-ins, the
Telegram bot, the plugins' keys, what the governed writes, posts and calls send (Notion, GitHub,
Linear, Trello, X, Twilio and the others), the keys of the model roles, the sign-in secret and setup code of
Nerva Workspace, and the keys of the hub itself. What one skill or one MCP server asks for is on
its own screen instead. A connector's key for a second account (`linear_work_token`) is not
listed. `GH_TOKEN`, which only this repository's maintenance scripts read, is not
listed.

Each row shows:

- **what stops without it**: in words, with the names of the tools and the plugin that use it;
- **the source in effect**: an administrator's pin, the process environment, a `.env` file,
  the encrypted key store, a key pool, a saved sign-in or the settings store, and the other
  places that also hold a copy;
- **what to do**: usually `nerva config set NAME`, which asks without showing what you type
  and needs no running hub. A key that `nerva config set` does not take gets the file or the
  environment to put it in. A row says when the hub has to restart.

| Status | Meaning |
|---|---|
| `present` | A nonblank value is in a place the hub reads. The next table says what is known about it. |
| `missing` | No place that could be checked holds one. |
| `not_required` | None is set, and the hub does without it or makes its own. The row says what holds meanwhile. |
| `unavailable` | A place could not be checked: a file that does not read, a store whose own key is gone, a reference, or a source outside Nerva. |

A credential that is present also has a state (`state` in the JSON; the readable list shows it in place of
`present` once there is one). It is what the service last answered to a request that carried it, noted by
the hub, with the time of that answer:

| State | Meaning |
|---|---|
| `set` | No answer about this value was seen yet, or its row says why none can be read. |
| `working` | The service accepted it. |
| `expired` | The service said so, the end date it named or that the value carries is over, or it is an access token that lasts an hour or two (Google, Spotify, Microsoft, X) and it stopped working, or it was first seen that long ago and has not been accepted since. |
| `revoked` | The service said so, or it refuses now a value that it accepted before. |
| `refused` | The service refuses it and never accepted it here, so nobody can say why. |
| `unreadable` | What is saved cannot be opened. |

A refusal for a plan, a permission, a limit or the request itself changes nothing. A new value starts
again at `set`. The hub keeps the last answer in `security/credential-states.json` in its data
folder: names, times, states and keyed marks that recognise a value, never a value. The same states,
with the step that mends each, are in the running hub under Connect → Integrations → State of your keys
(`GET /api/admin/credentials`, admin). A Google Analytics or Tuya credential signs requests and does not
travel with them, so those stay at `set`; so do the keys of model roles, which `nerva doctor --providers` asks about.

For a named profile the hub reads that profile's own `.env` and stores. Process variables and
managed settings still apply. The commands in the report keep the selected profile. The report
does not start the hub, contact a provider, reveal a value or change configuration.

The encrypted store keeps each name in plain text beside its encrypted value. The report reads
the names and decrypts nothing. A stored value that is itself a reference to another secret still
reads as `present`; so does one that is damaged, which the running hub calls `unreadable`. When you
save the same value again, the report says `set` until the service has answered once more. A name mapped in `nerva secrets` is read from that source first, and the
report points to `nerva secrets list` when such a source is set up.
Shared key names still require each integration's own consent before use.
Use the running hub's Integrations panel to test a provider when you are ready to do so.

## Check whether the keys work

`nerva doctor --providers` is the other half: the running hub, which holds the stored
keys too, asks each configured provider with one free request per key whether it accepts it,
and names every key it could not check with the reason. See
[Provider keys](TROUBLESHOOTING.md#provider-keys).
