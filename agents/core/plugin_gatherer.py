"""plugin_gatherer.py — live-plugin data gathering extracted from the Orchestrator (CLN-2).

Owns the keyword-triggered fan-out to the real-time plugins (weather, news,
calendar, gmail, websearch), the small location heuristic,
the prompt block formatter, and the two routing helpers it depends on. Every
function takes the orchestrator as an explicit collaborator and reads its live state
(``plugins``, ``permission_gate``) at call time — the same delegation pattern as
SchedulerService / ChannelManager.

``gather_plugin_data`` stays reachable as a bound entrypoint on the orchestrator
(``Orchestrator._gather_plugin_data`` delegates here) because the request
lifecycle calls ``self._gather_plugin_data(...)`` and tests replace it as a bound
method. ``any_agent_can`` / ``first_target_agent`` are likewise re-exposed as thin
orchestrator wrappers (called directly in test_routing).
"""

from __future__ import annotations

import asyncio
import logging
import re
import unicodedata
from collections.abc import Callable

from .iteration_budget import time_for
from .llm import local_turn
from .log import log_error
from .errors import E_PLUGIN_BLOCKED, E_PLUGIN_EXEC_FAIL

logger = logging.getLogger("jarvis.orchestrator")

# Live-plugin fan-out tuning. The eligibility checks (keyword match + permission
# gate) are cheap and synchronous; only the awaitable plugin calls run
# concurrently, so a query that triggers several plugins (weather + news +
# calendar …) no longer pays serial network round-trips, and one slow API can't
# stall the whole turn.
PLUGIN_TIMEOUT_S = 8.0
PLUGIN_CONCURRENCY = 6

# These are requests about retained text. Sending the whole question to a live
# plugin because it also mentions "search", weather or mail can disclose it.
_HISTORY_LOOKUP = re.compile(
    r"\bsession_search\b|\b(?:chat|conversation|session) history\b"
    r"|\b(?:my|our|past|previous|old|saved|imported|hermes) (?:chats?|conversations?|sessions?)\b"
    r"|\bistoric(?:ul)? (?:de |al )?(?:conversati|discuti|chat|mesaj)\w*"
    r"|\b(?:in|din) (?:conversati|discuti|chatul|chaturile)\w*"
)

