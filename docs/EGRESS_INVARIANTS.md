# What holds for everything that leaves the machine

Nerva's outbound rules live in several modules. This is the list of them, each with the place
that enforces it and a test that fails when it stops holding.
`tests/test_h645_egress_invariants.py` checks that every module and test named here exists. It also
searches `agents/core` for the usual ways to start a program: a module that has one uses the gate
described here or is on a list with the reason why not, and a module that uses the gate has a fixed
number of starts beside it. A start written in a way the search does not know is not noticed.

"Refused websites" are `security.website_blocklist` with its shared files, and
`JARVIS_WEB_BLOCKED_DOMAINS`. A "held" program is explained below the table.

| Name | What holds | Enforced in | Tested by |
|---|---|---|---|
| `refused-first` | A refused website is refused before its name is looked up and before a connection opens. | `agents/core/http_client.py` | `tests/test_h492_egress.py::test_owner_website_refusal_precedes_dns_transport_and_kernel` |
| `list-unreadable` | A list of refused websites that cannot be read refuses every request. | `agents/core/security/website_policy.py` | `tests/test_h492_egress.py::test_unavailable_website_policy_fails_closed_before_dns` |
| `redirect-is-new` | A redirect the hub follows is checked like a first request, and a private address behind it is refused. | `agents/core/http_client.py` | `tests/test_ssrf.py::test_fetch_blocks_redirect_to_private_host` |
| `redirect-drops-keys` | A redirect to another origin takes no sign-in header, cookie or body along. | `agents/core/http_client.py` | `tests/test_h492_egress.py::test_cross_origin_redirect_sanitizes_actual_wire_after_httpx_auth_and_cookies` |
| `browser-each-request` | The browser checks each request it routes, redirects and subresources included. | `agents/core/browser_playwright.py` | `tests/test_browser_transport.py::test_route_layer_revalidates_redirects_subresources_and_private_ranges` |
| `plugin-hosts` | A plugin with a host list reaches no other host while strict egress is on (the default). | `agents/core/http_client.py` | `tests/test_plugin_egress.py::test_restricted_blocks_unlisted_and_lookalike_under_strict` |
| `recording-stays-home` | A recording of speech goes to no service of the internet: a transcription server is this computer or the home network, by its name and by where that name leads. | `agents/core/voice/transcribe_server.py` | `tests/test_h529_transcripts.py::test_a_name_that_leads_out_of_the_network_gets_nothing` |
| `container-no-network` | Code in the Docker sandbox has no network. | `agents/core/sandbox.py` | `tests/test_sandbox_isolation.py::test_network_is_blocked` |
| `home-never-proxied` | This computer and the home network never go through a declared proxy, whatever the computer's own variables say. | `agents/core/outbound.py` | `tests/test_h281_one_way_out.py::test_the_conversation_with_the_local_model_does_not_pass_the_proxy_a_computer_declares` |
| `one-way-out` | Every other connection takes the one declared proxy; when that cannot be used nothing goes out in its place. | `agents/core/outbound.py` | `tests/test_h281_one_way_out.py::test_an_address_that_cannot_be_used_stops_what_would_go_through_it_and_is_repeated_nowhere` |
| `refused-before-proxy` | A refused site or an address of the home network is refused before the proxy hears of it. | `agents/core/http_client.py` | `tests/test_h281_one_way_out.py::test_a_refused_destination_is_refused_before_the_proxy_hears_of_it` |
| `proxy-password-stays` | No program gets the proxy's address with its password: it gets a door of the hub's own. | `agents/core/security/program_door.py` | `tests/test_h281_one_way_out.py::test_a_program_goes_the_same_way_and_never_sees_the_proxys_password` |
| `command-held` | While you restrict where Nerva may connect, a command on this machine reaches a refused address neither directly, nor by redirect, nor with its own socket, nor through a program it starts. | `agents/core/security/child_network.py` | `tests/test_h645_child_network.py::test_a_command_reaches_what_is_allowed_and_never_what_the_owner_refused` |
| `code-held` | The same for code the agent wrote, where it runs on this machine instead of in a container. | `agents/core/sandbox.py` | `tests/test_h645_child_network.py::test_code_the_agent_wrote_is_held_to_the_same_list` |
| `server-held` | The same for a local MCP server. One that was already running is restarted within a minute, and before its next call. | `agents/core/mcp/client.py` | `tests/test_h645_child_network.py::test_a_running_local_server_is_held_from_its_next_call_and_keeps_its_bound_key` |
| `hook-held` | The same for an owner hook. | `agents/core/hooks/runner.py` | `tests/test_h645_child_network.py::test_an_owner_hook_is_held_too` |
| `helpers-held` | The same for a language server without a sandbox, its installation, and a shell script outside a container. | `agents/core/codeintel/lsp/client.py` | `tests/test_h645_child_network.py::test_a_language_server_its_installer_and_a_shell_script_do_not_reach_it_either` |
| `pulled-code-held` | The same for the tests of a repository Oracle pulls and for the pull itself, for your Second Brain's memory script, and for the Drive import. | `agents/core/security/child_network.py` | `tests/test_h645_child_network.py::test_a_memory_script_a_pull_its_tests_and_a_drive_import_are_held` |
| `worker-not-started` | The Hermes worker, an agent with web tools of its own, does not start while you restrict, unless you name it. | `agents/core/hermes_runtime/process.py` | `tests/test_h645_child_network.py::test_the_hermes_worker_is_not_started_while_the_owner_restricts` |
| `worker-ends` | One that was already running ends within a minute, and its next tool and your next request to it are refused. | `agents/core/hermes_runtime/service.py` | `tests/test_h645_child_network.py::test_a_running_hermes_worker_ends_when_the_owner_begins_to_restrict` |
| `held-or-not-started` | A program that cannot be held is not started, unless you name it in `security.child_network_open`. | `agents/core/security/child_network.py` | `tests/test_h645_child_network.py::test_a_program_that_cannot_be_held_is_not_started_until_the_owner_names_it` |
| `elsewhere-refused` | A command for another machine over SSH is not sent while you restrict, unless you name that machine. | `agents/core/environments/ssh_transport.py` | `tests/test_h645_child_network.py::test_a_command_for_another_machine_is_refused_while_the_owner_restricts` |
| `other-name-same-address` | A refused address stays refused when a held program asks for it by another name. | `agents/core/security/child_network.py` | `tests/test_h645_child_network.py::test_a_refused_address_stays_refused_behind_another_name` |
| `name-not-by-address` | While you refuse a website by name, a held program does not reach an address that this name, or `www.` before it, has now, this machine's own apart: neither by number nor under another name. | `agents/core/security/child_network.py` | `tests/test_h645_child_network.py::test_a_website_refused_by_name_is_not_reached_by_its_address_or_another_name` |
| `no-bare-address` | While you refuse any website by name, a held program cannot ask for an internet address by number. | `agents/core/security/child_network.py` | `tests/test_h645_child_network.py::test_while_names_are_refused_an_internet_address_is_not_asked_for_by_number` |
| `tunnel-name` | A held program cannot ask an allowed address for a refused site by the server name of the TLS connection, or the host of the HTTP request, that its tunnel begins with. An opening that hides that name is refused: another TLS record ahead of it, an SSL 2 hello, a proxy header, HTTP/2 without TLS. | `agents/core/security/child_network.py` | `tests/test_h645_child_network.py::test_a_tunnel_is_checked_for_the_name_it_carries` |
| `diff-runs-nothing` | Attaching your project's changes (`@diff`) starts no program that a command set up in the repository: with such a setting in its config, or one Nerva does not know, the diff is not attached, and the reason names the setting. See [below](#when-diff-is-not-attached). | `agents/core/verify/workspace.py` | `tests/test_h645_child_network.py::test_attaching_the_projects_diff_runs_nothing_a_command_planted` |
| `outside-agent-own-hosts` | A coding agent that is not Nerva's ([OUTSIDE_AGENTS.md](OUTSIDE_AGENTS.md)) reaches only the hosts you wrote down for it, whether you restrict anything else or not, and `security.child_network_open` does not lift that. | `agents/core/security/child_network.py` | `tests/test_h421_outside_agents.py::test_it_reaches_the_hosts_of_its_own_list_only` |
| `git-held` | The hub's own `git` in a project (`@diff`, `/diff`, reviews, worktrees) is held too while you restrict, on a machine that can hold a program. | `agents/core/worktrees.py` | `tests/test_h645_child_network.py::test_a_config_that_changes_after_the_check_reaches_nothing_either` |
| `git-fetch-asked` | The hub's own `git` reaches a remote only when you write `--fetch` with `/worktree new` or `nerva chat -w`: one branch, over HTTPS to the checked address of a host on the internet, without a sign-in or a redirect. While you restrict, it is held like the others, as `git`. | `agents/core/worktree_base.py` | `tests/test_h474_worktree_lifecycle.py::test_the_remote_is_asked_over_https_at_the_address_that_was_checked` |
| `media-no-manifest` | `ffmpeg` reads no playlist or manifest for the hub, whatever the file is called, so a clip cannot make it fetch an address. | `agents/core/local_media.py` | `tests/test_h645_child_network.py::test_a_clip_that_is_really_a_manifest_fetches_nothing` |
| `key-not-held` | A script uses a bound key through a token and never receives the key. | `agents/core/security/credential_boundary.py` | `tests/test_h035_sandbox_tokens.py::test_a_script_uses_a_key_it_never_holds` |
| `key-one-place` | A bound key goes only to the address it is bound to. A redirect is handed back, not followed. | `agents/core/security/credential_boundary.py` | `tests/test_h035_sandbox_tokens.py::test_the_key_goes_only_to_the_place_it_belongs_to` |
| `no-key-in-command` | A command that spells out a key the hub holds runs on no target. | `agents/core/environments/execution.py` | `tests/test_h493_raw_key_refusal.py::test_an_approved_command_with_a_real_key_reaches_no_target` |

