# Official sources: where to get Nerva and where to ask for help

Nerva has one home: **<https://github.com/andrei649/jarvis-hub>**. The product is called Nerva and the
repository `jarvis-hub`. Nothing else is official: not a website, a mirror, a package on PyPI or npm,
an app in a store, or a fork, whatever its name says.

## Download

| What | Official address |
| --- | --- |
| Source code | <https://github.com/andrei649/jarvis-hub> |
| Releases | <https://github.com/andrei649/jarvis-hub/releases>: `jarvis-<version>.tar.gz` or `.zip`, with `SHA256SUMS` |
| Installer for Linux and macOS | <https://raw.githubusercontent.com/andrei649/jarvis-hub/main/install.sh>, which clones the source above |
| Container image | `ghcr.io/andrei649/nerva`, tagged with the version. `stable` is the newest full release, `latest` the newest release candidate |

[`INSTALL.md`](INSTALL.md) has the steps for each system.

What you cannot get yet:

- **The container image cannot be pulled by the public yet.** The release workflow pushes it with each
  tagged release, but 1.0.0 was cut before that step existed, and the package starts private until the
  maintainer makes it public. Until then `docker pull` answers `denied`. Build the image from the
  source instead: `docker compose -f docker-compose.quickstart.yml up --build`.
- **Homebrew and winget do not offer Nerva yet.** Each release after 1.0.0 carries the two manifests,
  which point at the Releases page above. A `nerva` package you find there today is not this one.
- **There is no ready-made Windows executable.** You can build one from the source, see
  [`PACKAGING.md`](PACKAGING.md).

## Verify a download

Download `SHA256SUMS` from the same release into the same folder, then:

```bash
sha256sum --ignore-missing -c SHA256SUMS         # Linux
shasum -a 256 --ignore-missing -c SHA256SUMS     # macOS
```

```powershell
Get-FileHash .\jarvis-<version>.zip -Algorithm SHA256   # Windows: compare with the line in SHA256SUMS
```

The answer must be `OK` for the file you downloaded. This shows that the file is the one on the release
page. It does not show who made it, because the checksums come from the same page. Release 1.0.0 is
not signed. The release workflow can sign later ones (`.asc` files), and this page will then name the key.

If a check fails, delete the file and report it as a security problem.

## Get help

1. [`TROUBLESHOOTING.md`](TROUBLESHOOTING.md) and [`FAQ.md`](FAQ.md) answer the common problems.
   `python scripts/doctor.py` names what is wrong with an install and changes nothing.
2. A bug or a question: <https://github.com/andrei649/jarvis-hub/issues>. Issues are public, so leave out
   keys, tokens and private text.

No other support address is official. Never send keys or passwords to someone who offers help.

## Report a security problem

Do not open a public issue. Use the private form:
<https://github.com/andrei649/jarvis-hub/security/advisories/new>, or email the maintainer at the address on
the GitHub profile. [`SECURITY.md`](../SECURITY.md) says what to include and when to expect an answer.