# The owner's own balances ("how much is in my account", "ce sold am") and spending
# ("what did I spend this month", "cât am cheltuit"). Compared with diacritics removed.
# A match reads the bank export and keeps the turn on a local model and out of the
# conversation, so it takes a question about the owner's own money: "balance", "sold",
# "card" or "spent" alone is not one.
_BANK_NOUN = r"(?:bank|accounts?|cards?|checking|savings)"
_CONT = r"(?:(?:cont|card)(?:ul|ului|uri|urile|urilor)?)"
_BANK_BALANCES = re.compile(
    rf"^(?:show |tell |give |check |what'?s |what is |me |the |my |our |current |account |bank )*balances?$"
    rf"|\b(?:bank|account|checking|savings|current|card) balances?\b"
    rf"|\b(?:my|our) (?:(?:bank|account|current|available|savings|checking|total|ing|libra) )*balances?\b"
    rf"|\bbalances? (?:of|in|on|for|across) (?:all )?(?:my|our) (?:\w+ )?{_BANK_NOUN}\b"
    # "how much is left in my account", not "how much does my card cost"
    rf"|\bhow much(?: (?:money|cash|is|are|do|have|has|i|we|there|got|left|still|now|currently|available))*"
    rf" (?:in|on|across) (?:all )?(?:of )?(?:my|our|the) (?:\w+ ){{0,2}}{_BANK_NOUN}\b"
    rf"|\bhow much (?:money |cash )?(?:does|do) (?:my|our) (?:\w+ )?{_BANK_NOUN} (?:have|hold)\b"
    r"|\bhow much (?:money |cash )(?:do (?:i|we)(?: still| currently| really)? have|have (?:i|we)(?: got)?|am i left with)"
    r"\b(?! to\b)"
    r"|\bhow much (?:do (?:i|we)(?: still)? have|have (?:i|we)(?: got)?) left\b(?=$| (?:this|until|till|for the|after|in|on))"
    r"|\bhow much (?:money |cash )?is left (?:this (?:week|month)|(?:until|till|before) (?:pay ?day|my salary)|for the month)\b"
    r"|\bhow much (?:money|cash) is left\b"
    r"|\b(?:do|have) (?:i|we)(?: have| got)? enough money\b"
    rf"|\bwhat(?:'s| is|s) (?:left )?(?:in|on) (?:my|our) (?:\w+ )?{_BANK_NOUN}\b"
    r"|^(?:(?:care|cat|ce) (?:e|este|i|-i) )?sold(?:ul|urile)?$|\bcare(?:-i| e| este)? soldul$"
    # "arata-mi soldul", "vreau sa vad soldul", "poti sa-mi spui soldul"
    r"|\b(?:arata|spune|zi|da|citeste|verifica|afiseaza|zici|spui|arati|dai|vad|stiu|aflu|verifici)(?:-(?:mi|ne))?"
    r"(?: (?:mie|te rog|care(?: e| este|-i)?|cat(?: e| este|-i)?|si|acum))* (?:soldul|soldurile)"
    r"(?=$| (?:meu|mele|nostru|acum|azi|astazi|te rog|la zi|curent|si)\b)"
    r"|\bce sold(?:uri)? (?:mai )?(?:am|avem)\b|\bsold (?:am|avem|curent|disponibil|bancar|total)\b"
    r"|\bsold(?:ul|urile)? (?:meu|mele|nostru|noastre|curent|disponibil|bancar|total)\b"
    rf"|\bsold(?:ul|uri|urile)?\b.{{0,20}}\b{_CONT}\b"
    r"|\bcati bani (?:mai )?(?:am|avem)\b(?! (?:de |cheltuit|dat|platit|primit|incasat|castigat|nevoie))"
    r"|\bcati bani (?:mi|ne)-au (?:mai )?ramas\b|\bcat (?:mi|ne)-a (?:mai )?ramas\b(?=$| (?:in|pe|la|din|luna|pana))"
    r"|\bcat(?:i)?(?: (?:bani|mai|am|avem|e|este|sunt|ramas|mi-a|ne-a|mi-au|ne-au|acum))* (?:in|pe|la)"
    rf" (?:toate )?(?:banca|{_CONT})\b"
    rf"|\b(?:am|avem) (?:\w+ )?bani (?:\w+ )?(?:in|pe) {_CONT}\b|\bbani (?:am|avem) (?:in|pe) {_CONT}\b"
    r"|\b(?:am|avem) (?:destui|suficienti) bani\b"
)
_PERIOD = (r"(?:today|yesterday|this|last|past|since|so far|per month|monthly|azi|astazi|ieri|luna|saptamana|anul|"
           r"weekend|total|pe|pentru|in ultim)")
_WHEN = (r"(?:today|yesterday|(?:this|last|the past|the last|per|each|every) (?:\w+ )?(?:day|week|weekend|month|quarter|"
         r"year)s?|so far|(?:in |for |since )?(?:january|february|march|april|may|june|july|august|september|october|"
         r"november|december))")
_CAND = (r"(?:azi|astazi|ieri|luna|lunile|saptamana|anul|weekend|weekendul|in ultim\w*|(?:in |pe |din |lunii )?(?:ianuarie|februarie|"
         r"martie|aprilie|mai|iunie|iulie|august|septembrie|octombrie|noiembrie|decembrie))")
