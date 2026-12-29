# Behind a proxy

Some networks let nothing out by itself: every program has to ask a proxy. Tell Nerva once, in the `.env` file of its
data folder (`nerva config path` shows it), and start it again:

```
NERVA_PROXY=http://proxy.example:3128
```

`http://` and `https://` proxies work, with `user:password@` before the host when the proxy asks for a sign-in (write `/`,
`?`, `#` and `@` of the password as `%2F`, `%3F`, `%23`, `%40`). SOCKS does not: Nerva ships no package for it.

You may not need to do anything. Without `NERVA_PROXY`, Nerva uses the proxy your computer declares for every program:
`HTTPS_PROXY`, `HTTP_PROXY` and `ALL_PROXY`, or the system settings on macOS and Windows. `NERVA_PROXY=direct` goes out
without a proxy whatever the computer declares.

`nerva doctor` says which way Nerva goes out and whether the proxy answers. In the HUD, the network monitor shows it, and
marks each request that went through the proxy.

## What never goes through it

This computer and your home network: `localhost`, private addresses, a private overlay such as Tailscale, names without a
dot or ending in `.local`, `.lan`, `.home`, `.home.arpa`, `.internal`, `.intranet`, `.private`, and any name that leads
to such an address. No setting changes that. Your local model reads whole conversations over plain HTTP, so they stay at home
also on a computer that sets `HTTP_PROXY` for everything.

For more exceptions, list names, addresses or networks, separated by commas. `NO_PROXY` of the computer counts too:

```
NERVA_NO_PROXY=intranet.example.com, 203.0.113.0/24, git.example.com:8443
```

## A proxy that opens the encrypted traffic

Many company proxies read encrypted traffic and sign it again with a certificate of their own. Save that certificate as a PEM
file (your administrator has it) and name it:

```
NERVA_CA_BUNDLE=/etc/ssl/company-root.pem
```

It is added to the public certificates; checking is never switched off. The network monitor then says **the proxy can read
the traffic**: such a proxy sees every question to a cloud model, every search and every page. The local model is not affected.

## When something is refused

- **A proxy that is set but cannot be used** stops everything that would go through it, and the message says why. Nerva never
  goes out directly instead. The local model still answers.
- **A site you refuse**, a plugin's host that is not on its list and an address of your home network are refused before the
  proxy hears of them.
- **A name is looked up on this computer first**, so that a web page cannot lead Nerva into your home network. If only the proxy
  can look up names of the internet, set `NERVA_PROXY_RESOLVES=1`. Then the proxy alone decides where such a name leads.
- **The proxy's own refusals** are named: `refused api.example.com (403)`, `asks for a user name and a password (407)`,
  `could not reach api.example.com (502)`, `does not answer`.

The user name and the password of the proxy appear in no log, message, report or page of Nerva, and in no program it starts,
with the one exception under "While Nerva is being repaired".

## What goes which way

| Connection | Through the proxy | Trusts your certificate |
|---|---|---|
| Cloud models, image and video services, key checks | yes | yes |
| Plugins, web search and page reading, OAuth sign-ins | yes | yes |
| Remote MCP servers, other hubs (A2A, room peers) | yes, unless they are at home | yes |
| Telegram | yes, or its own `TELEGRAM_PROXY` | yes |
| Cloud voices | yes | yes |
| Commands, scripts, hooks, local MCP servers, language servers, Nerva's update (`git`, `pip`) | yes, for each program that reads the usual proxy variables | yes, for each program that reads the usual certificate variables |
| The browser | yes, for the sites of its run | no: it trusts what your system trusts, so install the certificate there |
| Local models, search memory (Qdrant), Neo4j, Home Assistant and all else at home | never | yes |
| Mail of Nerva Workspace (SMTP), commands over SSH | no: these are not web connections, so allow them in your firewall | mail: yes |

**Programs** do not get the proxy's address, because it can hold a password that any command could print. They get an address of
this computer, with a password that is made up at each start of Nerva, and Nerva asks the proxy for them. `ping`, `git` over SSH and
other tools that do not speak HTTP find no way out.

## While Nerva is being repaired

After an update that was cut off, the packages that give programs their way out can be the missing ones, and `pip` has to fetch
them. Until they are back:

- without `NERVA_PROXY`, `pip` and `git fetch` get the proxy your computer declares for every program, with the sign-in that
  is in it, as when you run them in a terminal;
- with `NERVA_PROXY`, or with a proxy that only a `.env` file of Nerva names, they get nothing and do not go out directly. The
  repair stops and names the command to run yourself.

The code is `agents/core/outbound.py` (the declaration, the clients) and `agents/core/security/program_door.py` (programs, the
browser); `tests/test_h281_one_way_out.py` runs each row against a real proxy.