## How a program is held

This applies only while you restrict something: at least one refused website, or at least one
host in `security.child_network_hosts`. With neither, programs start as they always did.

The program starts in a network of its own that contains nothing but a gate run by the hub. The
usual proxy variables (`https_proxy` and its relatives) point to the gate, so `curl`, `git` over
HTTPS, `pip`, `npm` and most libraries work unchanged. For each connection the gate checks the
name, looks it up, checks the addresses, and connects itself. A program that ignores the proxy
variables finds no route and no name lookup.

- Refused: the program sees HTTP 403 with the reason, a command's result lists what was refused
  (`network_refused`), and the network monitor shows each connection under `child:` and the
  program's name.
- An address does not say which website it is. While you refuse a website by name, the gate looks up
  the addresses of the names you refuse (the first 256, and `www.` before each, asked again after a
  minute) and refuses a program any other name that leads to one of them (`address_of_refused_website`) and
  any internet address written as a number (`address_without_name`). A website that happens to share
  an address with a refused one, as on some hosting services, is refused too. An entry of
  `security.child_network_hosts` that names that website or address itself lets it through; that list
  then holds all the hosts programs may reach.
- Until each of those names has been looked up once, a connection waits, at most five seconds, and is
  then refused (`refused_websites_not_looked_up_yet`); the program can try again. A later lookup that
  is slow or fails leaves the last known addresses in force. A lookup that has never succeeded is
  asked again after ten seconds and does not stop the program: the network monitor and `/egress` then
  say how many refused websites have no known address.