_BANK_SPENDING = re.compile(
    r"\b(?:did|have|do|had) (?:i|we) (?:\w+ )?(?:spent|spend|spending|earned|earn)\b"
    r"|\b(?:how much|what|where)\b.{0,20}\b(?:i|we)(?:'ve| have)? (?:spent|spend|earned)\b"
    rf"|\bhow much (?:was|is|has been|have been|got) spent\b.{{0,40}}\b{_PERIOD}\b"
    r"|\bhow much (?:money )?(?:did|have) (?:i|we) (?:pay|paid|receive|received)\b"
    r"|\b(?:my|our) (?:\w+ )?(?:spending|expenses|expenditures?)\b"
    r"|\b(?:my|our) (?:monthly )?income\b"
    # "spending this month", "show me the expenses for December", "total income last month"
    rf"|^(?:(?:show|tell|give|list|what'?s|what|is|are|were|was|how|much|me|the|my|our|total|all|about|and|please|bank|card|"
    rf"monthly) )*(?:spendings?|expenses|expenditures?|income|earnings)(?: (?:and|or|vs) (?:spending|expenses|income))?"
    rf"(?: (?:in|for|from|on|of))? {_WHEN}\b"
    r"|\b(?:my|our|the|current|monthly) burn[- ]?rate\b|^burn[- ]?rate$|\bburn[- ]?rate(?:-ul| ul)?(?: (?:meu|nostru))\b"
    r"|\b(?:my|our|financial|cash) runway\b|\brunway-ul\b"
    r"|\b(?:cat|cati|ce|unde|total)\b.{0,25}\b(?:am|avem|s-a|s-au) (?:mai )?cheltuit\b"
    r"|\b(?:cat|cati|ce|unde)\b.{0,15}\bcheltui(?:esc|m)\b"
    rf"|\b(?:cat|cati bani) am (?:mai )?(?:dat|platit|incasat|primit)\b.{{0,40}}\b{_PERIOD}\b"
    # "ce venit am avut luna asta", "venituri luna asta", "cat am castigat luna trecuta"
    rf"|\b(?:ce|cat|cate|care|total) (?:\w+ )?(?:venit(?:ul|uri|urile)?|incasari(?:le)?) (?:\w+ ){{0,2}}(?:am|avem|avut)\b"
    r"|\bvenit(?:ul|urile) (?:meu|mele|nostru|noastre)\b"
    rf"|^(?:(?:arata|spune|zi|da)-(?:mi|ne) |care (?:e|este|sunt|au fost) |ce |total )?(?:venit(?:ul|uri|urile)?|incasari(?:le)?|"
    rf"cheltuieli(?:le)?)(?: (?:si|de|din|in|pe))* {_CAND}\b"
    rf"|\bcat am (?:mai )?castigat\b.{{0,20}}\b{_CAND}\b"
    r"|\bcheltuielile\b(?=$| (?:mele|noastre|pe|din|de|luna|lunii))|\bcheltuieli (?:am|avem|luna|lunare)\b|^cheltuieli$"
)
# "I have spent weeks on this" and "how many hours did I spend" are not about money; "what
# did I spend this week" is.
_TIME = (r"(?:time|seconds?|minutes?|hours?|days?|nights?|evenings?|mornings?|afternoons?|weeks?|weekends?|months?|"
         r"years?|decades?|life|lifetime|holidays?|vacation|christmas|timp(?:ul)?|minut(?:e|ele)|or(?:a|e|ele)|"
         r"zi(?:ua|le|lele)?|saptaman(?:a|i|ile)|luni(?:le)?|ani(?:i)?|viata)")
_NOT_CASH = (r"(?:energ(?:y|ie|ia)|efforts?|efort(?:ul)?|attention|atentie|tokens?|tokeni(?:i)?|tokenuri|calories|calorii|"
             r"words?|cuvinte|breath|electricity|curent electric|bandwidth|compute|memory|requests?|points?|puncte|miles)")
