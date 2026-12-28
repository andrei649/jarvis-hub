"""H284 — the Romanian of sentences that are kept in a constant of the hub: what each slash command does, and the
answers a command chooses from a table. ``owner_language.known`` looks them up; a sentence made where it is said has
both wordings there (``owner_language.say``). ``tests/test_h284_owner_clock.py`` fails for a command without words.
"""

from __future__ import annotations

#: What each command does, as /help and the command menu say it.
COMMANDS: dict[str, str] = {
    "the commands you can use here":
        "comenzile pe care le poți folosi aici",
    "browse or search commands, bundles and available skill shortcuts":
        "răsfoiește sau caută comenzile, pachetele și scurtăturile de abilități",
    "your platform, scope, sender id, tier and the commands you can run":
        "platforma, locul, id-ul tău, nivelul și comenzile pe care le poți rula",
    "backend, agents, autonomy mode, e-stop and this conversation":
        "motorul, agenții, modul de autonomie, oprirea de urgență și conversația aceasta",
    "show or set how much runs without asking (the approval mode)":
        "arată sau alege cât rulează fără să întrebe (modul de aprobare)",
    "list requests waiting for you, or read and approve one exactly":
        "arată cererile care te așteaptă sau citește și aprobă una exact",
    "refuse waiting requests; the reason goes back to what asked":
        "refuză cereri în așteptare; motivul ajunge la cine a cerut",
    "the five most recent sessions, and this one; find, pin and archive others":
        "cele mai recente cinci conversații și cea de aici; găsește, fixează și arhivează altele",
    "show or rename this conversation":
        "arată sau schimbă numele conversației",
    "start a fresh conversation and save this one":
        "începe o conversație nouă și o salvează pe aceasta",
    "same as /new":
        "la fel ca /new",
    "this chat topic's own conversation; /topic new starts another here":
        "conversația proprie a subiectului acesta; /topic new începe alta aici",
    "remove the last exchanges while preserving history":
        "scoate ultimele schimburi de mesaje și păstrează istoricul",
    "send your last message again for a new reply":
        "trimite din nou ultimul tău mesaj, pentru alt răspuns",
    "copy this conversation into a new one and switch to it":
        "copiază conversația într-una nouă și trece la ea",
    "switch to a saved conversation":
        "trece la o conversație salvată",
    "save this conversation as a file, attached here when the chat takes files":
        "salvează conversația ca fișier, atașat aici când se pot trimite fișiere",
    "recent conversations, messages, tokens and models in total":
        "conversații, mesaje, jetoane și modele din ultima vreme, în total",
    "this conversation's last exchanges, with no model call":
        "ultimele schimburi de mesaje de aici, fără apel la model",
    "ask a side question about this conversation; nothing is added to it":
        "pune o întrebare alăturată despre conversație; nu i se adaugă nimic",
    "send mid-turn guidance to a running turn in this conversation":
        "îndrumă un răspuns în curs din conversația aceasta",
    "cloud provider quota left, any 429 hold, and what this conversation used":
        "cât a mai rămas la furnizorii din cloud, pauzele 429 și ce a folosit conversația aceasta",
    "engage the emergency stop":
        "activează oprirea de urgență",
    "engage the emergency stop and stop the reply being written in this chat":
        "activează oprirea de urgență și oprește răspunsul care se scrie aici",
    "stop the reply being written in this chat, and nothing else":
        "oprește răspunsul care se scrie aici și nimic altceva",
    "reply to an answer of Nerva's with this to delete it from the chat":
        "trimite asta ca răspuns la un mesaj al Nervei ca să îl ștergi din conversație",
    "messages that wait unsent in this chat; send, change or drop one":
        "mesajele care așteaptă netrimise aici; trimite, schimbă sau șterge unul",
    "lift the emergency stop":
        "ridică oprirea de urgență",
    "request a human-approved hub restart":
        "cere o repornire a hub-ului, aprobată de un om",
    "your scheduled jobs and whether the scheduler is alive":
        "sarcinile tale programate și dacă planificatorul rulează",
    "arm a reminder: /remind <when> | <message>":
        "programează un memento: /remind <când> | <mesaj>",
    "schedule a ready-made automation; a name alone asks for each value":
        "programează o automatizare gata făcută; doar numele cere fiecare valoare",
    "automations Nerva suggests or an agent proposed; accept or dismiss each":
        "automatizări sugerate de Nerva sau propuse de un agent; acceptă sau respinge fiecare",
    "spoken replies in this chat: off, voice-for-voice, or always":
        "răspunsuri rostite aici: oprit, voce la voce sau mereu",
    "what a long turn shows in this chat: quiet, tools, or log":
        "ce arată aici un răspuns lung: quiet, tools sau log",
    "switch this conversation's personality preset":
        "schimbă personalitatea conversației",
    "show or choose the model that answers here":
        "arată sau alege modelul care răspunde aici",
    "ask several models one question; one of them writes the answer":
        "pune aceeași întrebare mai multor modele; unul dintre ele scrie răspunsul",
    "how hard the model thinks here, and whether you see it":
        "cât gândește modelul aici și dacă vezi asta",
    "draft a skill from this conversation, for you to edit and approve":
        "schițează o abilitate din conversația aceasta, pe care o modifici și o aprobi",
    "review this conversation now for memories and skill changes":
        "revizuiește acum conversația pentru amintiri și schimbări de abilități",
    "memory writes waiting for your approval: pending, approve, reject, approval":
        "scrierile de memorie care îți așteaptă aprobarea: pending, approve, reject, approval",
    "your skill bundles, and how to load one into a turn":
        "pachetele tale de abilități și cum încarci unul într-un mesaj",
    "load every skill of a bundle into this turn (/<bundle> works too)":
        "încarcă toate abilitățile unui pachet în mesajul acesta (merge și /<pachet>)",
    "rescan installed skills and report what changed":
        "recitește abilitățile instalate și spune ce s-a schimbat",
    "preview saved MCP config reload and confirm tool changes":
        "arată ce ar schimba reîncărcarea configurației MCP și confirmă uneltele",
    "save a private local diagnostic report":
        "salvează un raport local, privat, de diagnostic",
    "show local egress, proxy and credential status":
        "arată ieșirile în rețea, proxy-ul și starea cheilor",
    "show local unstaged, staged or HEAD changes":
        "arată schimbările locale nepregătite, pregătite sau față de HEAD",
    "show the running Nerva version":
        "arată versiunea Nerva care rulează",
    "show the active profile and its data home":
        "arată profilul activ și dosarul lui de date",
    "inspect channels or pause and resume a failing channel":
        "verifică, oprește temporar sau reia canalele",
    "request a human-approved update to the trusted target":
        "cere o actualizare aprobată de un om, la versiunea de încredere",
    "checkpoint previews and approved owner operations":
        "previzualizări și operații aprobate cu puncte de revenire",
    "list checkpoints or request an approved restore":
        "arată punctele de revenire sau cere o restaurare aprobată",
    "manage your task boards":
        "administrează-ți tablourile de sarcini",
    "manage your projects and folders":
        "administrează-ți proiectele și dosarele",
    "propose a goal for a work run; it waits for your approval":
        "propune un obiectiv de lucru; îți așteaptă aprobarea",
    "add an acceptance criterion to the running goal":
        "adaugă un criteriu de acceptare la obiectivul în curs",
    "plan mode: only reads run here, and the plan is saved as a file":
        "modul de planificare: aici se rulează doar citiri, iar planul se salvează ca fișier",
    "repeat a prompt in this conversation on a cadence, or self-paced":
        "repetă o cerere în conversația aceasta, la un ritm sau după cum merge",
    "same as /loop":
        "la fel ca /loop",
    "run a local turn in the background and get its reply here":
        "rulează local în fundal și primește răspunsul aici",
    "what is running now: background tasks, sub-agents, jobs, approved work":
        "ce rulează acum: sarcini de fundal, sub-agenți, sarcini programate, lucru aprobat",
    "programs an approved command left running in the background: read, stop or restart one":
        "programe lăsate în fundal de o comandă aprobată: citește, oprește sau repornește unul",
    "repeat a bounded prompt in this conversation":
        "repetă de un număr de ori o cerere în conversația aceasta",
    "make this chat the home for Nerva's own Telegram messages":
        "fă din conversația aceasta locul mesajelor proprii ale Nervei pe Telegram",
    "name this chat so sends and jobs can deliver to it, or list the names":
        "dă un nume conversației acesteia, ca să se poată livra aici, sau arată numele",
    "what fills the model's window in this conversation":
        "ce umple fereastra modelului în conversația aceasta",
    "summarise the older messages and keep the last ones; the full conversation stays saved":
        "rezumă mesajele vechi și le păstrează pe ultimele; conversația întreagă rămâne salvată",
    "detect, save and run a project's test/build recipe; its evidence":
        "găsește, salvează și rulează testele și construirea unui proiect, cu dovezile lor",
    "work in a git worktree of your own, go on in one, list or reclaim them":
        "lucrează într-o copie git proprie, continuă în una, le arată sau le recuperează",
    "a read-only reviewer sub-agent reviews this conversation's work and diff":
        "un sub-agent care doar citește revizuiește lucrul și diferențele din conversația aceasta",
    "sub-agents that ran, and their results (each delivered once)":
        "sub-agenții care au rulat și rezultatele lor (fiecare livrat o dată)",
    "inspect, switch, scale or toggle your Petdex companion":
        "vezi, schimbă, redimensionează sau oprește companionul Petdex",
    "generate Hatch-a-Pet candidate drafts or adopt one":
        "generează schițe de companion sau adoptă una",
    "list, inspect or switch the CLI terminal colour skin":
        "arată sau schimbă culorile terminalului",
}

