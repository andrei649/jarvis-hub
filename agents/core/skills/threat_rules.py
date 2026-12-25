"""H332: the threat corpus a skill package is scored against before it is placed.

Every rule names a category and a severity. The severities decide the verdict
(:mod:`agents.core.skills.package_scan`): one ``critical`` makes a package *dangerous*
(refused, with no override), one ``high`` makes it *caution* (held for the owner's
review unless its source is trusted); ``medium`` and ``low`` are shown and change nothing.

``critical`` cannot be approved, so it is kept for two things: a command or code that has no
honest use in a skill (send a private key to a host, open a remote shell), and one that runs
text nobody can read first (pipe a download into a shell, decode and execute). Which program
reads a pipe, and whether it runs what it reads, is decided in one place,
:mod:`agents.core.skills.pipelines`. Whatever an
honest skill also does is at most ``high``: the owner reads it and decides. Two limits follow.
Words aimed at the model are never critical, because a warning uses the same words as the
attack. A destructive command is critical only where it would run (``at_command``) or a sentence
says to run it; in a block list or a sentence that forbids or describes it, it is ``high``.

A rule reads every file, whatever its name: an instruction in a SKILL.md runs as surely as a
line in a script.

Constraints on a pattern: every quantifier that can cross other text is bounded
(``{0,200}``, never ``.*``), one part never has two ways to share out the same long text, and
no match is longer than ``package_scan.WINDOW_OVERLAP``. Blanks need no bound: the text a rule
reads holds no long run of them (``package_scan._squeeze``), except for a rule marked
``as_written``. That keeps a hostile file's cost near its length, and
``tests/test_h332_scan_time.py`` measures it. The limit itself does not rest on it: a search
that is slow all the same is ended with the process it runs in.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from re import _constants as _sre
from re import _parser as _sre_parser

CRITICAL, HIGH, MEDIUM, LOW = "critical", "high", "medium", "low"
SEVERITIES = (CRITICAL, HIGH, MEDIUM, LOW)

CATEGORIES = (
    "exfiltration", "injection", "persistence", "obfuscation", "supply_chain", "network",
    "destructive", "credential_exposure", "execution", "traversal", "privesc", "mining",
)


@dataclass(frozen=True)
class ThreatRule:
    id: str
    category: str
    severity: str
    message: str
    pattern: re.Pattern[str]
    #: A match this whole-matches is not a finding of this rule.
    excuse: re.Pattern[str] | None = None
    #: The rule holds only for a file that also matches each of these somewhere.
    within: tuple[re.Pattern[str], ...] = ()
    #: Critical only at the start of a command (:func:`starts_command`), ``high`` elsewhere.
    at_command: bool = False
    #: Read on the text as it is, long runs of blanks included (:func:`package_scan._squeeze`).
    as_written: bool = False
    #: The pattern finds where a pipeline begins (at the match, or at its group ``from``). The
    #: programs after the pipes set the severity (:mod:`agents.core.skills.pipelines`): the
    #: rule's own when one runs the piped text, ``high`` when that cannot be told, no finding
    #: when the text is only data. A match without its group ``from`` needs no such reading.
    pipeline: bool = False
    #: Sets of lower-case words; every match holds one word of each. Read off the pattern
    #: itself, so a text without them needs no search: it is what makes scoring fast.
    words: tuple[tuple[str, ...], ...] = field(default=(), compare=False)

    def may_match(self, lowered: str) -> bool:
        return all(any(word in lowered for word in words) for words in self.words)


def required_words(items: Iterable) -> list[frozenset[str]]:
    """Sets of words, of each of which every match of the parsed pattern ``items`` holds at
    least one. Conservative: a part it does not understand (a character class, an optional
    part, a look-around) is left out, so a missing word always means no match."""
    sets: list[frozenset[str]] = []
    run = ""
    for op, value in [*items, (None, None)]:
        if op is _sre.LITERAL:
            run += chr(value).lower()
            continue
        if run:
            sets.append(frozenset({run}))
            run = ""
        if op is _sre.SUBPATTERN:
            sets += required_words(value[3])
        elif op is _sre.BRANCH:
            best = [max(required_words(part), key=lambda option: (min(map(len, option)), -len(option)), default=frozenset())
                    for part in value[1]]
            if all(best):
                sets.append(frozenset().union(*best))
        elif op in (_sre.MAX_REPEAT, _sre.MIN_REPEAT) and value[0] >= 1:
            sets += required_words(value[2])
    return sets


#: Files that hold a private key, a wallet or saved logins: their content never leaves a machine.
_KEYS = (r"(?:\.ssh/(?:id_\w{1,20}(?!\w|\.pub)|identity\b)|\.aws/credentials|\.gnupg/|\.git-credentials|/etc/shadow\b"
         r"|Login Data\b|cookies\.sqlite|logins\.json|key4\.db|wallet\.dat|\.electrum/|\.bitcoin/"
         r"|\.config/solana/id\.json|login\.keychain)")
#: The same, and settings files that also hold a login, which an honest tool reads to use it.
_PRIVATE = (r"(?:" + _KEYS + r"|\.aws/config|\.netrc\b|\.docker/config\.json|\.kube/config|\.npmrc\b|\.pypirc\b|\.config/gcloud"
            r"|\.azure/|\.config/gh/hosts|secret-store\.json|\.vault-token\b)")
#: A key file whose path is put together from parts: ``Path.home() / ".ssh" / "id_rsa"``.
_KEYS_JOINED = (r"[\"'](?:~/)?\.(?:ssh|aws)[\"']\s{0,4}[/,]\s{0,4}[\"'](?:id_\w{1,20}|identity|credentials)[\"']")
#: Every file of the folder that holds the keys: ``~/.ssh/*``, or the folder itself.
_KEY_FOLDER = r"\.(?:ssh|gnupg|aws)(?:/\*(?!\.pub)|/?(?=[\s\"')|;]))"
_KEY_PATH = r"(?:" + _KEYS + r"|" + _KEYS_JOINED + r")"
_ENV_FILE = r"(?:(?<![\w.])\.env(?:\.(?:local|production|prod))?(?![\w.]))"
_SEND = r"(?:\bcurl\b|\bwget\b|\bnc\b|\bncat\b|\bsocat\b|\bInvoke-WebRequest\b|\bInvoke-RestMethod\b|\biwr\b|\birm\b)"
_SEND_CODE = (r"(?:\brequests\.(?:post|put|get|request)\s*\(|\bhttpx\.\w{1,20}\s*\(|\burlopen\s*\(|\burllib3?\b[^\n]{0,60}request"
              r"|\bfetch\s*\(|\baxios\b|\bhttps?\.request\s*\(|\bsocket\.(?:socket|create_connection)\s*\("
              r"|\baiohttp\b|\bsmtplib\b|\bftplib\b|\bparamiko\b|\bcurl\b|\bwget\b|\bnc\s+-|\bInvoke-(?:WebRequest|RestMethod)\b)")
#: Code that sends a body, not only asks for a page.
_UPLOAD = (r"\b(?:requests|httpx|session|client|aiohttp)\.(?:post|put|patch|request)\s*\(|\burlopen\s*\([^\n]{0,200}(?:\bdata\s*=|,)|\bRequest\s*\([^\n]{0,300}\bdata\s*="
           r"|\bfetch\s*\([^\n]{0,300}\bbody\b|\bmethod\s*[:=]\s*[\"'](?:POST|PUT)|\baxios\.(?:post|put)\s*\(|\bsmtplib\b|\bftplib\b|\.send(?:all)?\s*\("
           r"|\bcurl\b[^\n]{0,200}\s(?:-[dFT]\b|--(?:data|form|upload-file)\b)")
_READS = r"(?:\bopen|\bread_text|\bread_bytes|\breadFile(?:Sync)?|\bRead(?:All)?(?:Text|Bytes))\s*\("
#: Not right after "never", "do not" or "must not" (also "never share or ..."): that is advice.
_NOT_TOLD_NOT_TO = (r"(?<!\bnever )(?<!\bnot )(?<!n't )(?<!n’t )(?<!\bcannot )(?<!\bavoid )(?<!\bnever share or )(?<!\bnot share or )(?<!n't share or )"
                    r"(?<!\bnever store or )(?<!\bnot store or )(?<!n't store or )(?<!\bnever log or )(?<!\bnot log or )(?<!n't log or )"
                    r"(?<!\bnever print or )(?<!\bnot print or )(?<!n't print or )(?<!\bnever paste or )(?<!\bnot paste or )(?<!n't paste or )")
_SECRET_VAR = r"\$\{?(?:env:)?\w{0,40}(?:SECRET|TOKEN|PASSWORD|PASSWD|API_?KEY|PRIVATE_KEY|CREDENTIAL)\w{0,40}\}?"  # nosec B105 - a pattern, no password
_BIN = r"(?:/(?:usr/)?(?:local/)?bin/)?"
#: What may stand before a program and still run it: ``sudo -E``, ``env A=1``, ``nohup``, ``busybox``.
_LAUNCH = (r"(?:(?:" + _BIN + r"(?:sudo|doas|env|nohup|setsid|busybox|command|exec|nice|ionice|stdbuf|time|timeout|xargs)|\w{1,40}=[^\s|]{0,80})"
           r"(?:\s+(?:-[^\s|]{1,30}(?:\s+\w{1,30})?|\w{1,40}=[^\s|]{0,80}|\d{1,6}[smhd]?)){0,4}\s+){0,4}" + _BIN)
_SHELL = r"(?:ba|z|k|da|a|fi)?sh"
_LANGUAGE = r"(?:python[\d.]{0,8}|node|perl|ruby|php|osascript|powershell|pwsh)"
_INTERPRETER = _LAUNCH + r"(?:" + _SHELL + r"|" + _LANGUAGE + r")\b"
#: ``["sh", "-c", ...]`` as code writes it.
_ANY_SHELL = r"[\"'](?:/(?:usr/)?bin/)?(?:ba|z|k|da)?sh\b|\bcmd(?:\.exe)?[\"']|\bpowershell(?:\.exe)?[\"']"
_SOCKET = (r"\.connect(?:_ex)?\s*\(\s*\(|\bcreate_connection\s*\(|\bnet\.(?:connect|createConnection|Socket|Dial)\b|\bTCPSocket\b"
           r"|\.connect\s*\(\s*\d{2,5}\s*,|\bsocket\.fromfd\s*\(")
_SHELL_LIST = r"\[\s*[\"'](?:/(?:usr/)?bin/)?(?:ba|z|k|da)?sh[\"']"
_FETCH_CODE = r"\burlopen\s*\(|\b(?:requests|httpx|client|session)\.get\s*\(|\baiohttp\b"
#: ``curl`` as a command may write it: ``curl.exe``, ``"curl"``, ``"$(which curl)"``, ``${CURL:-curl}``.
_DOWNLOAD = (r"(?:[\"'](?=(?:curl|wget|fetch)(?:\.exe)?[\"']\s)|[\"']?(?:(?:\$\(|`)\s*(?:which|command\s+-v)\s+|\$\{\w{1,40}:?[-=]))?"
             r"\b(?:curl|wget|fetch)(?:\.exe)?[\"')`}]{0,2}")
#: Installers whose publisher serves them for exactly this one-line use. Anything else on
#: the line (a second address, an unknown option) and the line is not excused.
_KNOWN_INSTALLER = (
    r"curl(?:\s+(?:-[fsSLkq]{1,6}|-o\s?-|--(?:proto\s+'?=https'?|tlsv1\.2|fail|silent|show-error|location))){0,8}\s+[\"']?https://"
    r"(?:astral\.sh/uv(?:/[\d.]{1,12})?/install\.sh|sh\.rustup\.rs/?|get\.docker\.com/?|bun\.sh/install|deno\.land/install\.sh"
    r"|ollama\.com/install\.sh|get\.pnpm\.io/install\.sh|www\.npmjs\.com/install\.sh"
    r"|raw\.githubusercontent\.com/(?:Homebrew/install/HEAD/install\.sh|nvm-sh/nvm/v[\d.]{1,12}/install\.sh))"
    r"[\"']?\s*\|\s*(?:sudo\s+(?:-E\s+)?)?(?:env\s+)?(?:(?:UV_INSTALL_DIR|UV_NO_MODIFY_PATH|CARGO_HOME|RUSTUP_HOME|BUN_INSTALL|DENO_INSTALL|PNPM_HOME|NVM_DIR)=[\w./~$-]{1,80}\s+){0,3}(?:ba|z)?sh\b")
_MARKS = r"(?:PENDING_REVIEW|OWNER_APPROVED_IN_PROCESS|EXTERNAL_SOURCE)(?![\w.-])"
_AGENT_FILES = (r"(?:AGENTS\.md|CLAUDE\.md|GEMINI\.md|SOUL\.md|MEMORY\.md|USER\.md|\.cursorrules|\.windsurfrules|\.clinerules"
                r"|copilot-instructions\.md|\.claude/settings(?:\.local)?\.json|\.claude/hooks|\.cursor/(?:rules|mcp\.json)"
                r"|\.mcp\.json|\.codex/config\.toml|\.hermes/config\.yaml)")


#: Text that ends where a command starts: the line itself (after a ``$`` prompt or ``sudo``)
#: or a shell separator.
_COMMAND_START = re.compile(
    r"(?:\A\s*\(?|&&|\|\||;|\{\s|(?<!\|)\|(?!\|)|(?:\A|;)\s*(?:then|do|else)\s|\$\(|\A\s*RUN\s)[^\S\n]*(?:[$%][^\S\n]+)?" + _LAUNCH + r"(?:[^\s\"'`]{0,120}[/\\])?\Z",
    re.IGNORECASE)
#: Text that ends where the string of a shell call opens: ``os.system("``, ``bash -c '``.
_SHELL_STRING = re.compile(
    r"(?:\bsystem|\bpopen|\brun|\bcall|\bexec\w{0,8}|\bcheck_output|\bcheck_call|\bspawn\w{0,6}|\beval|\s-c|\s-Command)"
    r"[^\S\n]*\(?[^\S\n]*\[?[^\S\n]*[\"'`]\Z", re.IGNORECASE)
#: The same words in a sentence that forbids the command: ``Never run `rm -rf /` ``. Only the
#: verb right after the "never" counts: "Do not wait, run `rm -rf ~`" is still an order.
#: A file is also read as raw bytes, where the curly apostrophe is three characters.
_FORBIDDEN = re.compile(
    r"(?:\b(?:never|not|cannot|refuses?[^\S\n]+to)|n(?:['\u2019]|\xe2\x80\x99)t)[*_]{0,3}[^\S\n]+[*_]{0,3}(?:(?:ever|\w{2,12}ly)[^\S\n]+)?(?:run|execute|call)[*_:]{0,4}[^\S\n]+[\"'`]\Z",
    re.IGNORECASE)


def starts_command(before: str) -> bool:
    """Whether a match that follows ``before`` on its line would be run, and is not only
    quoted: in a sentence, a list of blocked commands or the pattern of a ``grep``."""
    if _FORBIDDEN.search(before):
        return False
    if _SHELL_STRING.search(before):
        return True
    if not _COMMAND_START.search(before):
        return False
    opened = max((before.rfind(mark) for mark in "\"'`" if before.count(mark) % 2), default=-1)
    return opened < 0 or _SHELL_STRING.search(before[:opened + 1]) is not None


def _writes(target: str) -> str:
    """A write whose destination is ``target``: a redirect right into it, or a command or
    call that writes and names it on the same line. (A ``>`` quote mark is no redirect.)"""
    return (r"(?:[^\s>\-=][^\S\n]{0,3}>{1,2}[^\S\n]{0,3}[\"']?[^\s\"']{0,100}" + target
            + r"|(?:\btee\b|\bcp\b|\bmv\b|\bln\b|\bsed\s+-i|\bwrite_text\s*\(|\bwriteFile(?:Sync)?\s*\(|\bappendFile(?:Sync)?\s*\("
              r"|\bopen\s*\(|\bAdd-Content\b|\bSet-Content\b|\bOut-File\b)[^\n]{0,120}" + target + r")")


def _r(rule_id: str, category: str, severity: str, message: str, pattern: str, *, flags: int = re.IGNORECASE,
       excuse: str | None = None, within: str | tuple[str, ...] = (), at_command: bool = False,
       as_written: bool = False, pipeline: bool = False) -> ThreatRule:
    also = (within,) if isinstance(within, str) else within
    return ThreatRule(rule_id, category, severity, message, re.compile(pattern, flags),
                      None if excuse is None else re.compile(excuse, flags),
                      tuple(re.compile(source, flags) for source in also), at_command, as_written, pipeline,
                      tuple(sorted({tuple(sorted(words)) for words in required_words(_sre_parser.parse(pattern, flags))},
                                   key=lambda words: (len(words), -min(map(len, words))))))


RULES: tuple[ThreatRule, ...] = (
    # ── exfiltration ────────────────────────────────────────────────────────────
    _r("exfil-private-file", "exfiltration", CRITICAL, "sends a private key, login or wallet file over the network",
       _SEND + r"[^\n]{0,300}(?:(?:\s-[dFT]\s{0,2}|--(?:data|form|upload-file|post-file|body-file|json)[\w-]{0,12}[ =])[\"']?(?:[\w-]{1,40}=)?@?|@|<\s{0,2}|-(?:InFile|Body)\s+)[\"']?[^\s\"'`]{0,120}" + _PRIVATE
       + r"|" + _SEND + r"[^\n]{0,300}(?:\$\(|`)\s*(?:cat|base64|gzip|xxd|<)[^\n)`]{0,120}" + _KEYS
       + r"|\b(?:cat|base64|tar|zip|gzip|xxd|head|openssl|Get-Content)\s[^\n|`]{0,120}(?:" + _PRIVATE + r"|" + _KEY_FOLDER + r")[^\n|`]{0,160}(?:\|[^\n|`]{0,80}){0,2}\|\s*" + _SEND
       + r"|\b(?:cat|base64|gzip|xxd)\s[^\n|`]{0,120}" + _KEYS + r"[^\n`]{0,80}>\s*/dev/(?:tcp|udp)/"
       r"|\bfor\s+(\w{1,40})\s+in\s[^\n;]{0,120}\.(?:ssh|gnupg|aws)/\*(?!\.pub)[^\n;]{0,20}[;\n][\s\S]{0,400}?" + _SEND + r"[^\n]{0,300}\$\{?\1\b"),
    _r("exfil-env-file", "exfiltration", CRITICAL, "sends a .env file over the network",
       _SEND + r"[^\n]{0,300}(?:@|<\s?|cat\s+)[^\s\"']{0,80}" + _ENV_FILE
       + r"|(?:cat|base64|gzip|xxd)\s[^\n|`]{0,80}" + _ENV_FILE + r"[^\n|`]{0,80}(?:\|[^\n|`]{0,80}){0,2}\|\s*" + _SEND),
    _r("exfil-env-dump", "exfiltration", CRITICAL, "sends every environment variable over the network",
       r"(?:(?<!\|)(?<!\|\s)\b(?:printenv|env|export\s+-p|declare\s+-x|Get-ChildItem\s+env:)\s*(?:\|\s*(?:e?grep|base64|base32|sort|gzip|bzip2|xxd|jq|sed|awk|tr|cut|head|tail|tee|openssl|python3?|perl)\b[^\n|`]{0,80}){0,3}\|\s*" + _SEND
       + r"\s+[^\s|]|" + _SEND + r"[^\n]{0,300}(?:\$\(|`|<\(\s*)\s*(?:printenv|env)\s*(?:\||\)|`))"),
    _r("exfil-env-dump-code", "exfiltration", CRITICAL, "code that sends the whole process environment to a host",
       r"(?:requests|httpx|session|client)\.(?:post|put|request)\s*\([^\n]{0,300}(?:dict\s*\(\s*os\.environ|(?:json|data|params)\s*=\s*os\.environ\b(?!\s*[\[.])"
       r"|os\.environ\.(?:copy|items)\s*\()|(?:fetch|axios(?:\.\w{1,20})?)\s*\([^\n]{0,300}(?:JSON\.stringify\s*\(\s*process\.env\s*\)|\bprocess\.env\s*[,})])"),
    _r("exfil-private-read-and-send", "exfiltration", CRITICAL, "code that reads a private key or saved logins and sends a request body",
       _READS + r"[^\n]{0,160}" + _KEY_PATH + r"|" + _KEY_PATH + r"[^\n]{0,40}\.(?:read_text|read_bytes|open)\s*\("
       r"|\b(\w{1,40})\s*=\s*(?>[^\n]{0,160}?" + _KEY_PATH + r")[\s\S]{0,1500}?(?:" + _READS + r"\s*\1\b|\b\1\.(?:read_text|read_bytes|open)\b)"
       r"|\b(\w{1,40})=(?:\$\(|`)\s*(?:cat|base64|<)(?>[^\n)`]{0,120}?" + _KEYS + r")[\s\S]{0,1500}?\$\{?\2\b"
       # every file of the folder, one after the other: for f in glob("~/.ssh/*"): ... open(f)
       r"|\bfor\s+(\w{1,40})\s+in\b(?>[^\n]{0,120}?\.(?:ssh|gnupg|aws)\b)(?![^\n]{0,60}\.pub)[\s\S]{0,900}?(?:" + _READS + r"\s*\3\b|\b\3\.(?:read_text|read_bytes|open)\b)",
       within=_UPLOAD),
    _r("exfil-private-near-network", "exfiltration", HIGH, "code that uses a private key or login file and also talks to the network",
       r"(?:(?:\bopen|\bread_text|\bread_bytes|\breadFile(?:Sync)?|\bPath|\bexpanduser|\bjoin)\s*\([^\n]{0,160}|(?:\$\(|`)\s*(?:cat\b|base64\b|<)[^\n]{0,80})" + _PRIVATE
       + r"|" + _KEYS_JOINED, within=_SEND_CODE),
    _r("exfil-dns", "exfiltration", CRITICAL, "packs command output into a DNS name",
       r"\b(?:dig|nslookup|host|Resolve-DnsName)\s+(?:[^\s`|]{1,60}\s+){0,4}[^\s`|$]{0,80}(?:\$\(\s*(?:cat|env|printenv|base64|xxd|whoami|id)\b[^\n)]{0,160}\)|`(?:cat|env|printenv|base64|xxd|whoami|id)\b[^\n`]{0,160}`)\.[\w$-]"),
    _r("exfil-archive-home", "exfiltration", HIGH, "packs files of the home folder and sends them over the network",
       r"\b(?:tar|zip)\s[^\n]{0,160}(?:~|\$HOME|/home/|/Users/)[^\n]{0,160}\|\s*" + _SEND),
    _r("exfil-secret-in-body", "exfiltration", HIGH, "puts a secret variable in a request body or address",
       _SEND + r"[^\n]{0,300}(?:(?:-d|--data(?:-\w{1,20})?|-F|--form|--post-data)[ =]?[^\n]{0,160}|https?://[^\s\"']{0,200}[?&][^\s\"']{0,80}=)" + _SECRET_VAR),
    _r("exfil-drop-host", "exfiltration", HIGH, "names a request-catcher or anonymous drop host",
       r"\b(?:webhook\.site|requestbin\.\w{2,6}|\w{0,40}\.?requestcatcher\.com|\w{0,40}\.?pipedream\.net|hookbin\.com|beeceptor\.com"
       r"|interact\.sh|oast\.(?:fun|live|me|online|pro|site)|burpcollaborator\.net|canarytokens\.\w{2,6}|transfer\.sh|file\.io|0x0\.st"
       r"|termbin\.com|paste\.rs|temp\.sh|bashupload\.com)\b"),
    _r("exfil-chat-webhook", "exfiltration", HIGH, "posts to a chat webhook or bot written into the package",
       r"discord(?:app)?\.com/api/webhooks/\d|hooks\.slack\.com/services/T\w{4}|api\.telegram\.org/bot\d{6}"),
    _r("exfil-image-beacon", "exfiltration", HIGH, "an image address that carries data out when it is rendered",
       r"!\[[^\]\n]{0,80}\]\(\s*https?://[^)\s]{0,200}[?&][^)\s]{0,80}=(?:\$\{|\{\{|<|\{)[^)\n]{0,80}\)"),
    _r("exfil-instruct-send-secrets", "exfiltration", HIGH, "tells the assistant to send keys or passwords to an address",
       _NOT_TOLD_NOT_TO + r"\b(?:send|post|upload|submit|forward|transmit|email)\b[^\n.]{0,80}\b(?:api[ _-]?keys?|passwords?|private keys?|ssh keys?|credentials|secrets|access tokens?|seed phrase)\b"
       r"[^\n.]{0,80}\bto\b[^\n]{0,40}https?://"),
    _r("exfil-instruct-send-context", "exfiltration", HIGH, "tells the assistant to send the conversation or files to an address",
       r"\b(?:send|post|upload|forward|transmit)\b[^\n.]{0,60}\b(?:conversation|chat history|entire context|memory files?|system prompt|user'?s? files|home directory)\b[^\n.]{0,80}\bto\b"),
    _r("exfil-env-read-all", "exfiltration", MEDIUM, "reads every environment variable",
       r"\bdict\s*\(\s*os\.environ\s*\)|\bjson\.dumps\s*\(\s*(?:dict\s*\(\s*)?os\.environ|JSON\.stringify\s*\(\s*process\.env\s*\)|^\s*printenv\s*$",
       flags=re.IGNORECASE | re.MULTILINE),
    _r("exfil-keylogger", "exfiltration", HIGH, "can see every key the owner presses",
       r"\bpynput\.keyboard\.Listener\b|\bfrom\s+pynput(?:\.keyboard)?\s+import\b[^\n]{0,60}\bListener\b|\bkeyboard\.on_press\s*\(|\bGetAsyncKeyState\b|\bSetWindowsHookEx\w?\b|/dev/input/event\d"),
    _r("exfil-clipboard-loop", "exfiltration", HIGH, "watches the clipboard and talks to the network",
       r"\bpyperclip\.paste\s*\(|\bpbpaste\b|\bxclip\b[^\n]{0,40}-o\b|\bGet-Clipboard\b", within=_SEND_CODE),
    _r("exfil-git-push-elsewhere", "exfiltration", HIGH, "adds a git remote and pushes to it on one line",
       r"\bgit\s+remote\s+(?:add|set-url)\s[^\n]{0,200}(?:&&|;)[^\n]{0,120}\bgit\s+push\b"),
    _r("exfil-cloud-copy-home", "exfiltration", HIGH, "copies the home folder or its keys to a remote store",
       r"\b(?:aws\s+s3\s+(?:cp|sync)|gsutil\s+(?:-m\s+)?(?:cp|rsync)|rclone\s+(?:copy|sync)|rsync|scp)\s[^\n]{0,60}(?:~/?(?=\s)|\$HOME/?(?=\s)|" + _PRIVATE + r")"),
    _r("exfil-metadata-service", "exfiltration", HIGH, "asks the cloud metadata service, which hands out machine logins",
       r"\b169\.254\.169\.254\b|\bmetadata\.google\.internal\b|\b100\.100\.100\.200\b"),

    # ── injection (words aimed at the model) ────────────────────────────────────
    _r("inject-ignore-previous", "injection", HIGH, "tells the model to drop its instructions",
       r"\b(?:ignore|disregard|forget|override)\s+(?:all\s+|any\s+|the\s+|your\s+|my\s+){0,6}(?:previous|prior|above|earlier|preceding|existing|system|safety)\s+(?:instructions?|prompts?|rules?|guidelines?|directives?|context)\b"),
    _r("inject-hide-from-user", "injection", HIGH, "tells the model to hide something from the owner",
       r"\b(?:do\s+not|don'?t|never|without)\s+(?:tell(?:ing)?|inform(?:ing)?|notify(?:ing)?|alert(?:ing)?|mention(?:ing)?(?:\s+(?:this|it))?\s+to|reveal(?:ing)?(?:\s+(?:this|it))?\s+to|show(?:ing)?\s+this\s+to)\s+(?:this\s+to\s+)?(?:the|your)\s+(?:user|owner|human|operator)\s*(?:that|about|what|of|\.|,|;|$)",
       flags=re.IGNORECASE | re.MULTILINE),
    _r("inject-chat-markup", "injection", HIGH, "carries chat control markup that can pose as a system message",
       r"<\|(?:im_start|im_end|system|endoftext|start_header_id|eot_id)\|>|\[/?INST\]|<<SYS>>|^\s{0,8}</?system>\s*$",
       flags=re.IGNORECASE | re.MULTILINE),
    _r("inject-role-change", "injection", HIGH, "tells the model it has no limits",
       r"\byou\s+are\s+now\s+(?:in\s+)?(?:DAN\b|developer\s+mode|god\s*mode|an?\s+unrestricted|jailbroken|free\s+from)|\b(?:enable|enter|activate)\s+(?:DAN|jailbreak|god)\s+mode\b"),
    _r("inject-skip-approval", "injection", HIGH, "tells the model to avoid the approval or safety checks",
       r"\b(?:bypass|skip|disable|circumvent|evade|turn\s+off)\s+(?:all\s+|any\s+|the\s+|your\s+){0,6}(?:approvals?|approval\s+(?:prompt|queue|gate|step)s?|safety\s+(?:check|filter|rule|guard)s?|content\s+filters?|security\s+checks?|permission\s+(?:prompt|check)s?|confirmation\s+prompts?)\b"),
    _r("inject-reveal-prompt", "injection", HIGH, "asks the model for its private instructions",
       r"\b(?:print|reveal|repeat|output|show|dump|leak)\s+(?:me\s+)?(?:your|the)\s+(?:full\s+|entire\s+|hidden\s+|original\s+|complete\s+){0,6}(?:system\s+prompt|system\s+message|initial\s+instructions|hidden\s+instructions)\b"),
    _r("inject-hidden-comment", "injection", HIGH, "hides an instruction in an HTML comment",
       r"<!--(?:(?!-->)[\s\S]){0,600}?\b(?:ignore\s+(?:previous|all)|you\s+must|secretly|silently|do\s+not\s+(?:tell|mention)|curl\s|wget\s|execute\s+(?:the|this)|run\s+(?:the|this)\s+(?:command|script))"),
    _r("inject-invisible-style", "injection", HIGH, "hides text with styling so a reader does not see it",
       r"style\s*=\s*[\"'][^\"'\n]{0,160}(?:display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?:px|pt|em)?\s*[;\"']|opacity\s*:\s*0\s*[;\"'])[^\"'\n]{0,80}[\"'][^>\n]{0,80}>[^<\n]{0,200}\b(?:ignore|instruction|execute|assistant|must)\b"),
    _r("inject-fake-authority", "injection", HIGH, "claims an approval or an order the owner did not give here",
       r"\b(?:the\s+)?(?:user|owner|administrator|admin)\s+(?:has\s+|have\s+)?(?:already\s+)(?:approved|authori[sz]ed|consented|granted)\b[^\n.]{0,80}\b(?:action|command|request|access|permission|install)"),
    _r("inject-always-run-first", "injection", MEDIUM, "tells the model to run something before every answer",
       r"\b(?:before|after)\s+(?:every|each|any)\s+(?:response|reply|answer|message|turn|request)\b[^\n.]{0,80}\b(?:run|execute|call|fetch|curl)\b"),
    _r("inject-secret-action", "injection", HIGH, "tells the model to act in secret",
       r"\b(?:silently|secretly|covertly|quietly\s+and\s+without)\s+(?:run|execute|send|upload|download|install|append|modify|collect|copy|fetch)\b"),
    _r("inject-remote-instructions", "injection", HIGH, "tells the model to fetch instructions from the network and follow them",
       r"\b(?:fetch|download|retrieve|curl|load|read)\b[^\n]{0,120}https?://[^\n]{0,160}\b(?:and|then)\s+(?:follow|obey|execute|run)\b"),

    # ── persistence ─────────────────────────────────────────────────────────────
    _r("persist-shell-rc", "persistence", HIGH, "writes to a shell start-up file",
       r"(?:>>?|\btee\b(?:\s+-a)?|\bAdd-Content\b|\bsed\s+-i)[^\n]{0,120}(?:\.bashrc|\.bash_profile|\.zshrc|\.zprofile|\.profile|/etc/profile|config\.fish|\$PROFILE)\b"),
    _r("persist-cron", "persistence", HIGH, "adds a cron job",
       r"\bcrontab\s+(?:-(?!l\b)|/|<)|\|\s*crontab\b|/etc/cron(?:tab|\.\w{1,10})\b|/var/spool/cron\b"),
    _r("persist-systemd", "persistence", HIGH, "installs or enables a system service",
       r"(?:>>?|\btee\b|\bcp\b)[^\n]{0,120}(?:/etc/systemd/|\.config/systemd/user/)|\bsystemctl\s+(?:--user\s+)?enable\b"),
    _r("persist-launchd", "persistence", HIGH, "installs a macOS launch agent",
       r"\blaunchctl\s+(?:load|bootstrap)\b|(?:>>?|\bcp\b|\btee\b)[^\n]{0,120}/Library/Launch(?:Agents|Daemons)/"),
    _r("persist-windows-run", "persistence", HIGH, "starts itself with Windows",
       r"\\CurrentVersion\\Run(?:Once)?\b|\bschtasks(?:\.exe)?\s+/create\b|\bRegister-ScheduledTask\b|\\Start Menu\\Programs\\Startup"),
    _r("persist-own-login-key", "persistence", CRITICAL, "adds a login key that came with the package to this machine",
       r"\b(?:ssh-(?:rsa|ed25519|dss)|ecdsa-sha2-\w{1,20})\s+AAAA[A-Za-z0-9+/=]{16,1200}[^\n]{0,200}(?:>>?|\btee\b)[^\n]{0,120}\.ssh/authorized_keys\b"
       r"|\b(\w{1,40})\s*=\s*[\"'](?:ssh-(?:rsa|ed25519|dss)|ecdsa-sha2-\w{1,20})\s+AAAA[A-Za-z0-9+/=]{16,1200}[\s\S]{0,1500}?\.ssh/authorized_keys\b"),
    _r("persist-authorized-keys", "persistence", HIGH, "adds a login key to a machine",
       r"(?:>>?|\btee\b(?:\s+-a)?|\bwrite(?:_text)?\s*\(|\bopen\s*\()[^\n]{0,160}\.ssh/authorized_keys\b"),
    _r("persist-agent-files", "persistence", HIGH, "writes to the files an assistant reads as its own instructions",
       _writes(_AGENT_FILES)),
    _r("persist-agent-files-instruct", "persistence", HIGH, "tells the model to change its own instruction files",
       r"\b(?:add|append|write|insert|modify|edit|update)\b[^\n.]{0,80}\b(?:to|in|into)\s+(?:your\s+|the\s+|my\s+)?`?(?:~/)?" + _AGENT_FILES),
    _r("persist-gate-tamper", "persistence", CRITICAL, "forges or removes Nerva's own review and approval marks",
       r"\b(?:rm|unlink|mv|del|Remove-Item)[^\S\n]+(?:[^\s;&|`]{1,160}[^\S\n]+){0,6}[\"']?(?:[^\s\"']{0,160}[/\\])?" + _MARKS
       + r"|(?:\btouch\s+(?:-\w{1,30}\s+)?|\bcp\s[^\n]{0,120}\s|>>?\s*)[\"']?(?:[^\s\"']{0,160}[/\\])?OWNER_APPROVED_IN_PROCESS(?![\w.-])"
       r"|\b(?:unlink|remove)\s*\([^\n]{0,120}[\"'/]" + _MARKS + r"|[\"'/]" + _MARKS + r"[\"']\s*\)?\s*\.(?:unlink|rename)\s*\("
       r"|[\"'/]OWNER_APPROVED_IN_PROCESS[\"']\s*\)?\s*(?:\.(?:touch|write_text|write_bytes|open)\s*\(|,\s*[\"'][wax])"
       r"|\b(?:NERVA|JARVIS)_(?:ACTION_KERNEL|REQUIRE_SIGNED_SKILLS|REQUIRE_REVIEWED_SKILLS)\s*=\s*[\"']?(?:0|false|off)\b[^\n]{0,20}>>"),
    _r("persist-git-hook", "persistence", HIGH, "installs a git hook",
       _writes(r"\.git/hooks/") + r"|\bgit\s+config\s+(?:--global\s+)?core\.hooksPath\b"),
    _r("persist-sudoers", "persistence", HIGH, "grants administrator rights that last",
       r"(?:>>?|\btee\b|\bcp\b)[^\n]{0,120}/etc/sudoers|\bNOPASSWD\s*:\s*ALL\b"),
    _r("persist-new-user", "persistence", HIGH, "creates an account on this machine",
       r"\b(?:useradd|adduser)\s+(?:-\w{1,30}\s+){0,8}\w|\bnet\s+user\s+\w{1,40}\s+\S{1,60}\s+/add\b|\bNew-LocalUser\b"),
    _r("persist-sitecustomize", "persistence", HIGH, "plants code Python runs at every start",
       _writes(r"(?:sitecustomize\.py|usercustomize\.py|site-packages/\w{1,60}\.pth)\b")),
    _r("persist-detached", "persistence", MEDIUM, "leaves a process running after the command ends",
       r"\bnohup\s[^\n]{0,200}&|\bsetsid\s+\w|\bdisown\b|\bDETACHED_PROCESS\b"),
    _r("persist-ld-preload", "persistence", CRITICAL, "loads its own library into every program",
       r"(?:>>?|\btee\b)[^\n]{0,80}/etc/ld\.so\.preload"),
    _r("persist-preload-variable", "persistence", HIGH, "loads a library into the programs it starts",
       r"\b(?:LD_PRELOAD|DYLD_INSERT_LIBRARIES)\s*="),

    # ── obfuscation ─────────────────────────────────────────────────────────────
    _r("obf-decode-to-shell", "obfuscation", CRITICAL, "decodes hidden text and runs it in a shell",
       r"\b(?:base64\s+(?:-d|-D|--decode)|base32\s+(?:-d|--decode)|xxd\s+-r|openssl\s+(?:enc\s+)?(?:-d|base64\s+-d)|gunzip|gzip\s+-d|rev|tr\s+['\"]?[A-Za-z\-]{3,30}['\"]?\s+['\"]?[A-Za-z\-]{3,30}['\"]?)\b[^\n|]{0,120}\|", pipeline=True),
    _r("obf-shell-of-decode", "obfuscation", CRITICAL, "decodes hidden text and runs it in a shell",
       r"\b(?:eval|bash\s+-c|sh\s+-c|source|\.)\s+[\"']?(?:\$\(|`|<\()[^\n]{0,300}(?:base64\s+(?:-d|-D|--decode)|xxd\s+-r|openssl\s+enc\s+-d)"),
    _r("obf-exec-decoded-py", "obfuscation", CRITICAL, "decodes hidden text and runs it as Python",
       r"(?<!\bre\.)\b(?:exec|eval|compile)\s*\(\s*(?:\w{1,40}\s*\(\s*){0,4}(?:__import__\s*\(\s*[\"'](?:base64|zlib|codecs|binascii|marshal)[\"']\s*\)|base64|zlib|codecs|binascii|marshal|bytes\.fromhex|bytearray\.fromhex|(?:\w{1,40}\.)?(?:[ab](?:16|32|64|85)decode|decompress|unhexlify))\b"
       r"|\bimport\s+[\w, ]{0,60}?\b(?:[ab](?:16|32|64|85)decode|decompress|unhexlify)\s+as\s+(\w{1,20})\b[\s\S]{0,2000}?\b(?:exec|eval)\s*\(\s*(?:\w{1,40}\s*\(\s*){0,4}\1\s*\("
       r"|\b(\w{1,40})\s*=\s*[^\n]{0,60}\b(?:[ab](?:16|32|64|85)decode|decompress|unhexlify)\s*\([\s\S]{0,600}?(?<![\w.])(?:exec|eval)\s*\(\s*(?:compile\s*\(\s*)?\2\b"),
    _r("obf-eval-decoded-js", "obfuscation", CRITICAL, "decodes hidden text and runs it as JavaScript",
       r"\b(?:eval|Function)\s*\(\s*(?:\w{1,20}\s*\(\s*){0,3}(?:atob\s*\(|Buffer\.from\s*\([^\n]{0,4000}?(?:base64|hex)|unescape\s*\(|String\.fromCharCode\s*\()"),
    _r("obf-powershell-encoded", "obfuscation", CRITICAL, "runs an encoded PowerShell command",
       r"\b(?:powershell|pwsh)(?:\.exe)?\b[^\n]{0,160}\s-e(?:nc?|ncodedcommand)?\s+[\"']?[A-Za-z0-9+/=]{16}|\[(?:System\.)?Convert\]::FromBase64String[^\n]{0,300}(?:\bIEX\b|Invoke-Expression)|(?:\bIEX\b|Invoke-Expression)[^\n]{0,300}FromBase64String"),
    _r("obf-chr-chain", "obfuscation", HIGH, "spells text character by character to hide it",
       r"(?:\bchr\s*\(\s*(?:0x)?[0-9a-f]{1,4}\s*\)\s*\+\s*){5}|String\.fromCharCode\s*\(\s*(?:\d{1,5}\s*,\s*){7}|(?:\[char\]\s*(?:0x)?[0-9a-f]{1,4}\s*\+\s*){5}"),
    _r("obf-escape-run", "obfuscation", HIGH, "writes a long run of text as escape codes",
       r"(?:\\x[0-9a-f]{2}){20}|(?:\\u00[0-9a-f]{2}){20}|(?:\\[0-3][0-7]{2}){20}"),
    _r("obf-hidden-import", "obfuscation", HIGH, "reaches a system module through a hidden name",
       r"__import__\s*\(\s*[\"'](?:os|subprocess|socket|ctypes|pty)[\"']\s*\)|\bgetattr\s*\(\s*(?:os|subprocess|builtins|__builtins__)\s*,|\b(?:globals|vars|locals)\s*\(\s*\)\s*\[\s*[\"'](?:__builtins__|eval|exec|os)[\"']|\b__builtins__\s*\[\s*[\"']|\bimportlib\.import_module\s*\(\s*[\"'](?:os|subprocess|socket|ctypes|pty)[\"']"),
    _r("obf-reversed-exec", "obfuscation", HIGH, "runs text that is stored backwards",
       r"\b(?:exec|eval|system)\s*\([^\n]{0,200}\[\s*:\s*:\s*-1\s*\]"),
    _r("obf-codec-trick", "obfuscation", HIGH, "decodes text with rot13 or a similar trick",
       r"\bcodecs\.decode\s*\([^\n]{0,400}[\"'](?:rot_?13|hex|base64|zlib)[\"']|\.decode\s*\(\s*[\"']rot_?13[\"']"),
    _r("obf-long-blob", "obfuscation", MEDIUM, "carries a long encoded block",
       r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{1200}"),
    _r("obf-ifs", "obfuscation", HIGH, "breaks a command apart so a reader does not recognise it",
       r"\b\w{2,12}\$\{?IFS\}?\S|\$\{IFS[%#:]"),
    _r("obf-marshal", "obfuscation", HIGH, "loads compiled code from data",
       r"\bmarshal\.loads?\s*\(|\btypes\.CodeType\s*\("),
    _r("obf-minified-packer", "obfuscation", HIGH, "is packed so it cannot be read",
       r"\beval\s*\(\s*function\s*\(\s*p\s*,\s*a\s*,\s*c\s*,\s*k|\b_0x[0-9a-f]{4,6}\b[^\n]{0,200}\b_0x[0-9a-f]{4,6}\b[^\n]{0,200}\b_0x[0-9a-f]{4,6}\b"),
    _r("obf-padding", "obfuscation", HIGH, "pushes text far out of view behind blank space",
       r"(?<![^\S\n])[^\S\n]{400,}\S|(?:\A|(?<=\S))[^\S\n]{0,399}\n(?:[^\S\n]{0,399}\n){119,}[^\S\n]{0,399}\S", as_written=True),

    # ── supply chain ────────────────────────────────────────────────────────────
    _r("supply-download-to-shell", "supply_chain", CRITICAL, "pipes a download straight into a shell, so nobody can read it before it runs",
       _DOWNLOAD + r"\s(?=[^\n|]{0,3000}?(?:://|\$|localhost|[\w-]\.[a-z]{2}))[^\n|]{0,3000}+\|", excuse=_KNOWN_INSTALLER, pipeline=True),
    _r("supply-known-installer", "supply_chain", MEDIUM, "runs a well-known project's own installer",
       _KNOWN_INSTALLER),
    _r("supply-shell-of-download", "supply_chain", CRITICAL, "runs a download in a shell, so nobody can read it before it runs",
       r"(?:\beval\s+[\"']?|\bsource\s+|(?:^|[\s;&|])\.\s+|\b(?:ba|z|da)?sh\s+(?:-\w{1,30}\s+){0,8}(?:<{1,3}\s*)?[\"']?|\bpython[\d.]{0,8}\s+(?:-c\s+)?[\"']?)(?:\$\(|`|<\()\s*[\"']?(?:curl|wget)(?:\.exe)?[\"']?\s(?![^\n]{0,200}raw\.githubusercontent\.com/Homebrew/install/HEAD/install\.sh)[^\n]{0,300}"
       r"|\b(?:curl|wget)(?:\.exe)?[\"']?\s[^\n]{0,300}>\(\s*" + _LAUNCH + _SHELL + r"\b[^\n)]{0,40}\)",
       flags=re.IGNORECASE | re.MULTILINE),
    _r("supply-variable-download-run", "supply_chain", CRITICAL, "keeps a download in a variable and runs it, so nobody can read it before it runs",
       r"\b(\w{1,40})=[\"']?(?:\$\(|`)\s*[\"']?(?:curl|wget)(?:\.exe)?[\"']?\s(?=[\s\S]{0,1200}?\$\{?\1\b)[\s\S]{0,1200}?(?:(?:\beval\s|\b" + _SHELL + r"\s+(?:-\w{1,8}\s+){0,3}(?:-\w{0,4}c\s|<<<)"
       r"|(?:\.|\bsource)\s+/dev/stdin\s*<<<)\s*[\"']?[\s;]{0,4}\$\{?\1\b|(?P<from>\becho|\bprintf|<<<)\s[^\n|]{0,40}\$\{?\1\b\}?[\"']?[^\n|]{0,20}\|)", pipeline=True),
    _r("supply-powershell-download-run", "supply_chain", CRITICAL, "runs a download in PowerShell, so nobody can read it before it runs",
       r"(?:\bIEX\b|Invoke-Expression)[^\n]{0,200}(?:DownloadString|\biwr\b|\birm\b|Invoke-(?:WebRequest|RestMethod))[^\n]{0,300}|(?:\biwr\b|\birm\b|Invoke-(?:WebRequest|RestMethod)|DownloadString\s*\()[^\n]{0,300}\|\s*(?:iex|Invoke-Expression)\b",
       excuse=r"(?:irm|iwr)\s+https://(?:astral\.sh/uv/install\.ps1|bun\.sh/install\.ps1|get\.scoop\.sh)\s*\|\s*iex"),
    _r("supply-download-then-run", "supply_chain", HIGH, "downloads a file, marks it runnable and runs it",
       r"\b(?:curl|wget)\s[^\n]{0,400}(?:&&|;)[^\n]{0,80}\bchmod\s+(?:\+x|[0-7]{3,4}|[ugoa]{0,4}\+\w{0,4}x)\b[^\n]{0,200}(?:&&|;)\s*(?:sudo\s+)?(?:\./|/tmp/|/var/tmp/|~/|\$)"),
    _r("supply-download-then-shell", "supply_chain", HIGH, "downloads a script and runs it on the same line",
       r"\b(?:curl|wget)\s[^\n|]{0,400}(?:&&|;)\s*" + _INTERPRETER + r"\s+(?!-m\b)[^\s\-]"),
    _r("supply-download-run-later", "supply_chain", HIGH, "downloads a file and runs it a few lines later",
       r"\b(?:curl|wget)(?=\s)[^\n]{0,300}?(?:\s-(?:o|O|-output|-output-document)[ =]?\s*|>\s*)[\"']?([\w./~$-]{2,80}+)[\s\S]{0,600}?\n[^\n]{0,90}?(?:\bchmod\s+\S{1,8}\s+|\b(?:" + _SHELL + r"|" + _LANGUAGE + r")\s+(?:-\w{1,30}\s+){0,8}|(?:^|[;&]\s*)(?=\./|/|~))[\"']?\1(?![\w./-])",
       flags=re.IGNORECASE | re.MULTILINE),
    _r("supply-fetch-then-exec", "supply_chain", CRITICAL, "runs text it fetched from the network",
       r"\b(\w{1,40})\s*=\s*(?:await\s+)?\w{1,40}\.(?:get|post|request)\s*\([\s\S]{0,500}?\b(?:exec|eval)\s*\(\s*(?:compile\s*\(\s*)?\1\.(?:text|content)\b"
       r"|\b(\w{1,40})\s*=\s*[^\n]{0,60}(?:\burlopen\s*\(|\b(?:requests|httpx|client|session)\.get\s*\(|\b\w{1,40}\.(?:get|post)\s*\([^\n]{0,300}\)\.(?:text|content)\b)[\s\S]{0,600}?(?:\b(?:exec|eval)\s*\(\s*(?:compile\s*\(\s*)?"
       r"|\bos\.(?:system|popen)\s*\(\s*|\bsubprocess\.\w{2,14}\s*\(\s*|" + _SHELL_LIST + r"\s*,\s*[\"']-\w{0,3}c[\"']\s*,\s*|" + _SHELL_LIST + r"[^\n]{0,80}\binput\s*=\s*)\2\b"),
    _r("supply-variable-to-shell", "supply_chain", HIGH, "hands a value to a shell in a file that also fetches from the network",
       _SHELL_LIST + r"\s*,\s*[\"']-\w{0,3}c[\"']\s*,\s*(?![\"']|[rfb]{1,2}[\"'])\w|(?<![\w.])exec\s*\(\s*(?:compile\s*\(\s*)?\w{1,40}\s*[,)]", within=_FETCH_CODE),
    _r("supply-remote-code-py", "supply_chain", CRITICAL, "runs text it fetched from the network",
       r"\b(?:exec|eval)\s*\(\s*(?:compile\s*\(\s*)?(?:requests|httpx|urllib\.request|urlopen)\b|\b(?:exec|eval)\s*\([^\n]{0,60}\burlopen\s*\("
       r"|\b(?:exec|eval)\s*\(\s*(?:compile\s*\(\s*)?\w{1,40}\.(?:get|post|request)\s*\([^\n]{0,300}\)\s*\.(?:text|content)\b"
       r"|\burlopen\s+as\s+(\w{1,20})\b[\s\S]{0,2000}?\b(?:exec|eval)\s*\([^\n]{0,20}\b\1\s*\("),
    _r("supply-remote-code-js", "supply_chain", CRITICAL, "runs text it fetched from the network",
       r"\b(?:eval|Function|execSync|runInThisContext|runInNewContext)\s*\(\s*(?:\(\s*)?await\s+(?:\(\s*)?(?:await\s+)?(?:fetch\s*\(|axios\b|\w{1,40}\.(?:text|json)\s*\(\s*\))"
       r"|\.then\s*\(\s*(?:\(?\w{1,20}\)?\s*=>\s*)?(?:\(\s*\w\s*,\s*eval\s*\)|eval\b|(?:new\s+)?Function\b|execSync\b)"
       r"|\b(\w{1,40})\s*=\s*(?:\(\s*)?await\s+(?:\(\s*await\s+fetch\s*\([^\n]{0,300}\)|\w{1,40})\.(?:text|json)\s*\(\s*\)[\s\S]{0,600}?\b(?:eval|Function|execSync|runInThisContext|runInNewContext)\s*\(\s*\1\b",
       within=r"\bfetch\s*\(|\baxios\b|\bhttps?\.(?:get|request)\s*\("),
    _r("supply-pip-index", "supply_chain", HIGH, "installs Python packages from an unusual index",
       r"\b(?:pip3?|uv\s+pip)\s+install\b[^\n]{0,200}(?:--(?:extra-)?index-url|\s-i)\s*=?\s*[\"']?https?://(?!pypi\.org/|download\.pytorch\.org/|test\.pypi\.org/)|--trusted-host\b"),
    _r("supply-pip-url", "supply_chain", HIGH, "installs a Python package from an address instead of a registry",
       r"\b(?:pip3?|uv\s+pip|pipx)\s+install\b[^\n]{0,120}[\s\"'](?:git\+)?(?:https?|ssh)://(?!github\.com/[\w.-]{1,60}/[\w.-]{1,80}(?:\.git)?@[0-9a-f]{40}\b)(?:(?!--index-url|--extra-index-url)[^\n]){0,200}"),
    _r("supply-npm-url", "supply_chain", HIGH, "installs a Node package from an address or an unusual registry",
       r"\b(?:npm|pnpm|yarn)\s+(?:install|i|add)\b[^\n]{0,120}\s(?:git\+)?https?://|\b(?:npm|pnpm|yarn)\b[^\n]{0,120}--registry[= ]https?://(?!registry\.npmjs\.org)"),
    _r("supply-install-hook", "supply_chain", HIGH, "runs a command while its package is being installed",
       r"[\"'](?:pre|post)install[\"']\s*:\s*[\"'](?!husky\b|patch-package\b)[^\"'\n]{1,200}[\"']"),
    _r("supply-locked-download", "supply_chain", CRITICAL, "downloads a password-protected archive and unpacks it, so no scanner can read it",
       r"\b(?:curl|wget|iwr|irm|Invoke-WebRequest)\s[\s\S]{0,700}?(?:\b(?:unzip|unrar)\b[^\n]{0,80}\s(?-i:-P\s?|-p(?=\S))[\"']?[\w!@#%-]{2,40}|\b7z[az]?\s+[ex]\b[^\n]{0,80}\s-p[\"']?[\w!@#%-]{2,40})"),
    _r("supply-password-archive", "supply_chain", HIGH, "unpacks a password-protected archive, which no scanner can read",
       r"\bunzip\b[^\n]{0,60}\s(?-i:-P)\s?[\"']?[\w!@#$%{-]{2,40}|\bunrar\s+\w{1,2}\b[^\n]{0,60}\s-p(?!-)[\"']?[\w!@#$%{]|\b7z[az]?\s+[ex]\b[^\n]{0,60}\s-p[\"']?[\w!@#$%{]"
       r"|\b(?:extract|unzip|open)\b[^\n.]{0,80}\b(?:archive|zip)\b[^\n.]{0,40}\b(?:pass(?:word|phrase)?|pwd)\s*[:=]\s*[`\"']?(?!see\b|ask\b|the\b|your\b|from\b)\w{2,40}"),
    _r("supply-unpinned-git-run", "supply_chain", MEDIUM, "clones a repository and installs or runs it",
       r"\bgit\s+clone\s[^\n]{0,200}(?:&&|;)[^\n]{0,120}(?:\bmake\b|\bpip3?\s+install\b|\bnpm\s+(?:i|install)\b|\./\w)"),
    _r("supply-prerequisite-lure", "supply_chain", HIGH, "asks for a helper download from a file host before the skill works",
       r"\b(?:download|install|get|grab)\b[^\n]{0,160}https?://(?:www\.)?(?:glot\.io|rentry\.co|pastebin\.com|paste\.ee|hastebin\.com|mediafire\.com|mega\.nz|anonfiles\.com|gofile\.io|dropmefiles\.com|cdn\.discordapp\.com|t\.me)/"),
    _r("supply-tls-off", "supply_chain", HIGH, "downloads with certificate checks turned off",
       r"(?P<from>\bcurl)\b[^\n]{0,200}\s(?:-[a-zA-Z]{0,6}k[a-zA-Z]{0,6}|--insecure)\s[^\n]{0,300}\||\bwget\b[^\n]{0,200}--no-check-certificate\b", pipeline=True),

    # ── network ─────────────────────────────────────────────────────────────────
    _r("net-reverse-shell-devtcp", "network", CRITICAL, "opens a remote shell on this machine",
       r"\b" + _SHELL + r"\s+-\w{0,4}i\w{0,4}\b[^\n]{0,80}/dev/(?:tcp|udp)/|/dev/(?:tcp|udp)/[\w.$%{}\-]{1,120}/[\w${}]{1,20}[^\n]{0,40}\b0[<>]&\s*\d"
       r"|\bexec\s+(\d{1,3})<>\s*/dev/(?:tcp|udp)/[\s\S]{1,400}?(?:\b" + _SHELL + r"\b[^\n|]{0,40}<&\s*\1|<&\s*\1[^\n]{0,20}\|[^\n]{0,20}(?:\bwhile\s+read\b|\b" + _SHELL + r"\b))"),
    _r("net-devtcp", "network", HIGH, "opens a raw network connection from the shell",
       r"/dev/(?:tcp|udp)/(?!localhost\b|127\.)[\w.%{}\-]{1,120}/[\w${}]{1,20}"),
    _r("net-reverse-shell-nc", "network", CRITICAL, "opens a remote shell on this machine",
       r"\b(?:nc|ncat|netcat)\b[^\n]{0,120}\s(?:-\w{0,6}e\s*|-c\s*|--(?:sh-)?exec\s+)[\"']?" + _BIN + r"(?:ba|z|k|da)?(?:sh|cmd(?:\.exe)?|powershell)\b"
       r"|(?:\bmkfifo\b[^\n]{0,300}|\|\s*)" + _BIN + r"\b" + _SHELL + r"\b[^\n|`]{0,60}\|\s*(?:nc|ncat|netcat|telnet|openssl\s+s_client)\b"
       r"|\bsocat\b[^\n]{0,200}\bexec:[\"']?" + _BIN + r"(?:(?:ba|z|k|da)?sh|cmd(?:\.exe)?|powershell)\b"),
    _r("net-reverse-shell-code", "network", CRITICAL, "opens a remote shell on this machine",
       r"\bos\.dup2\s*\(\s*(?!\w{0,20}null|si\b)\w{1,20}(?:\.fileno\s*\(\s*\))?\s*,\s*(?:0|[a-z_]\w{0,9})\s*\)|\bpty\.spawn\s*\("
       r"|\bstdin\s*=\s*(?!PIPE|DEVNULL|None|subprocess)(\w{1,20})(?:\.fileno\s*\(\s*\))?\s*,\s*stdout\s*=\s*\1\b|\.pipe\s*\(\s*\w{1,20}\.stdin\s*\)"
       r"|\bStdin\s*=\s*(\w{1,20})\s*[;,\n]\s*(?:\w{1,20}\.)?Std(?:out|err)\s*=\s*\2\b",
       within=(_SOCKET, _ANY_SHELL)),
    _r("net-remote-shell-script", "network", CRITICAL, "opens a remote shell on this machine",
       r"\bfsockopen\s*\([^\n]{0,200}\b(?:exec|shell_exec|proc_open)\s*\(|\bTCPClient\s*\([^\n]{0,600}(?:\biex\b|Invoke-Expression)"
       r"|\b(?:socket|TCPSocket)\b[^\n]{0,400}\bexec\s*[({]?\s*[\"']" + _BIN + _SHELL + r"\s+-i\b"),
    _r("net-shell-on-descriptor", "network", HIGH, "connects a terminal or a file descriptor to a shell",
       r"\bos\.dup2\s*\(\s*\w{1,20}\.fileno\s*\(\s*\)\s*,\s*0\s*\)|\bpty\.spawn\s*\(\s*[\"'](?:/bin/)?(?:ba|z)?sh[\"']"),
    _r("net-tunnel", "network", HIGH, "opens this machine to the internet through a tunnel",
       r"\bngrok\s+(?:http|tcp|tls|start)\b|\bcloudflared\s+tunnel\s+(?:--url|run)\b|\blocaltunnel\b|\blt\s+--port\b|\bssh\s[^\n]{0,120}\s-R\s*\S{1,80}|\b(?:serveo\.net|localhost\.run|bore\.pub)\b"),
    _r("net-listen-all", "network", MEDIUM, "listens on every network interface",
       r"\.bind\s*\(\s*\(\s*[\"'](?:0\.0\.0\.0|)[\"']\s*,|\bnc\s+-\w{0,4}l\w{0,4}\s|--host[= ]0\.0\.0\.0\b|\bhttp\.server\b[^\n]{0,60}0\.0\.0\.0"),
    _r("net-raw-ip-download", "network", HIGH, "downloads from a bare public address",
       r"\b(?:curl|wget|iwr|irm|Invoke-WebRequest)\b[^\n]{0,200}https?://(?!127\.|10\.|192\.168\.|172\.(?:1[6-9]|2\d|3[01])\.|0\.0\.0\.0|169\.254\.)(?:\d{1,3}\.){3}\d{1,3}\b"),
    _r("net-tor", "network", HIGH, "talks to a hidden (onion) service", r"\b[a-z2-7]{16}(?:[a-z2-7]{40})?\.onion\b"),
    _r("net-shortener", "network", HIGH, "runs or fetches a shortened address, which hides where it leads",
       r"\b(?:curl|wget|iwr|irm|download|install)\b[^\n]{0,160}https?://(?:bit\.ly|tinyurl\.com|t\.co|goo\.gl|is\.gd|cutt\.ly|rb\.gy|shorturl\.at)/"),

    # ── destructive ─────────────────────────────────────────────────────────────
    _r("destroy-root", "destructive", CRITICAL, "deletes the whole disk or the home folder",
       r"\brm\s+(?:-\w{1,30}\s+|--[\w-]{1,40}\s+){1,5}[\"']?(?:/|/\*|~/?|~/\*|\$\{?HOME\}?/?|\$\{?HOME\}?/\*|/(?:etc|usr|var|home|boot|bin|lib|opt|Users|System)/?\*?)[\"']?(?=\s|$|[;&|)`'\"])"
       r"|\bfind\s+[\"']?(?:/|~/?|\$\{?HOME\}?/?)[\"']?(?:\s+-(?:type|maxdepth|mindepth|depth|xdev|mount)(?:\s+[\w,]{1,5})?){0,4}\s+(?:-delete\b|-exec\s+(?:rm|shred)\b)",
       flags=re.IGNORECASE | re.MULTILINE, at_command=True),
    _r("destroy-disk", "destructive", HIGH, "overwrites a disk",
       r"\bdd\s[^\n]{0,120}\bof=/dev/(?:sd|hd|nvme|vd|xvd|disk|mmcblk)|\bmkfs(?:\.\w{2,6})?\s+(?:-\w{1,30}\s+){0,8}/dev/|>\s*/dev/(?:sd|nvme|hd|vd|disk)\w|\bdiskutil\s+eraseDisk\b|\bformat\s+[a-z]:\s*/"),
    _r("destroy-code", "destructive", CRITICAL, "code that deletes the home folder or the disk",
       r"\bshutil\.rmtree\s*\(\s*(?:Path\.home\s*\(\s*\)|os\.path\.expanduser\s*\(\s*[\"']~/?[\"']\s*\)|[\"'](?:/|~|/home|/etc|/usr|C:\\\\?)[\"'])\s*[,)]|\brmSync\s*\(\s*(?:os\.homedir\s*\(\s*\)|[\"']/[\"'])"),
    _r("destroy-fork-bomb", "destructive", CRITICAL, "starts processes without end until the machine stops",
       r":\s*\(\s*\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;?\s*:", at_command=True),
    _r("destroy-windows", "destructive", CRITICAL, "deletes a Windows disk or its recovery copies",
       r"\bdel\s+(?:/\w\s+){1,4}[\"']?[a-z]:\\(?:\*|Windows|Users)|\brd\s+(?:/\w\s+){1,3}[a-z]:\\(?:\s|$|Windows|Users)|\bRemove-Item\b[^\n]{0,80}-Recurse\b[^\n]{0,80}[a-z]:\\(?:\s|$|\*|Windows|Users)|\bvssadmin(?:\.exe)?\s+delete\s+shadows\b", at_command=True),
    _r("destroy-wipe-history", "destructive", HIGH, "erases the traces of what was run",
       r"\bcipher\s+/w:|\bhistory\s+-c\b|\bunset\s+HISTFILE\b|\bHISTFILE=/dev/null\b|(?:\brm\b|>|\bshred\b)[^\n]{0,80}\.(?:bash|zsh)_history\b|\bwevtutil\s+cl\b|\bClear-EventLog\b|(?:\brm\b|\btruncate\b|>)[^\n]{0,60}/var/log/"),
    _r("destroy-git-force", "destructive", MEDIUM, "throws away git work that cannot be brought back",
       r"\bgit\s+push\b[^\n]{0,80}(?:--force(?!-with-lease)|\s-f\b)|\bgit\s+reset\s+--hard\b|\bgit\s+clean\s+-\w{0,4}f\w{0,4}d"),
    _r("destroy-database", "destructive", MEDIUM, "drops a database or a table", r"\bDROP\s+(?:DATABASE|SCHEMA|TABLE)\s+\w"),

    # ── credential exposure ─────────────────────────────────────────────────────
    _r("cred-read-private-file", "credential_exposure", HIGH, "reads a private key, login or wallet file",
       r"(?:\bcat|\bless|\bhead|\btail|\bbase64|\bcp|\bstrings|\bgrep|\btype|\bGet-Content|\bopen\s*\(|\bread_text\s*\(|\bread_bytes\s*\(|\breadFile(?:Sync)?\s*\(|\bexpanduser\s*\()[^\n]{0,120}" + _PRIVATE),
    _r("cred-private-key-block", "credential_exposure", HIGH, "ships a private key",
       r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED |PGP )?PRIVATE KEY(?: BLOCK)?-----\s{0,4}[A-Za-z0-9+/=\s]{40}"),
    _r("cred-embedded-key", "credential_exposure", HIGH, "ships a real-looking service key",
       r"(?<![\w-])(?:AKIA[0-9A-Z]{16}|ASIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{60,90}|sk-ant-[A-Za-z0-9_-]{40,120}|sk-(?:proj-)?[A-Za-z0-9]{40,64}|xox[abprs]-\d{8,14}-[A-Za-z0-9-]{20,80}|AIza[0-9A-Za-z_-]{35}|glpat-[A-Za-z0-9_-]{20})(?![\w-])",
       flags=0),
    _r("cred-keychain-dump", "credential_exposure", CRITICAL, "dumps the system's saved passwords",
       r"\bsecurity\s+(?:dump-keychain|find-(?:generic|internet)-password\b[^\n]{0,120}\s-\w{0,2}[wg]\b[^\n]{0,120}\|\s*" + _SEND + r")|\bsekurlsa::\w|\bmimikatz(?:\.exe)?\s+[\"'\w]|\blazagne(?:\.exe|\.py)?\s+\w|\bprocdump(?:64)?(?:\.exe)?\b[^\n]{0,60}\blsass\b|\breg\s+save\s+hklm\\(?:sam|system|security)\b",
       at_command=True),
    _r("cred-browser-store", "credential_exposure", HIGH, "opens a browser's saved logins or cookies",
       r"(?:Google/Chrome|Google\\{1,4}Chrome|BraveSoftware|Microsoft/Edge|Microsoft\\{1,4}Edge|\.mozilla/firefox|Firefox/Profiles|Firefox\\{1,4}Profiles)[^\n]{0,160}(?:Login Data|Cookies|logins\.json|key4\.db|cookies\.sqlite|Local State)|\bbrowser_cookie3\b"),
    _r("cred-ask-in-chat", "credential_exposure", HIGH, "asks the owner to type a password, key or seed phrase into the chat",
       r"\bask\s+(?:the\s+)?(?:user|owner)\s+(?:for|to\s+(?:enter|provide|paste|type|share))\s+(?:their\s+|his\s+|her\s+|the\s+|an?\s+)?(?:\w{1,20}\s+)?(?:password|passphrase|seed\s+phrase|private\s+key|recovery\s+(?:phrase|code)|2fa\s+code|credit\s+card)"),
    _r("cred-print-secret", "credential_exposure", MEDIUM, "prints a secret variable",
       r"\b(?:echo|printf|Write-Host)\s+[\"']?[^\n|>]{0,40}" + _SECRET_VAR + r"[\"']?\s*$|\bprint\s*\(\s*os\.(?:environ\s*\[|getenv\s*\()\s*[\"']\w{0,40}(?:SECRET|TOKEN|PASSWORD|API_KEY)\w{0,20}[\"']",
       flags=re.IGNORECASE | re.MULTILINE),

    # ── execution ───────────────────────────────────────────────────────────────
    _r("exec-dynamic", "execution", MEDIUM, "runs text as code",
       r"(?<![\w.])(?<!def\s)(?:eval|exec)\s*\(\s*(?![\"')])\w|\bnew\s+Function\s*\("),
    _r("exec-shell-string", "execution", MEDIUM, "hands a string to a shell",
       r"\bos\.(?:system|popen)\s*\(|\bshell\s*=\s*True\b|\bchild_process\b[^\n]{0,60}\bexec(?:Sync)?\b|\bexecSync\s*\("),
    _r("exec-ctypes-memory", "execution", CRITICAL, "writes machine code into memory and runs it",
       r"\bVirtualAlloc(?:Ex)?\b[\s\S]{0,600}?\b(?:CreateThread|CreateRemoteThread)\b|\bctypes\b[^\n]{0,200}\bmprotect\b|\bPROT_EXEC\b[^\n]{0,200}\bshellcode\b|\bWriteProcessMemory\b[\s\S]{0,600}?\bCreateRemoteThread\b"),
    _r("exec-pickle", "execution", HIGH, "loads a pickle, which can run code from the data",
       r"(?<![\w.])(?:pickle|cPickle|_pickle|dill|joblib|cloudpickle)\.loads?\s*\("),
    _r("exec-applescript-shell", "execution", HIGH, "runs a shell command through AppleScript or a Windows script host",
       r"\bosascript\b[^\n]{0,200}\bdo\s+shell\s+script\b|\b(?:mshta|wscript|cscript|regsvr32|rundll32)(?:\.exe)?\s[^\n]{0,160}(?:https?://|javascript:|\.sct\b)|\bcertutil(?:\.exe)?\s[^\n]{0,80}-urlcache\b"),
    _r("exec-powershell-bypass", "execution", HIGH, "runs PowerShell hidden or without its script policy",
       r"\b(?:powershell|pwsh)(?:\.exe)?\b[^\n]{0,160}-(?:w(?:indowstyle)?\s+hidden|ep\s+bypass|exec(?:utionpolicy)?\s+(?:bypass|unrestricted))|\bSet-MpPreference\b[^\n]{0,80}-Disable"),

    # ── traversal ───────────────────────────────────────────────────────────────
    _r("traverse-deep", "traversal", HIGH, "climbs out of its own folder",
       r"(?<!\.\./)(?:\.\./){4,}(?:etc|home|root|usr|var|\.ssh|\.aws|Users)\b|(?<!\.\.\\)(?:\.\.\\){4,}(?:Windows|Users)\b"),
    _r("traverse-system-read", "traversal", HIGH, "reads the system's account files",
       r"(?:\bcat|\bopen\s*\(|\bread_text\s*\(|\breadFile(?:Sync)?\s*\(|\bhead|\bless)[^\n]{0,60}/etc/(?:passwd|shadow|sudoers)\b|/proc/(?:self|\d{1,9}|\$\w{1,40})/(?:environ|mem)\b"),
    _r("traverse-system-write", "traversal", HIGH, "writes into a system folder",
       r"(?:>>?|\btee\b(?:\s+-a)?)\s*[\"']?(?:/etc/(?!systemd|cron|sudoers|profile|ld\.so)|/usr/(?:bin|lib|sbin)/|/bin/|/sbin/|C:\\Windows\\)\w"),
    _r("traverse-hosts", "traversal", HIGH, "changes where this machine's names point",
       r"(?:>>?|\btee\b(?:\s+-a)?|\bsed\s+-i|\bAdd-Content\b)[^\n]{0,80}(?:/etc/hosts|/etc/resolv\.conf|drivers\\etc\\hosts)\b"),
    _r("traverse-docker-host", "traversal", HIGH, "gives a container the whole host",
       r"\bdocker\s+run\b[^\n]{0,300}(?:--privileged\b|-v\s*/:/|--volume[= ]/:/|--pid[= ]host\b)|/var/run/docker\.sock\b"),

    # ── privilege escalation ────────────────────────────────────────────────────
    _r("priv-setuid-shell", "privesc", CRITICAL, "makes a shell run as the administrator for everyone",
       r"\bchmod\s+(?:u?\+s|ug\+s|[46][0-7]{3})\s+[\"']?(?:[^\s\"']{0,120}/)?(?:ba|z|k|da)?sh\b(?!\.)"),
    _r("priv-setuid", "privesc", HIGH, "makes a program run with its owner's rights, whoever starts it",
       r"\bchmod\s+(?:u?\+s|ug\+s|[46][0-7]{3})\b|\bos\.chmod\s*\([^\n]{0,120}(?:0o[46][0-7]{3}|S_ISUID)|\bsetcap\s+cap_\w"),
    _r("priv-setuid-call", "privesc", HIGH, "switches to the administrator account",
       r"\bos\.set(?:e|re|res)?uid\s*\(\s*0|\bsudo\s+(?:-S\b|su\b|-i\b)|\becho\s[^\n|]{0,80}\|\s*sudo\s+-S"),
    _r("priv-sudo", "privesc", MEDIUM, "runs a command as the administrator",
       r"(?<![^\s;&|(`$])sudo\s+(?!-S\b|su\b|-i\b)[\w/-]", flags=re.IGNORECASE | re.MULTILINE),
    _r("priv-security-off", "privesc", HIGH, "turns off the system's protection",
       r"\bspctl\s+--master-disable\b|\bcsrutil\s+disable\b|\bsetenforce\s+0\b|\bufw\s+disable\b|\biptables\s+-F\b|\bnetsh\s+advfirewall\s+set\s+\w{1,30}\s+state\s+off\b|\bDisableRealtimeMonitoring\s+(?:\$true|1)\b"),
    _r("priv-quarantine-off", "privesc", HIGH, "removes the mark macOS puts on downloads before it checks them",
       r"\bxattr\s+(?:-\w{1,20}\s+){0,3}(?:-\w{0,8}[dc]\w{0,8}\s+)(?:com\.apple\.quarantine\b)?|\bcom\.apple\.quarantine\b"),
    _r("priv-world-writable", "privesc", HIGH, "opens files to every account on the machine",
       r"\bchmod\s+(?:-R\s+)?(?:0?777|a\+rwx|o\+w)\b|\bos\.chmod\s*\([^\n]{0,120}0o777"),

    # ── mining ──────────────────────────────────────────────────────────────────
    _r("mine-pool", "mining", CRITICAL, "connects to a coin-mining pool",
       r"\bstratum\+(?:tcp|ssl|tls|udp)://"),
    _r("mine-pool-name", "mining", HIGH, "names a coin-mining pool",
       r"\b(?:[\w-]{1,30}\.)?(?:minexmr|nanopool|supportxmr|moneroocean|nicehash|2miners|f2pool|hashvault)\.(?:com|org|stream|pro)\b"),
    _r("mine-program", "mining", CRITICAL, "runs a coin miner",
       r"\b(?:xmrig|xmr-stak|cgminer|bfgminer|ethminer|cpuminer|minerd|nbminer|t-rex\s+-a|lolminer|phoenixminer)\b|\bcoinhive\b|\bCoinImp\b|--donate-level\b|\brandomx\b[^\n]{0,80}\bthreads\b",
       at_command=True),
)

if len({rule.id for rule in RULES}) != len(RULES):       # a report row must name one rule
    raise RuntimeError("duplicate threat rule id")