_SPENT_ON_TIME = re.compile(
    r"\b(?:spent|spend|spending|cheltuit)"
    r"(?: (?:the|all|my|our|a|an|some|so|too|much|many|several|few|most|more|half|whole|entire|free|summer|winter|of|\d+|one|two|three|"
    rf"toata|tot|toate|multe|mult|cateva|doua|trei)){{1,4}} {_TIME}\b"
    rf"|\b(?:spent|spend|spending|cheltuit) {_TIME}\b"
)
_SPENT_OTHER = re.compile(
    # "what did I spend my energy on", "have we spent enough tokens"
    r"\b(?:spent|spend|spending|cheltuit|consumat)(?: (?:the|all|my|our|a|an|some|so|too|much|many|enough|most|more|less|"
    rf"fewer|half|of|any|\d+|toata|toate|multa|multe|multi|prea|destui|destula))* {_NOT_CASH}\b"
    rf"|\b(?:how|cat|cate|cati|what|ce) (?:much |many |of |my |mai |mult )*{_NOT_CASH}\b"
    rf"|\b(?:how|cat|cate|cati|what|ce) (?:much |many |long |mai |mult |of |my |our )*{_TIME}\b"
)
# In these the time says when, not what was spent: "how much did I spend all week", "cât am
# cheltuit săptămâna asta" (the Romanian definite form, or luni, which is also Monday), "... 3 days ago".
_SPENT_WHEN = re.compile(
    r"\bhow much (?:money |cash )?(?:did|do|have|had|has) (?:i|we) (?:\w+ )?(?:spent|spend)\b(?! (?:\w+ )?time\b)"
    r"|\b(?:spent|spend) (?:\w+ ){1,3}ago\b"
    r"|\bcheltuit (?:toata |tot |toate )?(?:saptamana|ziua|zilele|saptamanile|lunile|orele|anii)\b"
    r"|\bcheltuit luni\b(?! (?:intregi|de|la rand|bune))"
)
#: A text about a rule, a form or a program, not about what was spent.
_ABOUT_PAPER = re.compile(r"\b(?:spending|expenses?|expenditures?|income) (?:policy|policies|polic\w*|template|form|app|apps|tracker|"
                          r"software|tool|rules?|guidelines?|limits?|tax|procedure|system|page|screen|feature|code|table|"
                          r"column|function)\b|\bpolitica de cheltuieli\b")
_NOT_MONEY = re.compile(r"\bwork[- ]life\b|\b(?:improve|train|lose|losing|lost|regain|keep|test) (?:my|our) balance\b"
                        r"|\b(?:my|our) balance (?:on|while|when)\b")


def bank_question(text: str) -> tuple[bool, bool]:
    """Whether *text* asks for the owner's balances, and for their spending."""
    folded = "".join(c for c in unicodedata.normalize("NFD", text.lower()) if not unicodedata.combining(c))
    folded = " ".join(folded.replace("\u2019", "'").split()).strip(" ?!.")
    return (bool(_BANK_BALANCES.search(folded)) and not _NOT_MONEY.search(folded),
            bool(_BANK_SPENDING.search(folded)) and not _SPENT_OTHER.search(folded)
            and (not _SPENT_ON_TIME.search(folded) or bool(_SPENT_WHEN.search(folded)))
            and not _ABOUT_PAPER.search(folded))


#: A sentence that asks for a search: the asking verb first ("find …", "can you look up …"), or the
#: web named as the place to look. "Search" or "find" elsewhere ("I can't find my keys") is not one.
_LEAD = (r"(?:[a-z]+, )?(?:(?:hey|hi|ok|okay|salut|nerva|jarvis|please|kindly|te rog|and|then|apoi|(?:can|could|would|will) you|"
         r"i (?:want|need) you to|(?:poti|ai putea|vreau) sa|sa|help me|ajuta-ma sa),? ){0,6}")
_WHERE = (r"(?:(?:on|in|through|pe|prin|the|for|dupa) )*(?:web|internet|online|google|net|duckduckgo)(?:-?ul)?")
_SEARCH_VERB = (r"(?:do (?:a |some )?(?:web |online |quick )?(?:search|research)|(?:web )?search|research|investigate|google|"
                r"find(?: out)?|look up|look for|caut[ai]|sa cauti|cerceteaza|gaseste|investigheaza)"
                # "Research shows that …", "find a way to tell her": the same words, and nothing to look up
                r"(?! (?:is|are|was|were|has|have|shows?|says?|suggests?|papers?|engines?|results?|a way|the way|the words|"
                r"time|the time|a reason|parties|party|warrant)\b)")
_SEARCH_ASKED = re.compile(
    rf"^{_LEAD}{_SEARCH_VERB}(?:-mi)?\b(?: (?:me|us|mie))?(?:,? {_WHERE}\b)?(?: (?:for|about|on|into|dupa|despre))?[ :,]+(?P<what>\S.*)$"
    rf"|^{_LEAD}(?:look|check|see|uita-te|verifica) (?:on |pe )?{_WHERE}\b(?: (?:for|about|after|dupa|despre))?[ :,]+(?P<there>\S.*)$"
    rf"|^(?P<whole>(?:what|who|when|where|which|how|ce|cine|cand|unde|care|cat)\b.*?),? {_WHERE}$")
