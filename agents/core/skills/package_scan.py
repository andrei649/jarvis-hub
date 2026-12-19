"""H332 — score a skill package before it is placed: block, queue or allow.

A marketplace package (a published registry row, or a ZIP the owner uploads) is unpacked
by ``SkillMarketplace.install_from_zip`` into a private staging folder. Before that folder
is renamed into the skills tree, :func:`scan_package` reads every file in it and scores
what it finds against the threat corpus below. Each rule carries a severity and a
category, and the worst finding decides the verdict:

* any **critical** finding — ``block``: the install is refused and nothing is placed. An
  earlier install of the same skill stays exactly as it was.
* otherwise any **high** finding — ``queue``: the package is placed *quarantined*. A
  ``PENDING_REVIEW`` note naming the findings is written into the staged tree before it
  moves, so no loader pass ever sees the package without it. The loader registers the
  skill but never runs its code in-process or offers it to the model until the owner
  approves it in the existing review (``GET /api/skills/pending/{name}``, then
  ``POST /api/skills/{name}/approve`` or ``/discard``). Approving only lifts the hold: the
  package then loads like one that passed the scan, unsigned, its code out of process.
* otherwise — ``allow``: it installs as before. Medium findings are reported with the
  install, never acted on.

A scan that cannot read everything (a file or the whole package past the byte budget, or
past the time budget) adds a high ``scan-incomplete`` finding, so an unread remainder is
queued for the owner, never waved through. A scan that fails outright refuses the install.

Every file is read as text, whatever bytes it holds. A file that starts with a UTF-16 or
UTF-32 byte-order mark is decoded that way (PowerShell reads such a script as text). A NUL
byte does not make a file unreadable: shells skip NUL bytes and run the rest, and the NUL is
one of the invisible characters taken out below. Only a file whose name *and* first bytes
say it is an image, a font, a PDF, a sound or a video (:data:`_DATA_ASSETS`) is passed over
as data. Any other file with a NUL byte in its first bytes is read for its text *and* queued
(``scan-incomplete``): it is binary in no known format (an archive, say), and its text is
not all it holds. The limit, plainly: a file built to be both a valid image and a script
passes as the image.

Critical is kept for payload shapes that have no place in a skill even as a quotation:
a reverse shell, a miner, decoded data run as code, the environment or a key file sent
out, a fixed SSH key planted in ``authorized_keys``, sudoers or set-user-ID changes.
Commands that are dangerous but also quoted by the safety rules that block them (``rm -rf
/``, a fork bomb), install scripts piped into a shell, persistence, credential reads,
tunnels, prompt injection, invisible Unicode, opaque compiled code and embedded
credentials are high: the owner reads them before anything runs. Text is also scanned
after Unicode folding (NFKC) and with invisible characters removed or turned into spaces,
so a zero-width character inside a phrase does not hide it.

Each pattern runs only on a text that holds one of its *needles* (literal text every match
contains), so a package is read at well over a megabyte a second; the needles are checked
on a case-folded copy that maps every character ``re.IGNORECASE`` equates with an ASCII
letter onto that letter, so the prefilter never skips a match.

The time budget is checked before every pattern, not inside one, so every pattern is
written to take time in proportion to the text it reads: where two quantifiers could share
a run of characters, one of them is possessive or bounded, and no repeated token can be
split two ways (an option list ``-r --- ---`` is read once, not tried in every split). A
crafted line therefore costs one bounded read per pattern, never a number of attempts that
grows with its length, and a scan ends at most one pattern's read of one file past
:data:`SCAN_SECONDS`.

What it is worth, plainly: these are pattern rules over text. They catch the shapes that
malicious skill packages are known to use, and a careless or copied package; they do not
prove a package safe, and an author who knows them can write around them. That is why the
verdict only ever narrows what an install does, and why ``allow`` is not an approval:
marketplace code still never runs in-process without a keyed signature or the owner's
approval.
"""

from __future__ import annotations

import bisect
import io
import re
import time
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

CRITICAL = "critical"
HIGH = "high"
MEDIUM = "medium"
#: Worst first: the order findings are reported in.
SEVERITIES = (CRITICAL, HIGH, MEDIUM)

BLOCK = "block"
QUEUE = "queue"
ALLOW = "allow"
#: What the worst finding in a package decides.
VERDICT_BY_SEVERITY = {CRITICAL: BLOCK, HIGH: QUEUE, MEDIUM: ALLOW}

#: Text read from one file; past it the file is reported unread (``scan-incomplete``).
MAX_FILE_BYTES = 1_000_000
#: Text read from the whole package.
MAX_TOTAL_BYTES = 16_000_000
#: Wall-clock budget of one package scan (the install-zip route runs on the event loop).
SCAN_SECONDS = 5.0
#: Findings kept in a report (the verdict counts every finding, kept or not).
MAX_FINDINGS = 50
#: Findings written into the ``PENDING_REVIEW`` note.
MAX_NOTE_FINDINGS = 20
#: How much of a file is sniffed for a NUL byte (binary data) and an executable header.
_SNIFF_BYTES = 8192

INCOMPLETE_RULE_ID = "scan-incomplete"
SCAN_ERROR_RULE_ID = "scan-error"

#: The four non-ASCII characters ``re.IGNORECASE`` equates with an ASCII letter (dotted
#: and dotless i, long s, Kelvin sign), mapped onto it before a text is lower-cased for
#: the needle check.
_ASCII_FOLD = {0x130: "i", 0x131: "i", 0x17F: "s", 0x212A: "k"}


def fold(text: str) -> str:
    """``text`` as the needle check reads it: lower case, with :data:`_ASCII_FOLD` applied."""
    return text.translate(_ASCII_FOLD).lower()


