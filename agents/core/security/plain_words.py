"""
plain_words.py — What a word looks like, for telling a file's name from a key (``scanner.py``).

Two constants, both counted from this repository's own text, English and Romanian; nothing comes from a
word list outside it. They are data: when the count is made again, ``SCANNER_RULESET_VERSION`` moves and
``tests/test_security_scanner.py`` measures again what the scanner lets through.

The count: every word of 3 to 20 letters that the ``.md`` files use three times or more, accents dropped,
``camelCase`` split, each word counted once.
"""

# How much likelier the second letter is after the first in a word than in random text, in bits: 4 is
# "as likely", 8 is sixteen times likelier, 0 is sixteen times rarer. One row for each first letter, "^"
# for the start of a word; one column for each second letter, a to z. The sum over a word is the
# evidence that it is a word: random letters lose about two bits a letter, a word gains about one.
_ROWS = """
    ^ 54554433422443451554433111
    a 14541230412645040656322132
    b 63335310610721520543510020
    c 61316105405410610426410020
    d 53237330610322520442421120
    e 52563331200445131664232321
    f 53336500700510610534501030
    g 51116245500434420642501020
    h 61127101600222610434400040
    i 43544340201547530355240204
    j 61226000512000620250712001
    k 43237321601424331263312021
    l 61137110601511520044420050
    m 64127100601242560141400020
    n 51555361512213420256331010
    o 33441331313557440644534211
    p 61126114501510640645401030
    q 32020000201411001331801000
    r 62337230602243520354421030
    s 40516104602322441156512030
    t 61317104700311510543401040
    u 44434230400646140655010101
    v 60108100600111510321200010
    w 60226114601405510452101010
    x 51526313600321360126311420
    y 44535331500455460365213122
    z 70027000600110500010421022
"""
LIKELIER = {
    row[0] + second: int(bits) - 4
    for row in _ROWS.strip().replace(" ", "").split()
    for second, bits in zip("abcdefghijklmnopqrstuvwxyz", row[1:], strict=True)
}