#: What is asked of the search service is a question, never a page of text.
SEARCH_QUESTION_CHARS = 200
_AND_THEN = re.compile(r"(?i),? (?:and|then|si|\u0219i|apoi)(?: then| apoi)? (?:please )?(?:give|tell|show|send|write|make|"
                       r"summari[sz]e|list|explain|translate|save|put|compare|let|e-?mail|mail|text|message|call|forward|"
                       r"post|book|order|buy|reserve|remind|add|create|draft|print|read|open|spune|arata|arat\u0103|scrie|"
                       r"trimite|suna|sun\u0103|rezerva|rezerv\u0103|cumpara|cump\u0103r\u0103|adauga|adaug\u0103|"
                       r"fa|f\u0103|d\u0103|da)\b.*$")
#: Why somebody asks, and what they add about a person, are not the question either.
_AND_WHY = re.compile(r"(?i),? (?:because|so that|pentru c[a\u0103]|deoarece|fiindc[a\u0103])\b.*$"
                      r"|, (?:i|he|she|they|we|my|our|el|ea|ei|ele|eu)\b.*$")
#: "Google it", "Search online": the thing itself is in another sentence, and these words alone find nothing.
_NAMES_NOTHING = re.compile(r"(?:(?:and|out|it|that|them|him|her|one|some|something|more|the|a|on|for|web|internet|online|google|net|"
                            r"asta|ceva|mai|mult)(?: |$))+|and .*|si .*")
#: The owner's own things, which no search service has.
_KEPT_HERE = re.compile(
    r"(?:(?:in|through|prin|pe|the|all|any|a|an|for|last|latest|toate|ultim\w+) )*(?:memory|vault|inbox|calendar\w*|agenda|board|files?|"
    r"folders?|notes?|e-?mails?|e-?mail-?ul\w*|messages?|conversations?|chats?|documents?|cards?|tasks?|contacts|reminders?|"
    r"notit\w+|mesaj\w*|fisier\w*|dosar\w*|document\w*)\b")
#: What the owner calls their own or points at is not on the web, unless the sentence names the web.
_OWN = re.compile(r"\b(?:my|our|this|these|those|attached|above|below|meu|mea|mei|mele|nostru|noastra|noastre|nostri|asta|"
                  r"acest\w*|aceast\w*|atasat\w*)\b")
_WEB_NAMED = re.compile(r"\b(?:(?:on|through|pe|prin) (?:the )?(?:web|internet|google|duckduckgo|net)"
                        r"|search (?:(?:the )?(?:web|internet)|online))\b")


def _fold_same_length(text: str) -> str:
    """*text* in lower case without diacritics, one character for one."""
    out = []
    for char in text:
        plain = "".join(c for c in unicodedata.normalize("NFD", char.lower()) if not unicodedata.combining(c))
        out.append(plain if len(plain) == 1 else char)
    return "".join(out)


def search_question(text: str) -> str:
    """What the owner asks to have looked up on the web, in their words and without the rest of
    the message; empty when no sentence of it asks for that."""
    text = unicodedata.normalize("NFC", text)
    for sentence in re.split(r"(?<=[.!?])\s+|[\r\n]+", text):
        sentence = " ".join(sentence.split()).strip(" .!?")
        if not sentence or len(sentence) > 4 * SEARCH_QUESTION_CHARS:
            continue
        folded = _fold_same_length(sentence)
        asked = _SEARCH_ASKED.match(folded)
        if asked is None:
            continue
        part = next(name for name in ("what", "there", "whole") if asked.group(name) is not None)
        question = sentence[asked.start(part):asked.end(part)].strip(" .!?")
        question = re.sub(rf"(?i),? {_WHERE}$", "", question)
        question = _AND_WHY.sub("", _AND_THEN.sub("", question))   # what to do with it is not the search's business
        plain = _fold_same_length(question)
        if _NAMES_NOTHING.fullmatch(plain) or (
                (_OWN.search(plain) or _KEPT_HERE.match(plain)) and not _WEB_NAMED.search(folded)):
            continue
        if len(question) > SEARCH_QUESTION_CHARS:
            question = question[:SEARCH_QUESTION_CHARS + 1].rsplit(" ", 1)[0][:SEARCH_QUESTION_CHARS]
        if question:
            return question
    return ""