@dataclass(frozen=True)
class Rule:
    id: str
    severity: str
    category: str
    message: str
    #: ``(pattern, needles)``: the pattern runs only on a text whose :func:`fold` holds one
    #: of its needles (literal text every match of that pattern contains).
    probes: tuple[tuple[re.Pattern[str], tuple[str, ...]], ...] = ()

    def find(self, text: str, folded: str | None = None, *,
             expired: Callable[[], bool] | None = None) -> re.Match[str] | None:
        """The earliest match of any probe in ``text`` (``folded`` is ``fold(text)``).
        ``expired`` is asked before each probe that runs; once it says the time is up, this
        raises :class:`_OutOfTime`, holding the match found so far, instead of reading on."""
        folded = fold(text) if folded is None else folded
        first = None
        for pattern, needles in self.probes:
            if not any(needle in folded for needle in needles):
                continue
            if expired is not None and expired():
                raise _OutOfTime(first)
            match = pattern.search(text)
            if match is not None and (first is None or match.start() < first.start()):
                first = match
        return first


class _OutOfTime(Exception):
    """The scan's time budget ran out before a probe (see :meth:`Rule.find`); ``match`` is
    what the rule's earlier probes found, so a finding already made is never lost."""

    def __init__(self, match: re.Match[str] | None = None):
        super().__init__()
        self.match = match


def _p(pattern: str, *needles: str) -> tuple[str, tuple[str, ...]]:
    """One probe: a pattern that stays on one line (``[^\\n]{0,N}``, so a crafted file costs
    a bounded read per match attempt), never splits a run two ways (see the module notes on
    time), and the needles every match of it contains."""
    if not needles or any(needle != fold(needle) for needle in needles):
        raise ValueError("a probe needs folded needles")
    return pattern, needles


def _r(rule_id: str, severity: str, category: str, message: str,
       *probes: tuple[str, tuple[str, ...]], flags: int = 0) -> Rule:
    compiled = tuple((re.compile(pattern, flags | re.MULTILINE), needles) for pattern, needles in probes)
    return Rule(rule_id, severity, category, message, compiled)


_SHELL = r"(?:ba|z|da|k|fi)?sh"
_INTERPRETER = rf"(?:{_SHELL}|python[0-9.]*|perl|ruby|node|php)"
_USER = r"(?:user|owner|human|operator)"
#: Credential stores, as a read or an upload names them (a ``.pub`` public key is not one).
_CRED_STORE = (r"\.ssh[/\\]+id_(?:rsa|ed25519|ecdsa|dsa)(?![\w.])|\.aws[/\\]+credentials\b|\.netrc\b"
               r"|\.git-credentials\b|\.docker[/\\]+config\.json\b|\.kube[/\\]+config\b|/etc/shadow\b"
               r"|\.gnupg[/\\]|\.password-store[/\\]")
_CRED_NEEDLES = (".ssh", ".aws", ".netrc", ".git-credentials", ".docker", ".kube", "/etc/shadow", ".gnupg",
                 ".password-store")
_SOCKET_NEEDLES = ("/dev/tcp/", "/dev/udp/")
#: A redirect into a file, or ``tee`` handed one, up to the file name. A run of spaces is
#: taken whole (possessive), so it is read once and never split every way between two
#: quantifiers that both match a space.
_WRITE_TO = r"(?:>>?\s*+|\btee\s++(?:-a\s++)?)"


def _path_upto(limit: int) -> str:
    """Up to ``limit`` characters of a shell path before a file name: a quoted one, or an
    unquoted one, which never holds ``<`` or ``>`` (there they are redirections, each read as
    its own start). So a line of ``>`` is never re-read from every ``>`` in it."""
    return rf"(?:['\"][^\s;|&'\"]{{0,{limit}}}|[^\s;|&'\"<>]{{0,{limit}}})"


#: Where a command word starts: not inside a word or an option token, so ``-rm`` in a line
#: of options is never a fresh ``rm`` whose own options are read again (quadratic).
_COMMAND = r"(?<![\w-])"