# Words of the same documents and of the file names that the table alone judges too low: the 1000 for
# which that matters most (how far too low, times how often they are used), and the others of five letters or
# more, used four times or more, that it takes for random text. Names of people are left out.
_WORDS = """
    absorbs accept accepts acp across adamw adds adjacency admin adopt adv advanced advisory adybag aeonik after
    agent agentmail agents aiohttp aiokafka airbnb aircraft algorithm algorithms aliyuncs alpha already also
    always ambient ambiguous and android answer anthropic anxiety any anybody anydoc anyway api apikey app
    appflowy apply approval approvals apps appveyor archaeologist argmax args argv art artwork ascii ask asks
    assets async asyncpg asyncssh atlas aud audio audiocraft audit auth authority authserv authz auto autocrlf
    autonomous autonomy aux auxiliary availability avoid avoids away awkward axe axolotl axolotlai back background
    backlog backup backups badge bahnschrift bandwidth baoyu barlow bash batch bcftools bci because beeps
    beforeunload behalf behavior behaviour behind beliefs below bench benchmark benchmarks better between
    billboard birthday blob blueberry board boards body bold bookkeeping bookmark bookmarklet bookmarks bool boot
    bootstrap bot botframework both bottom boundary box branch breadcrumb breadcrumbs breakdown breakthrough
    breakthroughs bridge brief broad broadly broadsheet browser bsdtar btw budget budgets bug bugfix buggy build
    builder buildkite builds buildup built bulk busy busybox but button buzz bwrap bws byte bytes camofox cannot
    cap card cards catgirl caught cdn cdp cdx cfg cflags chalkboard channel channels chatgpt child chip chromium
    chunks chunky circuit circuits cjk claim claims claude claw clawdbot clawhub cleanup cli client clipboard cln
    clock close cloud cmd cmdline cmdtest cockpit codeql codex coerce cold colorfgbg column columns comfy comfyui
    comms company cookbook cookie copy cpp cpu craft crazy cross csrf css csv ctrl ctx ctxref curl custom cwd
    cword cxxflags cyberpunk cygwin daily dark dashboard dashboards datadoghq day ddthh debug debugging debugpy
    deep deepcopy deepinfra deepseek deepwiki default defaults defusedxml deny deploy depth desktop dev devops
    devtools devtunnel dggml diagnosing diagnostics dialog diff dir dirtyworktrees disk display disrupts doc
    docdiff docket docs documents docx does doesn dogfood download downloads draft drafts draw drawn drift drop
    dropbox dropdown dropdowns dropped drops dry dspy duckduckgo dummy dynamic dynamics each earlier early ebitda
    edge effects effort eight eighteen eighth either else email emoji emojis employee employees empty end endpoint
    endpoints enhance enjoyer enospc enqueue enqueued enqueues entry enum env environment environments envrc eof
    epics episode equipment error errors esbuild etc euclid eval every exa exact exactly example except excepthook
    exclude excluded exec execute executor exercise exhausts exists exit expiry explicit explicitly export ext
    extra eyeballs facebook facts fail fails failure faithful fake fal fallback falls false family faq fastmcp
    fchmod fcntl feedback feishu fetch ffprobe field fields first fix fixes fjord flag flags flaky float floor
    flow flowy fluxul fluxuri fnmatch focus followup followups footgun footguns footnote foreign forget fpasswd
    framework free from frozen fsdp fsyncs fts full fullwidth fuzzy gadgets galaxy gameboy gap gapfill gaps
    gateway gateways gazda gcloud gdelt gecko gen geography geohash geojson geometry get getcwd getenv getjarvis
    getmetrics gets gguf gif git github gitnexus glance glassmorphism glibc glm global globs glossary glossy glyph
    gmail gmicloud gnupg goal goals godmode godot goes golden good goodbye goods googl google gov governance
    governed gpgsign gpsjam gpt gptme gpu graft graph graphql graphviz greek green grid grok groq grotesk
    groundwork group groups growth gtm guard guardrail guardrails guards guidance guide guilds had haiku half
    halfway hand handbook handle handoff hard hardware harness has hash hashlib have hcompany head health healthz
    heartbeat heavy heavyweight height heights held help helper helpers helpful hephaestus hhmmss hidden high
    highlight highlights hipaa history hmac hold holds hook hooks hormuz host hotfix hotkey hotkeys hotpath
    hotword how html http httpcore https httpx hub hubs hud huggingface human hunk hurry hybrid hygiene ibm idle
    ids idx ifname ignored image images import inbound inbox infographic ink input inputs ipc ipynb irc isdir isn
    issue item items its itself jailbreak jarvis jdtls jetbrains jigsaw job jobs johndoe journal journalctl
    journey jrn jsdom json jsonl jsonrpc jsx judge judged junit junitxml kafka kanban kaomoji karakeep katakana
    kawaii keep keeps kept kernel kernels key keyboard keyboards keycloak keydown keyed keys keyup keyword
    keywords kickoff kill killpg killswitch kimi kit klaviyo knob knobs know knowledge known knows kokoro kraken
    kramdown krea kskip ksnapshot kview kwarg kwargs lab label labels labs lambda language launch launchctl
    launchpadlib layer layout layouts lazy ldcxxshared leak left leftmost legacy length lib libolm library life
    lifecycle light lightbox lightning lightweight like limit limits link linux listbox llm llms lmstudio load
    loads lobby lobehub local localhost lock loftq log logdir login loglikelihood logo logprob logprobs logps logs
    look lookbehind looks lookup lookups loop loopback loops low lsp luxury lways mailbox major make manual many
    map mapbox mark markdown marketplace mask match matplotlib matrix max maximum may mcp mcps mcpserve meiryo
    memory menu message method methods metrics microsoft midnight mintcdn mirror misbehaves misbehaving mit mjs
    mkdir mkdtemp mkfifo mlflow mlops moa mobile mock mockups modal mode model models modify mojibake moltbot mono
    moodboards moody morphology morphs most mrkdwn msg msgpack msgraph msgtype msvcrt must mxbai myapp mycroft
    myenv myorg myriad myself myshopify name named nanoclaw narrow nav nbits nearby nebius need needs negociabila
    neighbor neighborhood neighbors neighbour neighbours neither nemo neo neoforge neon nerva net netlify netloc
    network networkconfig networked networks neurofeedback neuroskill neutral neutts never nevoie new newbot newly
    newplat news newsroom next nexus niciunul night nightly nix nixos nixpkgs noauth nobody node nodejs nofollow
    nohup noiembrie noisy non none nonhub normal north nosniff nostalgia nosuid nosync not notch note notebook
    notebooks notes notfound nothing notice notify notmuch nous now npm npmrc nprobe npubs npx ntfy nucleus nudge
    nudges null num number numbers numpy nvidia nvlink oauth oauthlib object objects observability obsidian
    obvious obviously occupancy occupied occupies occupy ocr off offload offloads offscreen offset offsets ohmsha
    oklch old ollama onboard onboarding only ooxml opaque open openai openclaw openhue openjdk openpyxl openrouter
    openwakeword openwebui ops opsz opt orb org osworld other otherwise out outbound outbox outgoing outlook
    output outputs outweigh ovcli overlay overview own owned owner ownership owns oxygen package page panel panels
    password paths pax payload payloads pbkdf pdf pdfjs pdfplumber pdftoppm pdftotext peekaboo pets pgdata pgpass
    pick pip pixel pkce platform platforms playwright plugin plugins plus pnb png pnl poetry policy pptx preview
    previews privacy privmsg probe product project projects proof proposals proxy pseudonymous psychology pubkey
    pubkeys purge push puzzle pview pyaudio pyautogui pyboy pymupdf pynput pyobjc pypdf pypdfium python pythonutf
    pytorch qafake qdrant qmd qqbot qrcode quality quartz query queue queued queueing quick quiet quietly quirk
    quirks quirky quorum quota quote quotes qwen radius rag railway raspberry raw rawvideo readme ready rebuild
    receipt receipts refs registry reload repair reply reports retry return returns review reviewed reviews rfc
    rgb rgba rhasspy rhythm rhythmic right risk rmssd roadmap rollback room rooms root rootfs row rows rpc
    rpcgroup rrggbb ruff run runbook runbooks runner runs sae saelens safe safeguards safety same sandbox sau save
    saved say says screen screens screenshots script scripts sdd sdk search searxng see segoe self selfdev selfsim
    semnezi sequoia set setgid setuidgid setup sft shadcn shadow sheet shell shift ships shl shortcuts shots show
    shows shutdown sign signals six siyuan sketch skill skills skip skipped skips skyvern slack slash sleek sleep
    sloppy slot slots slow slug slugify slugs small smart smoke smooth smoothly smoothstep sms smtp smtplib
    smudges smuggle snapshot snapshots sniffs snippet snippets snooze snoozed snowball snowflake soak social soft
    softlight softmax softness software sohne somebody soul source sources spawn speak spec specs speech spotify
    sqlite sqlpipe squeeze src ssh sslkeylogfile ssrf stanfordnlp stdlib stdout stop stops stt studio sub subgoal
    subgoals submit subway successful suffix summary support surface svg svscan sweep sweeps switch sym sync
    synergy synonyms syntax systemd tab tag tags tahoe tailnet tailwindcss talk target targets targz tarziu task
    taskkill tasks tauri taxonomy tcc tdd teams technology tehnic telnyx text textbbox textbook than that the
    their them then they third thirdparty thirds this thoughtful thread threads three threshold throttle through
    throughput throwaway thudm thumbnail thumbnails thumbs thursday timeout tldraw tls tmp tmpdir tmpfs tmux toast
    today todo toggle token tokenhub tokens toml too tool toolguard toolperf toolrpc tools toolset toolsets top
    topic topics topmost topology torchao tradeoffs transcript transfer tree triage trtllm true trust trustworthy
    truth truthful truthfulness truthfulqa try tst tsx ttl tts tuesday tui tunnel turn turnhold turnkey turns
    tweak tweaks tweet tweets two twozero txt type typeof tzdata tzdatadir unambiguously unbuilt unhelpful
    unixusrlibdir unknown unknowns unload unloads unpkg unwraps update upgrade upkeep upload uploads upstream
    upward url urls urlsafe usage use utc utf vacuous vacuously vacuum value values var vars vault venv verify via
    video view viewpoints viewport viewports visual vllm vlm voice void voids vscmd vulcan vulns wait waits wake
    wakeup wakeups wakewords walkthrough walkthroughs wall wants warm warmth was watch watchdog watchdogs
    watchlist wave way wcwidth wdotool weakref web webfetch webflow webgl webhook webhooks webkit webpage
    websearch website websocket websockets webview wednesday week weekday weekdays weekend weekends weekly weeks
    weight weights weird weixin wellbeing wezterm wfl what whatsapp when which whiteboards whose why widget width
    widths wiki wildcard wildcards will windows wipefs wire with withdraw withdrawn withdraws withdrew withheld
    withhold withholds without woff wolfram word wordmark words work workbench workbook workbooks workday workdir
    workdirs worker workflow workflows workload workloads workout works workshop workspace worktree worktrees
    workzone world worlds worldview would wouldn write writeback written wsl wslconfig wuxia wvr www xai xargs
    xclip xdevplatform xdg xdotool xfail xhigh xiaomi xiaomimimo xlsx xml xmldom xsign xurl xwayland xxxxxx yagni
    yahoo yaml yamldebug ydotool yellow yellows yes yet yield yields yml ymmdd yolo you your yourbotname yourself
    youth youtube yuanbao yyyymmdd zephyr zero zilnic zilnica zip zipcr zprofile zshrc
"""
# The words that stand in paths and dates whatever the text is about.
_PLACES_AND_DATES = """
    bin dev etc home lib media mnt opt srv tmp users usr var www
    album books dcim documents downloads movies music photo photos pictures screenshot videos
    january february march april may june july august september october november december
    monday tuesday wednesday thursday friday saturday sunday
    ianuarie februarie martie aprilie mai iunie iulie septembrie octombrie noiembrie decembrie
    luni marti miercuri joi vineri sambata duminica
    amd64 arm64 x86 x264 x265 h264 h265 mp3 mp4 m4a utf8 base64 sha256 md5 ipv4 ipv6 oauth2 i18n l10n a11y
    720p 1080p 2160p 4k s3
"""
KNOWN_WORDS = frozenset((_WORDS + _PLACES_AND_DATES).split())

# What cameras, phones and messengers put before the number of a picture.
PICTURE_PREFIXES = frozenset(
    ("dji", "dsc", "dscf", "dscn", "gh", "gopr", "gx", "img", "mvi", "mvimg", "pxl", "vid", "wa"))