def _may_search(orch, intent, question: str) -> bool:
    """The switches of the tool ``web_search``: the tool loop is on, and an agent that answers this
    turn is offered it. Off, or not known, is no search."""
    from .web_tools import TOOL_SEARCH, search_refused

    offered = getattr(getattr(orch, "agent_tool_runtime", None), "offered_names", None)
    if not callable(offered):
        return False
    context = getattr(intent, "context", None) or {}
    agents = [context["_answered_by"]] if context.get("_answered_by") else (intent.target_agents or ["jarvis"])
    if not any(orch.permission_gate.check_call("websearch", a) and TOOL_SEARCH in offered(a) for a in agents):
        return False
    from .llm import nous_gateway

    if nous_gateway.not_for(agents) and nous_gateway.routed(nous_gateway.SEARCH):
        from .turn_notices import record_turn_notice

        record_turn_notice("web_search_detail", "The web was not searched: searches go through Nous Portal now, and this "
                                                "agent works only on this computer")
        return False                    # H041
    return not search_refused(orch, question)


async def _web_search(plugin, question: str):
    from .turn_notices import record_turn_notice

    rows = None
    try:
        rows = await plugin.search(question, max_results=5)
        return rows
    finally:            # also when it failed or took too long: the question may have been sent
        record_turn_notice("web_searched", f"Searched the web for: {question}" if rows
                           else f"A web search for this gave no result: {question}")


async def _bank_facts(orch, plugin, balances: bool, spending: bool) -> str:
    text, figures = await plugin.chat_facts(balances=balances, spending=spending)
    get_setting = getattr(orch, "get_setting", None)
    agreed = callable(get_setting) and get_setting(local_turn.CLOUD_OK_SETTING, False) is True
    return local_turn.LocalOnlyText(text) if figures and not agreed else text


def first_target_agent(orch, intent) -> str:
    return intent.target_agents[0] if intent.target_agents and len(intent.target_agents) > 0 else "jarvis"


def any_agent_can(orch, plugin: str, intent) -> bool:
    agents = intent.target_agents if intent.target_agents else ["jarvis"]
    return any(orch.permission_gate.check_call(plugin, a) for a in agents)


async def gather_plugin_data(orch, text: str, intent) -> dict:
    """Run every eligible live plugin concurrently and collect their data.

    Eligibility (keyword match + permission gate) is resolved synchronously by
    ``_eligible_plugins``; the awaitable calls then run together under a bounded
    semaphore with a per-plugin deadline. A plugin that times out or raises is
    logged and omitted — it never fails the turn or blocks the others. The
    result dict preserves the original plugin order so the prompt block is
    deterministic.
    """
    specs = _eligible_plugins(orch, text, intent)
    if not specs:
        return {}

    sem = asyncio.Semaphore(PLUGIN_CONCURRENCY)

    async def _run(make_coro: Callable[[], object]):
        async with sem:
            return await asyncio.wait_for(make_coro(), timeout=time_for("plugin", PLUGIN_TIMEOUT_S))

    results = await asyncio.gather(
        *(_run(make_coro) for _, make_coro in specs),
        return_exceptions=True,
    )

    data: dict = {}
    for (key, _), result in zip(specs, results):
        if isinstance(result, BaseException):
            log_error(logger, E_PLUGIN_EXEC_FAIL, name=key, detail=repr(result))
            continue
        if isinstance(result, local_turn.LocalOnlyText):
            local_turn.hold()           # before any model is chosen for this turn
        data[key] = result
    return data