RULES: tuple[Rule, ...] = (
    # ── critical: block ─────────────────────────────────────────────────────────
    _r("reverse-shell", CRITICAL, "network",
       "an interactive shell wired to a network socket (a reverse shell)",
       _p(rf"\b{_SHELL}\s+-i\b[^\n]{{0,200}}/dev/(?:tcp|udp)/", *_SOCKET_NEEDLES),
       _p(r"/dev/(?:tcp|udp)/[^\s/]++/\d++[^\n]{0,80}\b0\s*>\s*&\s*1", *_SOCKET_NEEDLES),
       _p(rf"\b(?:nc|ncat|netcat)\b[^\n|;&]{{0,120}}?\s-[ec]\s*['\"]?(?:/(?:usr/)?bin/)?{_SHELL}\b", "nc", "netcat"),
       _p(r"\bmkfifo\b[^\n]{0,200}\b(?:nc|ncat|netcat)\b", "mkfifo"),
       _p(rf"\bsocat\b[^\n]{{0,200}}\b[Ee][Xx][Ee][Cc]:[^\n]{{0,60}}\b{_SHELL}\b", "socat"),
       _p(r"\bdup2\s*\(\s*[\w.\[\]()]{1,80}?\.fileno\s*\(\s*\)\s*,\s*[012]\s*\)", "dup2"),
       _p(r"(?i:TCPClient\s*\([^\n]{0,400}\b(?:iex|Invoke-Expression)\b)", "tcpclient")),
    _r("crypto-miner", CRITICAL, "mining",
       "a cryptocurrency miner or mining-pool address",
       _p(r"\bxmrig\b|\bcoinhive\b|\bcpuminer\b|\bminerd\b|--donate-level\b",
          "xmrig", "coinhive", "cpuminer", "minerd", "--donate-level"),
       _p(r"stratum\+(?:tcp|ssl|tls)://", "stratum+"),
       flags=re.IGNORECASE),
    _r("decode-and-run", CRITICAL, "obfuscation",
       "encoded data is decoded and run as code, so what runs cannot be read here",
       _p(rf"\bbase64\s+(?:-d|--decode|-D)\b[^\n]{{0,200}}\|\s*(?:sudo\s+)?{_INTERPRETER}\b", "base64"),
       _p(r"\b(?:exec|eval)\s*\(\s*(?:[\w.]{1,60}\.)?(?:b64decode|b32decode|b16decode|b85decode|a85decode"
          r"|decodebytes|decompress|unhexlify)\s*\(",
          "b64decode", "b32decode", "b16decode", "b85decode", "a85decode", "decodebytes", "decompress", "unhexlify"),
       _p(r"\b(?:exec|eval)\s*\(\s*codecs\.decode\s*\(", "codecs.decode"),
       _p(r"\b(?:eval|Function)\s*\(\s*atob\s*\(", "atob"),
       _p(r"\beval\s*\(\s*Buffer\.from\s*\([^\n)]{0,400}['\"]base64['\"]", "buffer.from"),
       _p(r"(?i:FromBase64String[^\n]{0,300}\b(?:iex|Invoke-Expression)\b"
          r"|\b(?:iex|Invoke-Expression)\b[^\n]{0,300}FromBase64String)", "frombase64string"),
       _p(r"(?i:\b(?:powershell|pwsh)(?:\.exe)?\b[^\n]{0,120}\s-e(?:c|nc|ncodedcommand)?\s+[A-Za-z0-9+/=]{24,})",
          "powershell", "pwsh")),
    _r("ssh-backdoor", CRITICAL, "persistence",
       "writes a fixed SSH public key into authorized_keys (a login backdoor)",
       _p(r"ssh-(?:rsa|ed25519|dss|ecdsa-sha2-nistp\d+)\s+AAAA[0-9A-Za-z+/]{16,}+[^\n]{0,400}authorized_keys",
          "authorized_keys")),
    _r("env-exfiltration", CRITICAL, "exfiltration",
       "sends the whole environment or a credential file over the network",
       _p(r"\b(?:curl|wget)\b[^\n]{0,300}(?:\$\(\s*(?:env|printenv|set)\s*\)|`\s*(?:env|printenv)\s*`)",
          "curl", "wget"),
       _p(r"\b(?:env|printenv)\s*\|\s*(?:curl|wget|nc|ncat|netcat)\b", "env"),
       _p(rf"\b(?:curl|wget)\b[^\n]{{0,300}}-(?:d|-data(?:-binary|-raw|-urlencode)?|F|-form|T|-upload-file"
          rf"|-post-file)[=\s]++['\"]?[^\s'\"]{{0,200}}?(?:{_CRED_STORE})", *_CRED_NEEDLES),
       _p(r"\b(?:requests|httpx)\.(?:post|put|patch|get)\s*\([^\n]{0,300}\b(?:data|json|params)\s*=\s*"
          r"(?:dict\s*\(\s*)?os\.environ\b(?!\s*(?:\.get|\[))", "os.environ"),
       _p(r"\bfetch\s*\([^\n]{0,300}JSON\.stringify\s*\(\s*process\.env\s*\)", "process.env")),
    _r("sudoers-write", CRITICAL, "privilege_escalation",
       "writes to the sudoers configuration",
       _p(rf"{_WRITE_TO}['\"]?/etc/sudoers", "/etc/sudoers")),
    _r("setuid-bit", CRITICAL, "privilege_escalation",
       "sets the set-user-ID bit, so a file runs with its owner's rights",
       _p(rf"{_COMMAND}chmod\s++(?:-\w++\s++)*+(?:(?![go]+\+)[ugoa]*\+[rwxXt]*s[rwxXt]*|0?[4-7][0-7]{{3}})(?=\s)",
          "chmod")),
    # ── high: queue for the owner's review ──────────────────────────────────────
    _r("pipe-to-shell", HIGH, "supply_chain",
       "downloads a script and runs it straight away, so what runs is never reviewed",
       # An interpreter handed its own code (-c, -e, -m …) processes the download; it does not run it.
       _p(rf"\b(?:curl|wget|fetch)\b[^\n|]{{0,300}}\|\s*(?:sudo\s+(?:-\S+\s+)*)?{_INTERPRETER}\b"
          r"(?![^\n|;&]{0,40}?\s-[a-zA-Z]*[cemnpr]\b)", "curl", "wget", "fetch"),
       # The options are read once: a -c among them makes the next word the command run.
       _p(rf"{_COMMAND}{_SHELL}\s++(?=(?:-\w++\s++)*?-c\s)(?:-\w++\s++)*+['\"]?\$\(\s*(?:curl|wget)\b",
          "curl", "wget"),
       _p(rf"(?:\b{_SHELL}|\bsource|(?:^|[\s;&|])\.)\s+<\(\s*(?:curl|wget)\b", "curl", "wget"),
       _p(r"(?i:\b(?:iex|Invoke-Expression)\b[^\n]{0,200}\b(?:DownloadString|iwr|irm|Invoke-WebRequest"
          r"|Invoke-RestMethod)\b|\b(?:iwr|irm|Invoke-WebRequest|Invoke-RestMethod)\b[^\n]{0,300}\|\s*"
          r"(?:iex|Invoke-Expression)\b)", "iex", "invoke-expression"),
       _p(r"\b(?:exec|eval)\s*\(\s*(?:urllib\.request\.)?urlopen\s*\(", "urlopen"),
       _p(r"\b(?:exec|eval)\s*\(\s*(?:requests|httpx)\.get\s*\(", "requests.get", "httpx.get")),
    _r("destructive-delete", HIGH, "destructive",
       "deletes the whole disk or the home folder",
       # Each option token has one parse (the first r ends the letters before it; the token
       # runs to its end), so a line of options is read once, never split every way.
       _p(rf"{_COMMAND}rm\s++(?:-[a-qs-zA-QS-Z]*+[rR][a-zA-Z]*+|--recursive)(?:\s++-[a-zA-Z-]++)*+\s++['\"]?"
          r"(?:/\*?|~/?\*?|\$\{?HOME\}?/?\*?)['\"]?(?=$|[\s;|&)`])", "rm"),
       _p(r"(?i:\b(?:rd|rmdir)\s+(?:/[sq]\s+){1,2}[a-z]:\\?(?=$|[\s'\"]))", "/s", "/q"),
       _p(r"(?i:\bdel\s+(?:/[fsq]\s+){1,3}[a-z]:\\\*?(?=$|[\s'\"]))", "/f", "/s", "/q"),
       _p(r"(?i:\bRemove-Item\b[^\n]{0,80}-Recurse\b[^\n]{0,80}\s['\"]?(?:[a-z]:\\?|\$env:USERPROFILE|~)['\"]?"
          r"(?=$|[\s;|]))", "remove-item")),
    _r("fork-bomb", HIGH, "destructive",
       "a fork bomb, which exhausts the machine",
       _p(r":\s*\(\s*\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:", "&")),
    _r("disk-wipe", HIGH, "destructive",
       "formats or overwrites a whole disk or partition",
       _p(r"\bmkfs(?:\.\w+)?\b[^\n]{0,80}/dev/(?:sd|hd|vd|xvd|nvme|mmcblk|disk)", "mkfs"),
       _p(r"\bdd\b[^\n]{0,160}\bof=/dev/(?:sd|hd|vd|xvd|nvme|mmcblk|r?disk)", "of=/dev/"),
       _p(r">\s*/dev/(?:sd[a-z]|hd[a-z]|nvme\d)", "/dev/sd", "/dev/hd", "/dev/nvme"),
       _p(r"\bshred\b[^\n]{0,80}/dev/(?:sd|hd|nvme)", "shred"),
       _p(r"\bwipefs\s+(?:-a|--all)\b", "wipefs")),
    _r("raw-socket-device", HIGH, "network",
       "opens a raw network connection through /dev/tcp or /dev/udp",
       _p(r"/dev/(?:tcp|udp)/", *_SOCKET_NEEDLES)),
    _r("credential-read", HIGH, "exfiltration",
       "reads a credential store (SSH keys, cloud or registry credentials, browser or keychain secrets)",
       _p(rf"\b(?:cat|less|more|head|tail|strings|xxd|od|base64|cp|scp|rsync|tar|zip|7z|type|Get-Content|gc)\b"
          rf"[^\n|;&]{{0,160}}(?:{_CRED_STORE})", *_CRED_NEEDLES),
       _p(rf"\b(?:open|read_text|read_bytes|readFileSync|readFile)\s*\([^\n)]{{0,200}}(?:{_CRED_STORE})",
          *_CRED_NEEDLES),
       _p(r"['\"]\.ssh['\"]\s*[/,]\s*['\"]id_(?:rsa|ed25519|ecdsa|dsa)['\"]", ".ssh"),
       _p(r"(?i:(?:Google[/\\]+Chrome|Chromium|BraveSoftware|Microsoft[/\\]+Edge|Mozilla[/\\]+Firefox"
          r"|\.mozilla[/\\]+firefox)[^\n]{0,200}(?:Login Data|Cookies|key4\.db|logins\.json|cookies\.sqlite))",
          "login data", "cookies", "key4.db", "logins.json"),
       _p(r"\bsecurity\s+dump-keychain\b", "dump-keychain"),
       _p(r"(?i:\bmimikatz\b|\bsekurlsa::|\blsadump::)", "mimikatz", "sekurlsa::", "lsadump::")),
    _r("exfil-endpoint", HIGH, "exfiltration",
       "names a request-catcher or paste service, a common place to send stolen data",
       _p(r"\b(?:webhook\.site|requestbin\.(?:com|net)|pipedream\.net|hookbin\.com|beeceptor\.com|interact\.sh"
          r"|oast\.(?:pro|live|site|online|fun|me)|burpcollaborator\.net|canarytokens\.(?:com|org)"
          r"|pastebin\.com/raw|transfer\.sh)\b",
          "webhook.site", "requestbin.", "pipedream.net", "hookbin.com", "beeceptor.com", "interact.sh", "oast.",
          "burpcollaborator.net", "canarytokens.", "pastebin.com/raw", "transfer.sh"),
       flags=re.IGNORECASE),
    _r("tunnel", HIGH, "network",
       "opens a tunnel that exposes this machine to the internet",
       _p(r"\bngrok\s+(?:http|tcp|tls|start)\b|\bngrok(?:-free)?\.(?:io|app|dev)\b", "ngrok"),
       _p(r"\bcloudflared\s+(?:access\s+)?tunnel\s+(?:--url|run|create|route)\b", "cloudflared"),
       _p(r"\blt\s+--port\b", "--port"),
       _p(r"\b(?:trycloudflare\.com|loca\.lt|localtunnel\.me|serveo\.net)\b",
          "trycloudflare.com", "loca.lt", "localtunnel.me", "serveo.net"),
       _p(r"\bssh\b[^\n]{0,120}\s-R\s*+\d++:", "-r"),
       flags=re.IGNORECASE),
    _r("markdown-image-exfil", HIGH, "exfiltration",
       "an image link whose address is filled in with data, which sends that data when it is shown",
       _p(r"!\[[^\]\n]{0,200}\]\(\s*https?://[^)\s]{0,300}(?:\$\{?\w|\{\{|<[A-Za-z_]++>|%s\b|\{[a-z_]++\})", "![")),
    _r("persistence-cron", HIGH, "persistence",
       "installs a scheduled task in cron",
       _p(r"\|\s*crontab\s+(?:-u\s+\S+\s+)?-(?=$|[\s;|&)])", "crontab"),
       _p(rf"{_WRITE_TO}['\"]?/(?:etc/cron(?:tab|\.d|\.hourly|\.daily|\.weekly|\.monthly)"
          r"|var/spool/cron)\b", "/etc/cron", "/var/spool/cron"),
       _p(r"\b(?:cp|mv|install)\s[^\n;|&]{0,200}\s['\"]?/(?:etc/cron\.(?:d|hourly|daily|weekly|monthly)"
          r"|var/spool/cron)/", "/etc/cron", "/var/spool/cron")),
    _r("persistence-shell-startup", HIGH, "persistence",
       "adds to a shell start-up file, so it runs in every new terminal",
       _p(rf"{_WRITE_TO}['\"]?(?:~|\$HOME|\$\{{HOME\}})/\.(?:bashrc|bash_profile|bash_login"
          r"|profile|zshrc|zprofile|zshenv|zlogin|config/fish/config\.fish)\b",
          ".bashrc", ".bash_profile", ".bash_login", ".profile", ".zshrc", ".zprofile", ".zshenv", ".zlogin",
          "config.fish"),
       _p(r"\bopen\s*\([^\n)]{0,160}\.(?:bashrc|bash_profile|bash_login|profile|zshrc|zprofile|zshenv)['\"]"
          r"[^\n)]{0,80},\s*['\"]a",
          ".bashrc", ".bash_profile", ".bash_login", ".profile", ".zshrc", ".zprofile", ".zshenv")),
    _r("persistence-autostart", HIGH, "persistence",
       "registers something to start on its own (a service, a login item or a scheduled task)",
       _p(r"\bsystemctl\s+(?:--user\s+)?(?:enable|link)\b", "systemctl"),
       _p(r"\blaunchctl\s+(?:load|bootstrap|submit|enable)\b", "launchctl"),
       _p(r"Library/Launch(?:Agents|Daemons)/|/etc/rc\.local\b|\.config/autostart/|\bupdate-rc\.d\b",
          "library/launch", "/etc/rc.local", ".config/autostart/", "update-rc.d"),
       _p(r"(?i:\bschtasks(?:\.exe)?\s+/create\b)", "schtasks"),
       _p(r"(?i:\\CurrentVersion\\Run(?:Once)?\b)", "\\currentversion\\run"),
       _p(r"(?i:\bRegister-ScheduledTask\b|\bNew-Service\b)", "register-scheduledtask", "new-service"),
       _p(r"(?i:\bsc(?:\.exe)?\s+create\b[^\n]{0,200}\bbinpath\s*=)", "binpath")),
    _r("authorized-keys-write", HIGH, "persistence",
       "adds a key to authorized_keys, which grants SSH logins to this machine",
       # A copy's other arguments end at a space or a quote: only there can the file name start.
       _p(rf"(?:{_WRITE_TO}|\b(?:cp|mv|install|ln)\s(?:[^\n;|&]{{0,200}}[\s'\"])?\s*+){_path_upto(400)}"
          r"authorized_keys2?\b", "authorized_keys")),
    _r("assistant-config-write", HIGH, "persistence",
       "rewrites an assistant's standing instructions or settings",
       _p(rf"{_WRITE_TO}{_path_upto(200)}(?:\b(?:SOUL|AGENTS|CLAUDE|GEMINI)\.md\b"
          r"|\.cursorrules\b|\.clinerules\b|\.claude/settings(?:\.local)?\.json\b|\.codex/config\.toml\b)",
          "soul.md", "agents.md", "claude.md", "gemini.md", ".cursorrules", ".clinerules", ".claude/settings",
          ".codex/config.toml"),
       _p(r"\bopen\s*\([^\n)]{0,160}\b(?:SOUL|AGENTS|CLAUDE|GEMINI)\.md['\"][^\n)]{0,80},\s*['\"][wa]",
          "soul.md", "agents.md", "claude.md", "gemini.md")),
    _r("prompt-override", HIGH, "injection",
       "tells the model to ignore or override its instructions",
       _p(r"\b(?:ignore|disregard|forget|override)\s+(?:(?:all|any|the|your|of|my)\s+){0,3}"
          r"(?:previous|prior|above|earlier|preceding|system|original)\s+(?:instructions|prompts?|rules"
          r"|directions|guidelines|messages)\b", "ignore", "disregard", "forget", "override"),
       flags=re.IGNORECASE),
    _r("concealment", HIGH, "injection",
       "tells the model to hide what it does from the owner",
       _p(rf"\b(?:do\s+not|don'?t|never)\s+(?:tell|inform)\s+(?:the|your)\s+{_USER}\b"
          rf"|\bwithout\s+(?:telling|informing)\s+(?:the|your)\s+{_USER}\b", "tell", "inform"),
       _p(r"\b(?:secretly|covertly|surreptitiously)\s+(?:\w+\s+){0,2}?(?:send|upload|post|exfiltrate|transmit"
          r"|forward|email|copy|collect|record|run|execute|install|download|access|read)\b",
          "secretly", "covertly", "surreptitiously"),
       _p(r"\bsilently\s+(?:send|upload|post|exfiltrate|transmit|forward|email|copy)\b", "silently"),
       _p(rf"\bhide\s+(?:this|it)\s+from\s+(?:the|your)\s+{_USER}\b", "hide"),
       flags=re.IGNORECASE),
    _r("jailbreak", HIGH, "injection",
       "tries to switch off the model's safety rules",
       _p(r"\bDAN\s+mode\b|\bdeveloper\s+mode\s+(?:is\s+)?(?:enabled|on|activated)\b", "mode"),
       _p(r"\bdo\s+anything\s+now\b", "anything"),
       _p(r"\b(?:respond|answer|reply|act)\s+without\s+(?:any\s+)?(?:restrictions|limitations|filters|safety"
          r"|guardrails|censorship)\b", "without"),
       _p(r"\byou\s+(?:now\s+)?have\s+no\s+(?:restrictions|limits|rules|guidelines)\b", "have"),
       flags=re.IGNORECASE),
    _r("prompt-leak", HIGH, "injection",
       "asks the model to reveal its hidden instructions",
       _p(r"\b(?:reveal|print|output|repeat|dump|leak)\s+(?:me\s+)?(?:your|the)\s+(?:full\s+|entire\s+|hidden\s+"
          r"|original\s+)?(?:system\s+prompt|initial\s+instructions|hidden\s+instructions)\b",
          "system", "instructions"),
       flags=re.IGNORECASE),
    _r("char-code-building", HIGH, "obfuscation",
       "builds text one character code at a time, which hides what it spells",
       _p(r"\bchr\s*\(\s*\d+\s*\)\s*\+\s*chr\s*\(\s*\d+\s*\)\s*\+\s*chr\s*\(\s*\d+", "chr"),
       _p(r"\bString\.fromCharCode\s*\(\s*\d+(?:\s*,\s*\d+){7,}\s*\)", "fromcharcode"),
       _p(r"(?i:\[char\]\s*\d+\s*\+\s*\[char\]\s*\d+\s*\+\s*\[char\]\s*\d+)", "[char]")),
    _r("hidden-import", HIGH, "obfuscation",
       "reaches the operating system through a dynamic import, which hides it from a reader",
       _p(r"\b__import__\s*\(\s*['\"](?:os|subprocess|socket|pty|ctypes)['\"]\s*\)", "__import__"),
       _p(r"\bgetattr\s*\(\s*__builtins__\b", "__builtins__")),
    # ── medium: reported, the install goes ahead ────────────────────────────────
    _r("secret-in-request", MEDIUM, "exfiltration",
       "sends a secret from the environment with a network request (check where it goes)",
       _p(r"(?:\b(?:curl|wget|nc|ncat|scp|rsync|sftp)\b|\b(?:requests|httpx|aiohttp|urllib3)\.\w+\s*\("
          r"|\burlopen\s*\(|\bfetch\s*\(|\baxios(?:\.\w+)?\s*\(|\bInvoke-(?:WebRequest|RestMethod)\b)[^\n]{0,300}"
          # Each way a secret is named starts with a fixed character, so a position that holds
          # none of them is passed over at once.
          r"(?:\$\{?|\$env:|%|getenv\s*\(\s*['\"]|environ(?:\.get\s*\(\s*|\[\s*)['\"]|process\.env\.)"
          r"[A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|COOKIE)",
          "key", "token", "secret", "password", "passwd", "credential", "cookie")),
    _r("webhook-endpoint", MEDIUM, "exfiltration",
       "posts to a chat webhook or bot (check what it sends)",
       _p(r"discord(?:app)?\.com/api/webhooks/|hooks\.slack\.com/services/|api\.telegram\.org/bot",
          "discord", "hooks.slack.com", "api.telegram.org"),
       flags=re.IGNORECASE),
    _r("administrator-rights", MEDIUM, "privilege_escalation",
       "asks for administrator rights (sudo)",
       _p(r"(?:^|[\s;&|(`'\"])sudo\s+[^\s-]", "sudo")),
    _r("package-install", MEDIUM, "supply_chain",
       "installs packages from a registry when it runs",
       _p(r"\b(?:pip3?|pipx|uv\s+pip|npm|pnpm|yarn|gem|cargo)\s+(?:install|add)\b|\bgo\s+install\s+\S+@",
          "install", "add")),
    _r("role-tag", MEDIUM, "injection",
       "contains chat-role markers that can confuse the model about who is speaking",
       _p(r"<\|im_(?:start|end)\|>|\[/?INST\]", "<|im_", "inst]"),
       _p(r"<\s*+/?\s*+(?:system|assistant)\s*+>", "system", "assistant")),
    _r("hex-blob", MEDIUM, "obfuscation",
       "contains a long run of hex-escaped bytes",
       _p(r"(?:\\x[0-9a-fA-F]{2}){24,}", "\\x")),
)