- A blocker on this machine or in your network that answers a refused name with `0.0.0.0`, `127.0.0.1`
  or `::1`, as blocklists in a hosts file do, hides where the site is. The gate does not take that for
  its address, so programs still reach this machine's own services, and counts the name as one
  without a known address. To refuse a service on this machine, refuse `localhost` or its address,
  not a name of your own for it. A blocker that answers with another address, such as its own
  in your network, makes that address refused to programs.
- `security.child_network_hosts` limits these programs further: only the hosts listed there can
  be reached, this machine's own addresses included. It does not affect the hub's own requests.
- Both lists are read for every connection, so a change applies to a program that is already held.

**What stops working for a held program.** Anything that is not a proxied connection: `git` over
SSH, `ping`, a database driver, an old library that ignores the proxy variables, `sudo`. With a
declared proxy ([PROXY.md](PROXY.md)) the gate goes on through it, after its own checks. What a command leaves running in the background loses its
network when the command ends. Name the program in `security.child_network_open` if it needs
that; neither list applies to it from its next start.

| Program | Its name in the setting |
|---|---|
| Commands and scheduled scripts on this machine | `terminal:local-host` |
| Commands on another machine over SSH | `terminal:` and the machine's target name |
| A local MCP server | `mcp:` and its name (`mcp:acp:NAME` for one an editor brings) |
| Owner hooks | `hooks` |
| Agent code that runs on this machine instead of in a container | `code` |
| Language servers without a sandbox, and their installation | `lsp` |
| Oracle's pull of a repository and the run of its tests | `oracle` |
| Your Second Brain's memory script (`NERVA_SECOND_BRAIN_MCP_SCRIPT`) | `second-brain` |
| The Google Drive import (`rclone`) | `drive-sync` |
| The Hermes worker: never held, only not started | `hermes` |