def _eligible_plugins(orch, text: str, intent) -> list[tuple[str, Callable[[], object]]]:
    """Keyword + permission gating (cheap, synchronous).

    Returns ordered ``(result_key, coroutine_factory)`` specs for every plugin
    that should run this turn. Each factory, when called, returns the plugin's
    coroutine — deferred so ``gather_plugin_data`` can await them concurrently.
    Permission-blocked plugins are logged here, exactly as before.
    """
    text_lower = text.lower()
    folded = "".join(c for c in unicodedata.normalize("NFD", text_lower) if not unicodedata.combining(c))
    if _HISTORY_LOOKUP.search(folded):
        return []
    keywords = intent.context.get("keywords_found", [])
    specs: list[tuple[str, Callable[[], object]]] = []

    if "weather" in keywords or any(w in text_lower for w in ["weather", "vremea", "temperature", "ploaie", "temperatura"]):
        if any_agent_can(orch, "weather", intent):
            wp = orch.plugins.get("weather")
            if wp:
                location = extract_location(text)
                specs.append(("weather", lambda wp=wp, loc=location: wp.get_weather(loc)))
        else:
            log_error(logger, E_PLUGIN_BLOCKED, name="weather")

    if "news" in keywords or any(w in text_lower for w in ["news", "stiri", "headlines", "noutati"]):
        if any_agent_can(orch, "news", intent):
            np = orch.plugins.get("news")
            if np:
                category = "general"
                if any(w in text_lower for w in ["tech", "technology", "tehnologie"]):
                    category = "technology"
                elif any(w in text_lower for w in ["business", "afaceri"]):
                    category = "business"
                specs.append(("news", lambda np=np, cat=category: np.summarize(cat)))
        else:
            log_error(logger, E_PLUGIN_BLOCKED, name="news")

    if ("stock" in keywords or "$" in text or any(w in text_lower for w in [
            "stock", "ticker", "shares", "share price", "acțiuni", "actiuni",
            "bursa", "bursă", "cotați", "cotati", "nasdaq", "s&p"])):
        if any_agent_can(orch, "stock-quotes", intent):
            sp = orch.plugins.get("stock-quotes")
            if sp:
                from .plugins.stock_quotes import extract_symbols
                syms = extract_symbols(text)
                if syms:  # only fetch when a real ticker is present
                    specs.append(("stock_quotes", lambda sp=sp, s=syms: sp.get_summary(s)))
        else:
            log_error(logger, E_PLUGIN_BLOCKED, name="stock-quotes")

    balances, spending = bank_question(text)
    if balances or spending:
        bank = orch.plugins.get("balance")
        if bank and (bank.available() or bank.has_transactions_source()):
            if any_agent_can(orch, "balance", intent):
                specs.append(("bank", lambda: _bank_facts(orch, bank, balances, spending)))
            else:
                log_error(logger, E_PLUGIN_BLOCKED, name="balance")

    if "calendar" in keywords or any(w in text_lower for w in ["calendar", "agenda", "program", "sedin", "meeting", "eveniment"]):
        if any_agent_can(orch, "google-calendar", intent):
            gp = orch.plugins.get("google-calendar")
            if gp and gp.access_token:
                specs.append(("calendar", lambda gp=gp: gp.get_today_events()))

    if "email" in keywords or any(w in text_lower for w in ["email", "mail", "inbox", "mesaj", "hangup", "prim"]):
        if any_agent_can(orch, "gmail", intent):
            gp = orch.plugins.get("gmail")
            if gp and gp.access_token:
                specs.append(("email", lambda gp=gp: gp.list_messages(max_results=5)))

    wp = orch.plugins.get("websearch")
    if wp and (question := search_question(text)) and _may_search(orch, intent, question):
        specs.append(("websearch", lambda wp=wp: _web_search(wp, question)))

    if any(w in text_lower for w in ["revenue", "mrr", "subscription", "subscriptions",
                                     "venituri", "abonament", "abonamente", "revenuecat"]):
        if any_agent_can(orch, "revenuecat", intent):
            rc = orch.plugins.get("revenuecat")
            if rc and rc.available():
                specs.append(("revenue", lambda rc=rc: rc.overview_text()))
        else:
            log_error(logger, E_PLUGIN_BLOCKED, name="revenuecat")

    if any(w in text_lower for w in ["ad spend", "meta ads", "facebook ads", "advertising",
                                     "campaign", "campaigns", "campanii", "reclame"]):
        if any_agent_can(orch, "meta-ads", intent):
            ma = orch.plugins.get("meta-ads")
            if ma and ma.available():
                specs.append(("ads", lambda ma=ma: ma.insights_text()))
        else:
            log_error(logger, E_PLUGIN_BLOCKED, name="meta-ads")

    if any(w in text_lower for w in ["scheduled posts", "social queue", "content calendar",
                                     "postari programate", "calendar de continut", "postiz"]):
        if any_agent_can(orch, "postiz", intent):
            pz = orch.plugins.get("postiz")
            if pz and pz.available():
                specs.append(("social-schedule", lambda pz=pz: pz.queue_text()))
        else:
            log_error(logger, E_PLUGIN_BLOCKED, name="postiz")

    return specs