#: Answers, and parts of answers, that commands take from a constant.
ANSWERS: dict[str, str] = {
    "\"Stop all agents\" is on: no action of an agent runs. /resume and `nerva estop resume` do not lift it. Lift it in the app: Trust, Emergency stop, disengage.":
        "„Oprește toți agenții” este pornit: nu rulează nicio acțiune a unui agent. /resume și `nerva estop resume` nu îl ridică. Ridică-l în aplicație: Încredere, Oprire de urgență.",
    "The emergency stop is on too: no new work starts by itself. Releasing the agents does not lift it. Lift it with /resume in a chat or `nerva estop resume`.":
        "Este activată și oprirea de urgență: nicio muncă nouă nu pornește singură. Repornirea agenților nu o ridică. Ridic-o cu /resume într-o conversație sau cu `nerva estop resume`.",
    "Whether \"Stop all agents\" is on could not be read. Look in the app: Trust, Emergency stop.":
        "Nu s-a putut citi dacă „Oprește toți agenții” este pornit. Uită-te în aplicație: Încredere, Oprire de urgență.",
    "Use /queue to list what waits, /queue send N or /queue drop N for one message, /queue edit N <new words> to change it, /queue hold <message> to keep one unsent, and /queue resume to let new messages run again.":
        "Folosește /queue ca să vezi ce așteaptă, /queue send N sau /queue drop N pentru un mesaj, /queue edit N <textul nou> ca să îl schimbi, /queue hold <mesaj> ca să ții unul netrimis și /queue resume ca mesajele noi să se trimită din nou.",
    "A turn is still running in this conversation; try /refine again when it has answered.":
        "În conversația aceasta încă se scrie un răspuns; încearcă din nou /refine după ce se termină.",
    "A review is already running; try again in a moment.":
        "O revizuire rulează deja; încearcă din nou peste puțin timp.",
    "Today's review budget (learning.review_daily_budget) is spent; try again tomorrow.":
        "Bugetul de revizuiri de azi (learning.review_daily_budget) s-a terminat; încearcă din nou mâine.",
    "Reviews are switched off: learning.review_daily_budget is 0.":
        "Revizuirile sunt oprite: learning.review_daily_budget este 0.",
    "At least half of today's review budget went to reviews the local model cut off or left malformed; if they were cut off, raise learning.review_max_tokens rather than the budget, or try again tomorrow.":
        "Cel puțin jumătate din bugetul de revizuiri de azi s-a dus pe revizuiri tăiate sau stricate de modelul local; dacă au fost tăiate, mărește learning.review_max_tokens, nu bugetul, sau încearcă din nou mâine.",
    "The review could not run: it needs a local model, and none answered (reviews never leave this machine).":
        "Revizuirea nu a putut rula: are nevoie de un model local și niciunul nu a răspuns (revizuirile nu pleacă niciodată de pe acest calculator).",
    "The local model did not finish the review in time; nothing was kept. Try again, or with a narrower focus.":
        "Modelul local nu a terminat revizuirea la timp; nu s-a păstrat nimic. Încearcă din nou sau cu un subiect mai restrâns.",
    "The local model spent its whole answer on thinking and wrote no review; nothing was kept. Raise learning.review_max_tokens, or try a narrower focus.":
        "Modelul local și-a cheltuit tot răspunsul pe gândire și nu a scris nicio revizuire; nu s-a păstrat nimic. Mărește learning.review_max_tokens sau încearcă un subiect mai restrâns.",
    "The local model's review was cut off or malformed, so nothing was kept. Raise learning.review_max_tokens, or try a narrower focus.":
        "Revizuirea modelului local a fost tăiată sau stricată, așa că nu s-a păstrat nimic. Mărește learning.review_max_tokens sau încearcă un subiect mai restrâns.",
    "There is no conversation here to review yet.":
        "Nu este încă aici nicio conversație de revizuit.",
    "Only the owner's own turns are reviewed; nothing was read or kept.":
        "Se revizuiesc doar mesajele proprietarului; nu s-a citit și nu s-a păstrat nimic.",
    "The review may use no tool, so it did not run: learning.review_tools names none. Put memory or skill_propose in it (Console → Admin → Settings) to use /refine.":
        "Revizuirea nu poate folosi nicio unealtă, așa că nu a rulat: learning.review_tools nu numește niciuna. Pune memory sau skill_propose acolo (Consolă → Administrare → Setări) ca să folosești /refine.",
    "The review could not place this turn, so it did not run; nothing was kept.":
        "Revizuirea nu a putut stabili de unde vine mesajul, așa că nu a rulat; nu s-a păstrat nimic.",
    "This conversation was imported from another assistant; it is never reviewed into memory or skills.":
        "Conversația aceasta a fost importată de la alt asistent; nu se revizuiește niciodată în memorie sau abilități.",
    "This conversation holds an image reading; it is never reviewed into memory or skills.":
        "Conversația aceasta are o citire de imagine; nu se revizuiește niciodată în memorie sau abilități.",
    "The learning reviewer is not available on this hub.":
        "Revizorul de învățare nu este disponibil pe acest hub.",
    "The side question could not be answered: it needs a local model, and none answered (side questions never leave this machine).":
        "Nu s-a putut răspunde la întrebarea alăturată: are nevoie de un model local și niciunul nu a răspuns (aceste întrebări nu pleacă niciodată de pe acest calculator).",
    "for your next message only":
        "doar pentru mesajul următor",
    "this conversation's choice":
        "alegerea acestei conversații",
    "set for this topic":
        "setată pentru acest subiect",
    "set for this chat":
        "setată pentru această conversație",
    "set for this channel":
        "setată pentru acest canal",
    "the hub-wide default":
        "cea implicită a hub-ului",
    "Usage: /memory pending | approve <id|all> | reject <id|all> [<reason>] | approval [on|off]":
        "Folosire: /memory pending | approve <id|all> | reject <id|all> [<motiv>] | approval [on|off]",
    "Nothing changed.":
        "Nu s-a schimbat nimic.",
    "each action is decided by its risk tier: reads and reversible actions run, a payment inside your per-action and daily money caps runs, any other irreversible action asks":
        "fiecare acțiune se hotărăște după riscul ei: citirile și acțiunile care se pot anula rulează, o plată sub plafonul tău pe acțiune și pe zi rulează, orice altă acțiune care nu se poate anula întreabă",
    "anything with a side effect waits for your approval; an approval of a terminal command, a checkpoint operation, a browser step or a provider change takes effect only in auto":
        "orice are un efect așteaptă aprobarea ta; o aprobare pentru o comandă în terminal, un punct de revenire, un pas în browser sau o schimbare de furnizor are efect doar în auto",
    "nothing a machine approved runs: every action waits for your approval and the proactive loop is paused; an approval of a terminal command, a checkpoint operation, a browser step or a provider change takes effect only in auto":
        "nu rulează nimic aprobat de o mașină: orice acțiune așteaptă aprobarea ta, iar bucla proactivă este în pauză; o aprobare pentru o comandă în terminal, un punct de revenire, un pas în browser sau o schimbare de furnizor are efect doar în auto",
    "text only":
        "doar text",
    "a voice note back when you send a voice note":
        "un mesaj vocal înapoi când trimiți unul",
    "a voice note with every reply":
        "un mesaj vocal cu fiecare răspuns",
    "a long turn says nothing before its answer":
        "un mesaj lung nu spune nimic înainte de răspuns",
    "a long turn says that it is still working":
        "un mesaj lung spune că încă se lucrează",
    "a long turn also names the tools it uses":
        "un mesaj lung numește și uneltele folosite",
    "a long turn says that it is still working, and the tools it uses go to a file on this hub":
        "un mesaj lung spune că încă se lucrează, iar uneltele folosite se scriu într-un fișier de pe acest hub",
    "The summary model failed":
        "Modelul de rezumat a eșuat",
    "The summary model gave no usable text":
        "Modelul de rezumat nu a dat un text folosibil",
    "The summary model stopped before it finished":
        "Modelul de rezumat s-a oprit înainte să termine",
    "There is no model on this computer that can write the summary now":
        "Pe acest calculator nu este acum un model care să scrie rezumatul",
    "The summary model was not ready in time":
        "Modelul de rezumat nu a fost gata la timp",
    "The summary model failed a moment ago and is not asked again for a minute":
        "Modelul de rezumat a eșuat adineauri și nu mai este întrebat timp de un minut",
    "The review did not run.":
        "Revizuirea nu a rulat.",
}

__all__ = ["ANSWERS", "COMMANDS"]