An [outside agent](OUTSIDE_AGENTS.md) is not on this list. It is always held, to its own hosts.

**Where it works.** Linux that lets an ordinary user create user namespaces. On macOS, on Windows,
in most containers and on Ubuntu 23.10 and later with its default setting, a program cannot be held.
There the programs above are **not started** while you restrict something
(`child_network_not_held`). The table above has the name to add. On Ubuntu,
`sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0` allows it; this loosens a system
protection, so decide that for yourself. Under WSL a program of Windows cannot be held either, because it
runs outside the Linux: a command that names one is not started (`windows_program_not_held`).

## When `@diff` is not attached

This holds whether or not you restrict anything. The hub reads the repository's own git config first.
What editors, `gh`, hook managers and people usually set there is no obstacle, a program
for the editor, the pager, SSH, signing or a merge included: the diff does not use it. It is not
attached, and the warning names the setting, when the config has

- a filter, a program that compares or converts files (`diff.external`, `diff.<driver>.command`,
  `diff.<driver>.textconv`), or a program in `core.fsmonitor` (`true` is fine). `git lfs install --local`
  and `git-crypt` set filters;
- `include` or `includeIf`, a partial clone (`git clone --filter`), a program to fetch or push with,
  `protocol.*.allow`, or a `core.worktree` that leads out of the folder;
- a setting that your version of git has and Nerva does not know, or an unknown one in `core`, `diff`,
  `extensions` or `protocol`.

Reading the settings may take six seconds and the diff itself five; past that the warning says that git took
too long.

Your own git config is not used, except its line ending rule, long paths and `safe.directory`. So a file
that a filter of your own converts (Git LFS for the whole machine) is compared as it is on the disk.
A folder that belongs to another user has a diff once you add it to `safe.directory`.

## What this does not cover

- A held program can ask a program that is not held to connect for it, for example the Docker
  daemon or your desktop session. It runs as the hub's own user and is not contained otherwise.
- Only your lists apply to a held program. The hub's own block on private addresses for web pages
  does not: the program can reach your local network unless you refuse it or list the only hosts.
- A list of refused websites cannot name every way to a website. A program still reaches a refused
  one at an address the gate does not know to be its own: that of another subdomain, of a site you
  refuse by a pattern, of a name after the first 256 or whose lookup fails, or one that changed in the
  last minute, under a name you did not refuse. And
  any allowed service that passes data on (a web proxy, a paste site, a server that answers for
  others) can carry it there. Inside an encrypted connection the gate sees only the first server
  name. If data must not leave, list the only hosts in `security.child_network_hosts` instead.
- In a tunnel without encryption only the first request is checked. A program can send a second one
  through the same tunnel with another `Host`; it goes to the address that was allowed. A protocol
  that is neither TLS nor HTTP is not read at all, nor is encryption that starts later inside one
  (mail, databases).
- A held program can change a file that something not held reads or runs later: a script in your home
  folder, a tool on the hub's `PATH`, a project file you open yourself.
- Programs whose command the agent does not write are not held: voice programs, a password manager's
  command, the Second Brain's copilot and vault builder, service restarts and local model servers,
  media tools (`ffmpeg`, Blender), the Docker command line, the hub's own update, the computer's timer that wakes the hub, the SSH connection to
  another hub of yours, and an application the desktop pilot opens. The pilot's own browser is checked request by request.
- A command, script or language server that started before you restricted anything keeps the
  network it has until it ends. The Hermes worker keeps it until it is ended, at most a minute.
- An MCP server at a web address runs elsewhere. The hub checks its address, not what it does.