#: Words that are no part of a place's name: a place written in small letters ends before one.
_NO_PLACE_WORDS = (
    "a an the my our and or but for so to of in on at by with without if when where while because since as is are was will "
    "during before after until around now right today tonight tomorrow this next please tell show give like i he she it we they "
    "monday tuesday wednesday thursday friday saturday sunday morning afternoon evening weekend "
    "si sau dar ca pentru pe cu fara daca cand unde cat acum azi astazi diseara maine poimaine te rog spune este e sa "
    "luni marti miercuri joi vineri sambata duminica dimineata seara weekendul")
_NO_PLACE = frozenset(_NO_PLACE_WORDS.split())
_IN_A_NAME_WORDS = "de del la le pe sur of am an der upon do da dos das du al el cu"      # Rio de Janeiro
_IN_A_NAME = frozenset(_IN_A_NAME_WORDS.split())
_SHORTENED = frozenset(("st.", "sf.", "mt.", "ft."))                              # St. Moritz
_ITS_REGION = re.compile(r",\s+[^\W\d_a-z][\w-]+(?:\s[^\W\d_a-z][\w-]+)?(?=\s*[.?!]*\s*$)")      # "Paris, Texas?"


def _place(said: str) -> str:
    """The name of a place at the start of *said*, and no word after it: the words with a capital
    letter, or for a name in small letters one word, two at most ("new york")."""
    words, name = said.split(), []
    for at, word in enumerate(words):
        plain, after = _fold_same_length(word).strip("."), words[at + 1:at + 2]
        if plain in _IN_A_NAME and name and after and after[0][0].isupper() == name[0][0].isupper():
            name.append(word)
            continue
        if plain in _NO_PLACE or name and (
                name[-1].endswith(".") and name[-1].lower() not in _SHORTENED
                or name[0][0].isupper() and not word[0].isupper()
                or name[0][0].islower() and sum(part not in _IN_A_NAME for part in name) >= 2):
            break
        name.append(word)
    return " ".join(name[:5]).rstrip(".")


def extract_location(text: str) -> str:
    """The place a message about the weather names; empty for the owner's own. It goes to the
    weather service, so it ends where the place does and never carries the rest of the message."""
    text = unicodedata.normalize("NFC", text)
    for word in ("in", "\u00een", "la", "pentru", "din"):
        found = re.search(rf"(?i)(?:^|\s){word}\s+(\w[^,;:?!()\r\n]*)", text)
        if found and (name := _place(found.group(1))):
            region = _ITS_REGION.match(text, found.end()) if found.group(1).strip() == name else None
            return name + (region.group() if region else "")
    return ""


#: What these bring are figures. Any other lookup, and one added later, brings words that
#: somebody else wrote: a headline, a mail, an invitation, a page of the web.
FIGURES_ONLY = frozenset({"weather", "stock_quotes", "bank", "revenue", "ads"})


def holds_outside_text(data: dict) -> bool:
    return any(value and key not in FIGURES_ONLY for key, value in data.items())


def format_plugin_data(data: dict) -> str:
    if not data:
        return ""
    blocks = []
    for key, value in data.items():
        if value:
            blocks.append(f"[REAL-TIME DATA — {key.upper()}]:\n{value}")
    return "\n\n".join(blocks) + "\n\n" if blocks else ""
