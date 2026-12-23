# Offline credential presence

Run `nerva config env --credentials` for a readable list or add `--json` for scripts.
`--set` limits either view to integrations with a named credential source.
In a source checkout, substitute `python -m agents.cli.nerva` for `nerva`.
For example, inspect one named profile with
`python -m agents.cli.nerva -p work config env --credentials`.
Keep key values out of the command line, terminal history and shared reports.

The view covers the model, search and video integrations declared by Nerva's
Integrations catalog. Each row names the affected integration, its accepted key
names, the first nonblank key in catalog order, its source in effect, other
layers that named it, any other catalog entries that read it, and a setup step.
For named profiles the hub reads the selected profile's own `.env`. Process
variables and managed settings can still apply. The setup command keeps
the selected profile. The command does not start the hub, use a provider, reveal
a credential, or change configuration.

`present` means a nonblank key was found in the process environment, a readable
`.env` layer, or an administrator's pin. It does not validate whether the key is
accepted or authorized for that service. A blank effective source is shown as
blocking lower-priority `.env` entries. When an encrypted integration store exists
but no environment key was found, or a relevant file cannot be read, the result
is `unavailable` because this offline command cannot confirm the source. It
does not open the encrypted store. A `missing` row means no nonblank key
was found in the sources that could be checked.
Shared key names still require each integration's own consent before use.
Use the running hub's Integrations panel to check stored keys and test a provider
when you are ready to do so.

## Check whether the keys work

`nerva doctor --providers` is the other half: the running hub, which holds the stored
keys too, asks each configured provider with one free request per key whether it accepts it,
and names every key it could not check with the reason. See
[Provider keys](TROUBLESHOOTING.md#provider-keys).