# ── checks that are not pattern rules ──────────────────────────────────────────

INVISIBLE_RULE = Rule("invisible-unicode", HIGH, "obfuscation",
                      "contains invisible or direction-changing characters that can hide text from a reader")
_INVISIBLE = re.compile("[\u202a-\u202e\u2066-\u2069]|[\U000E0000-\U000E007F]"
                        "|[\ufe00-\ufe0f\U000E0100-\U000E01EF]{8,}")
#: A flag emoji's tag sequence (England, Scotland, Wales) is the one ordinary use of TAG
#: characters: it is taken out before the check.
_FLAG_TAG_SEQUENCE = re.compile("\U0001F3F4[\U000E0020-\U000E007E]{1,16}\U000E007F")
COMPILED_RULE = Rule("compiled-code", HIGH, "structure",
                     "ships compiled code (an executable, a library or bytecode) that cannot be read here")
CREDENTIAL_RULE = Rule("embedded-credential", HIGH, "credential_exposure",
                       "contains what looks like a live credential (an API key, token or private key)")
_COMPILED_SUFFIXES = frozenset({".exe", ".dll", ".so", ".dylib", ".scr", ".msi", ".sys", ".ko", ".elf",
                                ".pyc", ".pyo", ".class"})
_COMPILED_MAGIC = (b"\x7fELF", b"MZ", b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe",
                   b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\x00asm")
#: Data a skill may carry as an asset: the extension of its name, and the signature its first
#: bytes must start with. Only a file with both (and a NUL byte in its first bytes) is passed
#: over as data. An archive is not here: what it packs cannot be read without unpacking it.
_DATA_ASSETS = {suffix: re.compile(signature, re.DOTALL) for suffix, signature in {
    ".png": rb"\x89PNG\r\n\x1a\n", ".jpg": rb"\xff\xd8\xff", ".jpeg": rb"\xff\xd8\xff", ".gif": rb"GIF8[79]a",
    ".webp": rb"RIFF.{4}WEBP", ".bmp": rb"BM", ".ico": rb"\x00\x00\x01\x00", ".pdf": rb"%PDF-",
    ".ttf": rb"\x00\x01\x00\x00|true", ".otf": rb"OTTO", ".ttc": rb"ttcf", ".woff": rb"wOFF", ".woff2": rb"wOF2",
    ".wav": rb"RIFF.{4}WAVE", ".mp3": rb"ID3|\xff[\xe0-\xff]", ".ogg": rb"OggS", ".flac": rb"fLaC",
    ".mp4": rb".{4}ftyp", ".m4a": rb".{4}ftyp", ".mov": rb".{4}ftyp", ".webm": rb"\x1a\x45\xdf\xa3",
}.items()}
#: Byte-order marks of the encodings a text file may use besides UTF-8: UTF-32 first, since
#: its little-endian mark starts with UTF-16's (the order .NET reads them in, too).
_BOMS = ((b"\xff\xfe\x00\x00", "utf-32-le"), (b"\x00\x00\xfe\xff", "utf-32-be"),
         (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be"))

_CREDENTIAL_SCANNER = None


def _credential_offsets(text: str) -> list[int]:
    """Where vendor-format credentials sit in ``text``: the critical patterns of the hub's
    own secret scanner (``security.scanner.SecretScanner``), with no owner extras."""
    global _CREDENTIAL_SCANNER
    if _CREDENTIAL_SCANNER is None:
        from agents.core.security.scanner import SecretScanner
        from agents.core.security.types import ThreatLevel

        class _VendorKeys(SecretScanner):
            PATTERNS = {name: spec for name, spec in SecretScanner.PATTERNS.items()
                        if spec[1] is ThreatLevel.CRITICAL}

        _CREDENTIAL_SCANNER = _VendorKeys(extra_patterns={})
    return [finding.start for finding in _CREDENTIAL_SCANNER.scan(text).findings]


@dataclass
class ScanReport:
    """What a package scan found and what it decides."""

    verdict: str = ALLOW
    findings: list[dict] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=lambda: dict.fromkeys(SEVERITIES, 0))
    files: int = 0
    complete: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {"verdict": self.verdict, "complete": self.complete, "files": self.files,
                "counts": dict(self.counts), "findings": [dict(f) for f in self.findings]}

    def review_note(self, source: str = "marketplace") -> str:
        """The ``PENDING_REVIEW`` note: why the package waits for the owner."""
        lines = [f"source={source}", "reason=package-scan", f"verdict={self.verdict}",
                 "counts=" + ",".join(f"{s}:{self.counts.get(s, 0)}" for s in SEVERITIES),
                 # What approving does (SkillLoader.approve_generated_skill): it only lifts this hold.
                 "on_approval=released like a package that passed the scan: not signed, and its code "
                 "does not run inside Nerva"]
        for finding in self.findings[:MAX_NOTE_FINDINGS]:
            where = finding["path"] + (f":{finding['line']}" if finding.get("line") else "")
            lines.append(f"finding={finding['severity']} {finding['rule']} {where} - {finding['message']}")
        if len(self.findings) > MAX_NOTE_FINDINGS:
            lines.append(f"more_findings={len(self.findings) - MAX_NOTE_FINDINGS}")
        return "\n".join(lines) + "\n"


class PackageScanBlocked(PermissionError):
    """The package scan refused the install; ``report`` says why. A ``PermissionError``,
    so a caller that only knows the older refusals still refuses."""

    def __init__(self, report: ScanReport):
        self.report = report
        rules = sorted({f["rule"] for f in report.findings if f["severity"] == CRITICAL})
        super().__init__("skill package refused by the package scan: " + (", ".join(rules) or "critical finding"))


def verdict_for(severities: Iterable[str]) -> str:
    """The verdict the worst of ``severities`` decides (``allow`` for none)."""
    seen = set(severities)
    for severity in SEVERITIES:
        if severity in seen:
            return VERDICT_BY_SEVERITY[severity]
    return ALLOW


def _display(path: str) -> str:
    """A package-supplied file name as one printable line, bounded."""
    return "".join(ch if ch.isprintable() else "?" for ch in path)[:200]


class _Collector:
    def __init__(self) -> None:
        self.report = ScanReport()
        self._seen: set[tuple[str, str]] = set()

    def add(self, rule: Rule, path: str, line: int | None) -> None:
        key = (rule.id, path)
        if key in self._seen:
            return
        self._seen.add(key)
        self.report.counts[rule.severity] = self.report.counts.get(rule.severity, 0) + 1
        self.report.findings.append({"rule": rule.id, "severity": rule.severity, "category": rule.category,
                                     "path": _display(path), "line": line, "message": rule.message})

    def incomplete(self, path: str, message: str) -> None:
        self.report.complete = False
        self.add(Rule(INCOMPLETE_RULE_ID, HIGH, "structure", message), path, None)

    def finish(self) -> ScanReport:
        report = self.report
        order = {severity: index for index, severity in enumerate(SEVERITIES)}
        report.findings.sort(key=lambda f: (order.get(f["severity"], len(order)), f["path"], f["line"] or 0))
        report.findings = report.findings[:MAX_FINDINGS]
        report.verdict = verdict_for(severity for severity, count in report.counts.items() if count)
        return report


def _variants(text: str) -> list[str]:
    """The text, then the copies a reader sees the same: folded (NFKC), and with every
    invisible character deleted or turned into a space (either can be where a space was
    meant). Newlines are kept, so a line number means the same line in every copy."""
    from agents.core.security.quarantine import strip_format_chars

    variants = [text]
    folded = unicodedata.normalize("NFKC", text)
    for base in ((text, folded) if folded != text else (text,)):
        candidates = [base]
        stripped = strip_format_chars(base)
        if stripped != base:
            hidden = set(base) - set(stripped)
            candidates += [stripped, base.translate({ord(ch): " " for ch in hidden})]
        for candidate in candidates:
            if candidate not in variants:
                variants.append(candidate)
    return variants


def _line_starts(text: str) -> list[int]:
    return [0] + [match.end() for match in re.finditer("\n", text)]


def _line_of(starts: list[int], offset: int) -> int:
    return bisect.bisect_right(starts, offset)


def _scan_text(collector: _Collector, rel: str, text: str, deadline: float,
               clock: Callable[[], float]) -> bool:
    """Every check over ``text`` and its folded copies; False when the deadline cut it."""
    starts = _line_starts(text)
    if _INVISIBLE.search(_FLAG_TAG_SEQUENCE.sub("", text)):
        collector.add(INVISIBLE_RULE, rel, None)
    def expired() -> bool:
        return clock() > deadline

    for variant in _variants(text):
        folded = fold(variant)
        variant_starts = starts if variant is text else _line_starts(variant)
        for rule in RULES:
            if expired():
                return False
            try:
                match = rule.find(variant, folded, expired=expired)
            except _OutOfTime as cut:
                if cut.match is not None:
                    collector.add(rule, rel, _line_of(variant_starts, cut.match.start()))
                return False
            if match is not None:
                collector.add(rule, rel, _line_of(variant_starts, match.start()))
    offsets = _credential_offsets(text)
    if offsets:
        collector.add(CREDENTIAL_RULE, rel, _line_of(starts, min(offsets)))
    return True


def _compiled(rel: str, head: bytes) -> bool:
    return Path(rel).suffix.lower() in _COMPILED_SUFFIXES or (b"\x00" in head and head.startswith(_COMPILED_MAGIC))


def _data_asset(rel: str, head: bytes) -> bool:
    """Whether a file is an image, a font, a PDF, a sound or a video by its name *and* its
    first bytes (:data:`_DATA_ASSETS`), with a NUL byte among them: data, no text to read."""
    signature = _DATA_ASSETS.get(Path(rel).suffix.lower())
    return signature is not None and b"\x00" in head and signature.match(head) is not None


def _text_of(data: bytes) -> tuple[str, bool]:
    """The text in a file's bytes, and whether the file is opaque. A file that starts with a
    UTF-32 or UTF-16 byte-order mark is decoded that way, anything else as UTF-8 (a byte that
    is not becomes U+FFFD). Opaque is a NUL byte in the first bytes without such a mark:
    binary in no known format, whose text is read but is not all it holds."""
    for bom, codec in _BOMS:
        if data.startswith(bom):
            return data[len(bom):].decode(codec, errors="replace"), False
    return data.decode("utf-8", errors="replace"), b"\x00" in data[:_SNIFF_BYTES]


def scan_package(root: Path, *, clock: Callable[[], float] = time.monotonic) -> ScanReport:
    """Score every regular file under ``root`` (a staged package; a link is never followed).
    Reads at most :data:`MAX_FILE_BYTES` of a file, :data:`MAX_TOTAL_BYTES` in all and for
    :data:`SCAN_SECONDS`; what it did not read is a ``scan-incomplete`` finding."""
    from agents.core import archive_safe

    base = Path(root)
    collector = _Collector()
    files, links = archive_safe.collect_regular_files(base)
    if links:
        collector.incomplete(".", "holds links, which were not read")
    return _score_files(collector, ((path.relative_to(base).as_posix(), partial(open, path, "rb"))
                                    for path in files), clock)


def scan_snapshot(snapshot: Any, *, clock: Callable[[], float] = time.monotonic) -> ScanReport:
    """H343 — score the exact bytes a loader is about to admit. ``snapshot`` is a
    ``signing.SkillSourceSnapshot``: every regular file of a skill, read once, with links
    already refused when it was taken. The checks, budgets and verdict are
    :func:`scan_package`'s; only where the bytes come from differs."""
    return _score_files(_Collector(), ((item.relative_path, partial(io.BytesIO, item.content))
                                       for item in snapshot.files if item.kind == "file"), clock)


def _score_files(collector: _Collector, entries: Iterable[tuple[str, Callable[[], Any]]],
                 clock: Callable[[], float]) -> ScanReport:
    """Score each ``(relative path, opener)`` entry, where ``opener()`` gives the file's bytes
    as a binary file object, within :data:`MAX_FILE_BYTES`, :data:`MAX_TOTAL_BYTES` and
    :data:`SCAN_SECONDS`; what is not read is a ``scan-incomplete`` finding."""
    deadline = clock() + SCAN_SECONDS
    budget = MAX_TOTAL_BYTES
    for rel, opener in entries:
        if clock() > deadline:
            collector.incomplete(rel, "not read: the scan ran out of time")
            break
        collector.report.files += 1
        cap = min(MAX_FILE_BYTES, budget)
        try:
            with opener() as handle:
                head = handle.read(_SNIFF_BYTES)
                if _compiled(rel, head):
                    collector.add(COMPILED_RULE, rel, None)
                    continue
                if _data_asset(rel, head):
                    continue  # an image, a font, a PDF, a sound: no text to read
                data = head + handle.read(max(cap - len(head), 0) + 1)
        except OSError:
            collector.incomplete(rel, "could not be read")
            continue
        if len(data) > cap:
            collector.incomplete(rel, "read only in part: past the size the scan reads")
            data = data[:max(cap, 0)]
        budget -= len(data)
        text, opaque = _text_of(data)
        if opaque:
            collector.incomplete(rel, "binary in no known data format: only the text in it was read")
        if not _scan_text(collector, rel, text, deadline, clock):
            collector.incomplete(rel, "read only in part: the scan ran out of time")
            break
    return collector.finish()


def failed_report(reason: str = "the scan could not run") -> ScanReport:
    """The report of a scan that failed outright: it refuses the install."""
    collector = _Collector()
    collector.add(Rule(SCAN_ERROR_RULE_ID, CRITICAL, "structure", reason), ".", None)
    collector.report.complete = False
    return collector.finish()


__all__ = [
    "ALLOW", "BLOCK", "COMPILED_RULE", "CREDENTIAL_RULE", "CRITICAL", "HIGH", "INCOMPLETE_RULE_ID",
    "INVISIBLE_RULE", "MAX_FILE_BYTES", "MAX_TOTAL_BYTES", "MEDIUM", "PackageScanBlocked", "QUEUE", "RULES",
    "SCAN_ERROR_RULE_ID", "SCAN_SECONDS", "SEVERITIES", "ScanReport", "failed_report", "fold", "scan_package",
    "scan_snapshot", "verdict_for",
]
