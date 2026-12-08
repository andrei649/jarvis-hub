# Sprint: echivalarea funcțiilor Hermes

> **8 decembrie 2026.** [Auditul actual](research/2026-12-08-hermes-audit.md) păstrează cele 697 de identificatoare și separă schimbările recente din Hermes. Pentru utilizarea zilnică, începe cu SW-01 din [backlog](../BACKLOG.md#daily-use-after-hermes--2026-12-08) și urmează [planul de trecere](WORKSHOP_ROADMAP.md). Instrucțiunile din noiembrie descriu campania inițială.

> **Current workflow (2026-11-04):**
> [`autonomous-development-objective.md`](hermes/autonomous-development-objective.md)
> governs the local 697-contract campaign. Start with the cumulative
> [`CAMPAIGN_HANDOFF.md`](hermes/CAMPAIGN_HANDOFF.md), confirm its checkout/SHA,
> integrate the current batch, and query current records before selecting another
> contract. Interrupt only for a concrete blocking security, correctness or build
> defect. The dated milestones below are evidence at their stated SHAs, not an
> active pick order or current acceptance claim. No stage, commit, push, merge,
> deploy, PR update, paid activation or schedule reactivation in this campaign.


> Frozen H011/H277 milestone, 2026-10-04, source `b9d4d22d`: complete backend
> 23,086 passed, 34 ordinary skips, one existing xfail, zero failures/errors;
> all 3,109 frozen inputs unchanged. Serial clients passed HUD V2 1,889,
> mobile 185 and legacy HUD 233; their source inputs remain unchanged.
> H011/H277 remain partial. See [exact full evidence](hermes/evidence/h011-h277-reconciled-full-2026-10-04.json).

> Frozen H011/H277 follow-up, 2026-10-04, source `f2318ee0`: the first complete
> backend ran 23,120 cases: 23,080 passed, five failed, 34 skipped, one existing
> xfail; all 3,098 frozen inputs were unchanged. Two old-signature persistence
> fakes and three intentional readiness/harness-count updates are corrected;
> 200 affected tests pass. Serial full clients pass: HUD V2 1,889, mobile 185,
> legacy HUD 233. The original prepared H277 49-fault campaign has 48 initial
> detections plus one test gap; the accepted exact-fault public-route regression
> detects that gap, yielding 43 assertion and six behavior-exception detections.
> H011/H277 stay partial. The subsequent frozen backend milestone is verified in the exact full evidence above.
> See [prepared49 evidence](handoff/h277/prepared49-refresh-2026-10-04/root-integration.json)
> and [reconciliation plan](hermes/h011-frozen-milestone-reconciliation-2026-10-04.md).

> H011 owner effect increment, 2026-10-04, source `825533f4`: CLI/chat diff and
> selected/force restore now use the preappend owner path, durable exact intents,
> signed enforce-mode human tasks and real kernel/worker execution. Physical
> fences bind the accepted root, current bytes and durable session identity;
> complete file success then commits the current-last-user conversation rewind.
> Partial groups and persistence splits keep undo and conversation history.
> Approved index maintenance retains shared blobs. The final 93-module affected
> run passed 2,273 with 3 optional skips; whole-repository Ruff and agents/scripts
> Bandit passed. H011 stays partial: retention/size controls, complete payload
> cleanup, dedicated clients, Windows support and the frozen full milestone
> remain open. The 22-module image/code/binding collateral run passed 697 cases with
> 7 Docker-dependent skips; 151 route/status/doc gates pass. Other stale
> evidence receives no automatic credit. See the
> [integration receipt](hermes/evidence/h011-owner-effect-integration-2026-10-04.json).

> Local owner-denial/active-judge increment2026-10-04: native Telegram `/deny`
> now settles owner-once waits with the original bounded human reason, protected
> by a denial-specific MAC. Accepted execution authority stays unchanged. The
> explicitly configured compatible approval judge can recover one typed
> temperature rejection with the exact generation cap and current request guards;
> early hook refusal also closes the owned client. The35-module common regression
> passed1,003 cases,zero failures/errors/skips. Actual backend collection is22,699;
> frontend1,889/mobile185 remain historical snapshots. H277/H487 remain partial;
> the clean frozen full milestone and wider functional scope remain open. See
> [owner-denial evidence](hermes/evidence/h487-native-owner-denial-progress-2026-10-04.json)
> and [active-judge evidence](hermes/evidence/h277-active-judge-recovery-progress-2026-10-04.json).

> Local provider/terminal/denial increment2026-10-04: explicit DeepInfra main text,
> tools and native SSE are integrated under canonical current route guards. Human-
> approved manual Docker tasks now cross kernel/current receipt physical checks.
> Local auxiliary errors recover explicit unsupported-field wording without
> treating value complaints as field-removal authority. Exact delivered-card
> Telegram `/deny [reason]` settles reusable-consent waits outside the occupied
> originating chat lane; owner-once reasons remain the next separate unit.
> The189-module affected run passed5,135 cases,with7 ordinary skips and zero
> failures/errors;15 static route/doc gates and50 binding checks pass. Actual
> backend collection is22,632. Prior full22,465 is an earlier snapshot; the next
> frozen full milestone is pending. H277/H487 remain partial. See the
> [affected regression receipt](hermes/evidence/h277-h487-provider-terminal-denial-regression-2026-10-04.json).

> Local auxiliary/owner-once increment2026-10-04: supported guarded local tasks
> recover a typed unsupported output cap once per operation; no cross-call cap
> memory, no post-frame stream replay and no reset of compaction idle deadlines.
> Delivered terminal owner-once waits distinguish expiry, withdrawal, real owner
> denial and approved-but-held handoff. Exact durable denial survives delayed
> callback publication; observations never grant execution.
> The168-module common regression passed4,303 cases. After the Bandit assert
> correction,92 affected cases passed; final Bandit/Ruff pass. Backend collection
> is22,465; the frozen full completed with22,430 passes,34 ordinary
> skips,one existing xfail,zero failures/errors and3,020 unchanged inputs.
> H277/H487 remain partial. See the [full receipt](hermes/evidence/h487-auxiliary-outcomes-full-2026-10-04.json).
> See [auxiliary evidence](hermes/evidence/h277-auxiliary-output-cap-progress-2026-10-04.json)
> and [owner-once evidence](hermes/evidence/h487-owner-once-outcomes-progress-2026-10-04.json).

> OpenRouter native-video increment 2026-10-04: explicit primary, guarded vision
> inheritance/model override and fixed-slot fallback now use the signed video
> ToolRPC. Full video bytes, scoped keys and the approved provider privacy block
> are verified offline; changes before send or disclosure refuse.597 affected
> cases pass. The frozen22,418-case backend completed:22,383 passed,34 ordinary
> skips,one existing expected failure,zero failures/errors;3,008 inputs unchanged.
> See the [full receipt](hermes/evidence/h277-openrouter-video-full-2026-10-04.json).
> H277 remains partial. See the [integration plan](hermes/h277-openrouter-video-plan-2026-10-04.md).

> Local progress 2026-10-04: exact reusable inline choices now wake native waits
> across approval surfaces. Timeout, withdrawal and denial remain distinct;
> matching decisions observed after the wait ends cannot revive execution.
> Signed Smart promotion audits now identify the actual committed judge model.
> The integrated H277/H485/H487 regression passes 2,989 cases across 134 modules;
> the frozen backend run finished with 22,360 passes, 34 ordinary skips, one
> existing expected failure and zero failures/errors. H487 and H277 remain partial.
> See [full backend evidence](hermes/evidence/h487-h277-inline-full-2026-10-04.json),
> [inline outcomes](hermes/evidence/h487-inline-outcomes-progress-2026-10-04.json)
> and [promotion audit](hermes/evidence/h277-smart-promotion-audit-progress-2026-10-04.json).

> Local milestone 2026-09-27: H487 reasons/expiry/owner-registration grouping and H513
> routed provider consent are integrated and verified. Backend 18,765 passed/35 skipped;
> frontend 1,802 passed; legacy HUD 233 passed. Both rows remain partial. See
> [exact evidence](hermes/evidence/h487-h513-local-integration-2026-09-27.json) and
> [chat-outcome slice](hermes/h487-chat-outcomes-plan.md). The subsequent
> chat-outcome implementation passed 776 combined focused tests; that newer snapshot
> has [separate evidence](hermes/evidence/h487-chat-outcomes-2026-09-27.json).
> The following [auxiliary request policy](hermes/h513-auxiliary-policy-plan.md)
> milestone passed 18,838 backend tests with 35 skips and zero failures; see
> [its exact snapshot](hermes/evidence/chat-outcomes-auxiliary-integration-2026-09-27.json).
> The following separate approval-judge consent/wire-identity milestone passed
> 18,919 backend tests with 35 skips, and 1,804 frontend tests. Typecheck/build
> and scoped security checks passed. The first full run and test-fixture correction
> are preserved in [its evidence](hermes/evidence/h513-judge-integration-2026-09-27.json).
> The following composer-vision/local-embedding milestone passed 18,978 backend
> tests with 35 skips and 1,806 frontend tests; typecheck/build and scoped security
> checks passed. Its initial six recall-cache failures and corrections remain in
> [the exact snapshot](hermes/evidence/h513-vision-embedding-integration-2026-09-27.json).
> The following persisted task-expiry milestone passed 19,054 backend tests with
> 35 skips and 1,809 frontend tests; typecheck/build and scoped scans passed.
> Initial binding-inventory drift and a Piper timeout test readiness race were
> corrected; both runs remain in [its evidence](hermes/evidence/h487-task-expiry-integration-2026-09-27.json).
> The following composer/judge direct-transport milestone passed 19,088 backend
> tests with 35 skips and scoped scans. Its unchanged frontend retains the previous
> snapshot; see [transport evidence](hermes/evidence/h513-direct-transport-integration-2026-09-27.json).
> The following independent interactive-vision milestone passed 19,122 backend
> tests with 35 skips, and 1,815 frontend tests. Typecheck/build and scoped scans
> passed; the initially stale shared H598 evidence was reviewed and refreshed.
> See [interactive vision evidence](hermes/evidence/h513-interactive-vision-integration-2026-09-27.json).
> The following unattended Telegram-image milestone passed 19,156 backend
> tests with 35 skips and 1,819 frontend tests. Typecheck/build and scoped scans
> passed; separate role consent and native dispatch are covered by
> [media-reader evidence](hermes/evidence/h513-media-reader-integration-2026-09-27.json).
> The camera milestone passed 19,194 backend tests/35 skips and 1,822 frontend
> tests, with typecheck/build/scoped scans green. H513 is now code-equivalent
> against its frozen contract; H487 remains partial. See
> [camera evidence](hermes/evidence/h513-camera-integration-2026-09-27.json) and
> [acceptance review and separate follow-ups](hermes/h513-code-equivalence-review.md).
> The generic model-grouping milestone passed 19,226 backend tests/35 skips;
> 101 integration regressions passed again after an explicit fail-closed metadata
> fallback replaced a silent exception. Scoped scans passed; unchanged frontend
> retains the preceding 1,822-test snapshot. See
> [model grouping evidence](hermes/evidence/h487-model-grouping-2026-09-27.json).
> H487 remains partial: grouped notifications do not create standing grants.
> The bounded human-wait milestone passed 19,285 backend tests/35 skips, with
> scoped scans and Graft green. Company Mode subtracts a proven, capped approval
> wait, preserves the first decision cutoff and applies atomic budget updates.
> The unchanged frontend retains its 1,822-test snapshot. See
> [human-wait evidence](hermes/evidence/h487-human-wait-2026-09-27.json).
> H487 remains partial for reusable consent and other recorded follow-ups.
> The H517 local-provider milestone passed 19,363 backend tests/35 skips and
> 1,829 frontend tests, with typecheck/build/scoped scans green. Configured local
> images APIs now use the real approved worker/artifact/gallery path; directory
> durability failures refuse dispatch. H518/H523 current-source reviews restore
> their frozen gallery/delivery equivalence. H517 remains partial and H516 remains
> missing; see [exact results and corrections](hermes/evidence/h517-local-providers-2026-09-27.json)
> and [review](hermes/h517-local-provider-review.md).
> No publication or live-provider/device acceptance.

**Directiva owner-ului, 9 septembrie 2026:** progresul se raportează la cele
**697 de capabilități din inventar**, nu la numărul PR-urilor sau al bifelor HA.
Acesta este sprintul curent. [Deschide statusul și procentele](../HERMES_STATUS.md).

## Ce înseamnă terminat

Un rând este echivalent când cerința acceptată are implementare completă în Nerva,
inclusiv intrarea utilizabilă și limitele de autoritate necesare. O clasă, un adaptor,
un manifest, o rută fără client sau o demonstrație cu date fictive nu închid singure
rândul. Adaptarea la arhitectura Nerva este permisă; eliminarea unei cerințe doar
pentru a crește procentul nu este. Dacă rândul cere și generare și editare de imagini,
generarea singură îl lasă parțial.

Toate cele 697 de identități rămân fixe. **Directiva din 27 septembrie 2026**
readmite cele 107 decizii istorice `skip`: ținta acceptată cuprinde acum toate
cele 697 de rânduri. Migrarea explicită este în schema 2 a evaluării, prin
`scope_reopenings`, cu ID, hash-ul rândului, dată și motiv; inventarul original
rămâne neschimbat. Readmiterea înseamnă «de evaluat», nu «implementat».
[Planul și verificarea migrării](hermes/scope-reopening-plan-2026-09-27.md).
Adăugirile din versiuni Hermes mai noi cer separat o migrare a inventarului.
Niciun rând parțial nu primește automat 50% credit. Cifrele cu numitorul 590
din însemnările datate de mai jos descriu obiectivul istoric.

Statusul de pornire combină două clase de dovezi, afișate separat: auditul existent
din 7 septembrie și reevaluarea actuală a livrărilor recente. Nu pretinde că toate
cele 697 au fost reauditate acum. `keep` nu închide un rând cu stare inițială
`partial`; `update` nu devine terminat doar fiindcă descrierea veche spunea
`superior` sau `parity`. Exemplu: infrastructura de memorie poate fi superioară,
iar exploratorul cerut în același rând să fie încă incomplet.

**Verdict de cod și probă pe serviciul real sunt lucruri distincte.** ComfyUI,
Slack, GPU, memorie personală, aplicația nativă și furnizorii cloud au propriile
probe. Procentul de aici nu este un procent de pregătire pentru lansare. Un
backend configurat, un test simulat sau un build reușit nu afirmă proba live.

## Livrările reunite în acest PR de sprint

Codul de mai jos era deja integrat în GitHub, pe `main`. Acest PR îl reunește în
evidența sprintului și adaugă măsurarea progresului; nu îl introduce a doua oară.
Punctul de plecare este `efc87a20634d33f2d7950b762d90854812c0a841`.

| Livrare | GitHub | Ce dovedește / ce rămâne |
|---|---|---|
| Fundația absorbției: CLI, joburi, unelte, profiluri, canale, MCP | [#1042](https://github.com/andrei649/jarvis-hub/pull/1042) | Mai multe mecanisme livrate; rândurile largi din inventar nu se închid în bloc. |
| Corecțiile găsite de probele din afara calculatorului owner-ului | [#1044](https://github.com/andrei649/jarvis-hub/pull/1044) | Corecții și dovezi delimitate; nu toate probele owner-host. |
| Catalogul comenzilor în HUD | [#1057](https://github.com/andrei649/jarvis-hub/pull/1057) | Comenzile înregistrate sunt vizibile; nu întregul catalog Hermes. |
| `nerva send` | [#1059](https://github.com/andrei649/jarvis-hub/pull/1059) | Răspunsuri propuse către threaduri cunoscute; nu send arbitrar către orice destinație. |
| Răspunsuri Slack/Discord prin inbox și aprobări | [#1060](https://github.com/andrei649/jarvis-hub/pull/1060) | Mesaje complete aprobate; streamingul rămâne deschis. |
| Răspunsul Ollama gol când bugetul se consumă pe raționament | [#1061](https://github.com/andrei649/jarvis-hub/pull/1061) | Refuz/degradare explicită și regresii pe calea fără streaming. |
| Recepție Slack Socket Mode | [#1062](https://github.com/andrei649/jarvis-hub/pull/1062) | Integrare SDK → pairing → inbox; fără probă de livrare pe un workspace real. |
| Probă raw-stream Ollama real | [#1063](https://github.com/andrei649/jarvis-hub/pull/1063) | Ollama real și răspuns degradat corect; nu toate probele P26. |
| Backend local de imagini cu aprobare durabilă | [#1064](https://github.com/andrei649/jarvis-hub/pull/1064) | Flux ComfyUI fix; fără editare, upscaling sau probă pe GPU. |
| Manifest, validare și inspecție extensii | [#1065](https://github.com/andrei649/jarvis-hub/pull/1065) | S1; execuția izolată S2 și evenimentele S3 nu sunt implementate. |
| Interfață pentru propunerea și citirea imaginilor | [#1066](https://github.com/andrei649/jarvis-hub/pull/1066) | Preview/download autentificat, reluare prin citire; nu galerie completă/native parity. |
| Legarea imaginilor la bridge-ul real de aprobare | [#1067](https://github.com/andrei649/jarvis-hub/pull/1067) | Compoziție în `off` și `enforce`; `hold` refuză intenționat. |
| Memorie navigabilă, inspirată de Darwin | [#1068](https://github.com/andrei649/jarvis-hub/pull/1068) | Entități și vecini reali, mostre doar în Demo. Nu adaugă un rând nou la numitorul Hermes și nu închide timeline/edit/share. |
| Editarea unui job deja armat (H146/H449) | [#1070](https://github.com/andrei649/jarvis-hub/pull/1070) | Nume, program și acțiune se schimbă fără a pierde istoricul; rândurile rămân parțiale (builder de program, ținte per job, galeria de blueprinturi). |
| Trimitere către o destinație configurată (H018/H480) | [#1071](https://github.com/andrei649/jarvis-hub/pull/1071) | Destinații numite, fără thread inbound; nu send arbitrar. |
| Editarea unei imagini generate de hub (H515/H598) | [#1072](https://github.com/andrei649/jarvis-hub/pull/1072) | Referință opacă + `strength`, niciodată o cale; fără upscaling și fără probă pe GPU. |
| Extensii S2 — suprafața declarată devine apelabilă (H566/H570/H615/H637) | [#1073](https://github.com/andrei649/jarvis-hub/pull/1073) | Consimțământ pe amprenta suprafeței, înregistrare dovedită în sandbox; izolarea rămâne a profilului de achiziție, nedovedită aici. |
| Extensii S3 — patru evenimente de ciclu de viață, doar observate (H567/H622) | [#1074](https://github.com/andrei649/jarvis-hub/pull/1074) | Nimic nu se întoarce dintr-un observator; hook-urile care blochează cer o decizie de kernel a owner-ului (`hook.exec`). |
| K0 — o rulare de sandbox își poartă autoritatea (H305/H595/H287) | [#1075](https://github.com/andrei649/jarvis-hub/pull/1075) | Identitate, ofertă și durată rezolvate de gazdă înainte de orice apel; K1–K3 rămân. |
| K1 — `execute_code` pe suprafața de unelte (H305/H595) | [#1076](https://github.com/andrei649/jarvis-hub/pull/1076) | Implicit oprit; reach-ul scriptului este exact oferta turei, iar fără backend izolat refuză. K2/K3 și spill-ul stdout rămân. |
| K2 — interpreter rezident pe sesiune (H660/H305/H595/H287) | [#1077](https://github.com/andrei649/jarvis-hub/pull/1077) | Starea persistă între celule, permisiunea nu: fiecare celulă releagă autoritatea K0, trece prin Action Kernel, primește propria cutie poștală și recitește ESTOP. Kernelul remote și K3 rămân; containerul nu e probat aici. |
| K3 — fereastra owner-ului peste propriul kernel (H660) | [#1078](https://github.com/andrei649/jarvis-hub/pull/1078) | Niciuna dintre cele două rute nu acceptă id de sesiune, principal sau token: cheia vine din autoritatea K0 a cererii, deci „altă sesiune nu poate inspecta sau reseta pe asta” e o proprietate a formei, nu o verificare care se poate uita. H660 rămâne parțial — varianta remote și proba pe un daemon Docker real. |
| H298 — un rezultat prea mare e scris pe disc, nu aruncat | [#1079](https://github.com/andrei649/jarvis-hub/pull/1079) | Cele cinci trepte ale pragului, preview mărginit cu calea fișierului în subsol, bugete scalate la fereastra reală a modelului (15 % / 30 %, praguri 8 KB / 16 KB) și retenție la fiecare scriere. Cele trei limite de output stau acum într-un singur modul și cele două limite de formă chiar se aplică. **H298 devine `equivalent`.** Spill-ul stdout-ului din `execute_code` (clauza H305/H595) NU e închis: stdout-ul e tăiat înainte de construirea rezultatului. |
| H305/H595 — stdout-ul unei rulări `execute_code` e păstrat, nu tăiat | [#1080](https://github.com/andrei649/jarvis-hub/pull/1080) | Fluxul e scurs pe disc pe drum (`ToolResultStore.open_stream` + `read_capped_stream(sink=…)`), nu copiat după ce cititorul mărginit i-a aruncat mijlocul; memoria gazdei rămâne mărginită. Închis pe calea K1 (implicită); pe calea K2 worker-ul taie în container, deci rămâne deschis și cere un protocol pe cadre. Tăierea celulei K2 nu mai e tăcută: cap+coadă cu notiță numărată în loc de doar coadă. **H305/H595/H660 rămân `partial`.** |
| H363 — caching de prompt pe Anthropic, și un contor care aude providerul | [#1081](https://github.com/andrei649/jarvis-hub/pull/1081) | Un breakpoint efemer pe blocul de sistem și unul pe ultima unealtă (marca acoperă tot ce e înaintea ei); `ToolTurn.usage` aduce contoarele providerului, `usage_sink` le însumează prin buclă până în contorul de cost, care preferă cifra raportată și marchează `usage_source`. Tariful `cached` din tabelul de prețuri era până acum necâștigabil. **H363: `missing` → `partial`** — rămâne `supports_prompt_cache_key` pe wire-urile compatibile OpenAI. |
| H364 — o scară de efort, tăiată la ce acceptă fiecare wire | [#1082](https://github.com/andrei649/jarvis-hub/pull/1082) | Scară unică de 8 trepte (none…ultra) cu clamp la treapta **mai slabă** cea mai apropiată; când wire-ul n-are nimic mai slab, răspunsul e podeaua vocabularului, nu tăcerea — tăcerea ar preda cererea default-ului vânzătorului (`high`). Tabelul per familie decide și ce se **scoate**: parametrii de sampling sunt respinși pe generația 4.7+, iar `anthropic.py` trimitea `temperature` pe fiecare cerere, deci orice rută către Opus 5 / Opus 4.8 / Sonnet 5 / Fable 5 era un 400 viu. De aceea potrivirea rulează pe fiecare cerere, nu doar când se cere efort. Model necunoscut → cererea de dinainte, neatinsă. **H364: `missing` → `partial`** — un singur vânzător din ~18, fără wire Grok și fără Gemini/OpenAI-compatibil. |

| H679 — un vocabular de efort per model, cu un singur clamp canonic | [#1083](https://github.com/andrei649/jarvis-hub/pull/1083) | `ProviderProfile.supported_reasoning_efforts(model)` răspunde **tri-state**: `None` = nedeclarat (transportul își ține default-urile), `()` = modelul nu acceptă nicio treaptă și câmpul se omite, tuplu nevid = vocabular în care se face clamp. Colapsul celor două era viu: toate profilele non-Anthropic purtau `()`, adică „respinge", când adevărul era „nedeclarat". Cache-ul se citește pe calea fierbinte și nu blochează — un model nedeclarat răspunde `None` imediat, nu așteaptă un catalog. Hook-ul e purtător de sarcină, nu interfață: `apply_anthropic` cere vocabularul registrului, deci o declarație schimbă corpul cererii fără release. Clamp-ul e cel canonic, cu test de monotonie pe toată scara (bug-ul Nebius e tăcut și greșit în direcția scumpă). **H679: `missing` → `partial`** — jumătatea de scriere n-are încă producător viu, deci singurul vocabular sincron rămâne Anthropic. |

| H673 — presiunea de context se măsoară din cifra providerului | [#1084](https://github.com/andrei649/jarvis-hub/pull/1084) | `UsageAnchor` poartă numărul **raportat** pentru ultima cerere (prompt de sistem + scheme de unelte + istoric) și câte ture acoperă; `compact()` estimează doar ce s-a adăugat de atunci, deci fereastra de eroare scade de la toată conversația la o singură tură și se recalibrează la fiecare răspuns. Ancora acoperă și ce transcriptul nu conține deloc — de aceea estimarea singură subevaluează cererea cu tot ce nu e conversație: zece ture scurte dau `none` pe 32k, în timp ce cererea reală de 28k trece pragul dur. Fără ancoră (orice backend local, prima tură) rezultatul e identic cu cel de dinainte. Podea la estimarea simplă: o ancoră poate compacta mai devreme, niciodată mai târziu. Capcana reală, prinsă și testată: ancora se **înlocuiește**, nu se acumulează — o buclă de unelte retrimite tot prefixul la fiecare iterație, iar suma ar raporta de câteva ori contextul real. **H673: `missing` → `partial`** — clampul pe `num_ctx`-ul Ollama nu e livrat: `num_ctx` nu există nicăieri în cod. |

| H048 — unde se duce bugetul de prompt, înainte să înceapă conversația | [#1085](https://github.com/andrei649/jarvis-hub/pull/1085) | `nerva prompt-size` sparge costul fix per apel pe componente, cel mai mare primul, **offline** — fără hub, fără backend, fără nicio cerere. Uneltele sunt costate ca JSON-ul care chiar traversează sârma, nu ca numele lor: un `input_schema` stufos poate cântări cât o persoană întreagă. Numărul scos în față e **podeaua per apel**, nu suma: prima versiune aduna toate cele 18 persoane și anunța 71,8 % dintr-o fereastră de 32k, când o cerere reală trimite una singură și plătește ~6,5 %. Un număr greșit e mai rău decât niciun număr, așa că podeaua per apel e ce se citește primul și un test o fixează. Fără agent numit se ia persoana cea mai grea — cazul realist cel mai prost, nu unul măgulitor. **H048: `missing` → `partial`** — tierele de prompt și profilul de utilizator nu există ca blocuri separate în Nerva, iar schemele de unelte apar doar când i se dau (verbul nu bootează un registru, și **spune** când lipsesc în loc să raporteze zero). |

| H671 — o conversație de lungă durată știe ce zi e acum | [#1086](https://github.com/andrei649/jarvis-hub/pull/1086) | Promptul de sistem poartă ceasul conversației: ziua nașterii, plus — **doar** când ziua rebuild-ului diferă — „Today's date … trust this over the start date". Proprietatea load-bearing: o sesiune din aceeași zi randează o singură linie, deci prefixul cacheabil de la H363 rămâne stabil; linia de refresh apare abia la granița de zi, unde cache-ul oricum se invalidează. Data se scrie pe litere (09/11 sunt două zile diferite), iar zona duce întotdeauna offsetul (`EST` e două offseturi). Ziua de naștere e rezolvată prin id-ul sesiunii, semănată o dată și niciodată reîmprospătată — recalcularea la rebuild ar reseta tăcut ziua de naștere a unei sesiuni perpetue la azi. **H671: `missing` → `partial`** — ceasul e montat pe calea orchestratorului, nu pe `Agent.process`; ziua de naștere e în memorie per proces, nu citită din `sessions.started_at`, deci un restart o resetează (`parse_started_at` e jumătatea de citire, încă fără apelant). |

Cele opt PR-uri #1061–#1068 raportate la încheierea lucrului sunt toate integrate, la
fel și livrările #1070–#1085 din sprintul curent; #1086 este în lucru.
Intrările anterioare arată dependențele și livrările conexe deja existente; numărul
lor nu este folosit în calculul progresului. SHA-urile, rezultatele verificărilor
și detaliile de implementare se găsesc în fiecare PR.

Sunt incluse și investigațiile rămase locale până acum:

- [Auditul K0/K1 și contractul de autoritate lipsă](plans/2026-09-09-hermes-execute-code.md),
  [proba sintetică](plans/2026-09-09-hermes-execute-code-probe.py) și
  [rezultatul capturat](plans/2026-09-09-hermes-execute-code-evidence.json).
- [Planul de continuare K0–K3, S1–S3 și desktop](plans/2026-09-09-hermes-remaining-delivery.md).

Acestea sunt capturi datate ale unei investigații. Nu afirmă că izolarea live sau
contractul K0 sunt implementate și nu autorizează modificări printr-un snapshot vechi.

## Automatizări — increment verificat la 15 septembrie

H453 rămâne parțial. Scripturile aprobate pot opri apelul la model și livrarea prin
`wakeAgent:false`, iar răspunsurile modelului pot opri notificarea prin convențiile
`[SILENT]`. Datele trunchiate sau JSON invalid nu declanșează suprimarea; istoricul
înregistrează motivul fără a consuma bugetul de notificare. Sunt 31 de cazuri noi
și 316 verificări țintite, cu acoperire integrală a ramurilor noului helper.
Monitorizarea prin hash și diff pentru scripturi/URL-uri rămâne deschisă.
[Contract și limite](automations-scripts.md#wake-and-silence-gates).

Monitorizarea scripturilor este acum verificată separat: hash pe întregul stdout,
capturi complete cu secrete mascate, suprimare fără schimbări și diff la schimbare.
Baseline-ul se persistă înainte de model; generația configurației protejează
înlocuirile și livrările întârziate. 26 de teste noi, 364 țintite trecute și 95%
acoperire a ramurilor pentru modulele noi. Capturile sunt limitate la UTF-8 complet
în plafonul terminalului; monitorizarea URL rămâne deschisă.
[Contract și limite](automations-scripts.md#bounded-script-monitors).

## Context local — actualizare verificată la 15 septembrie

Notele istorice H671/H673 de mai sus descriu golurile de la acele PR-uri. Între timp,
nașterea conversației se recuperează din checkpoint și calea Agent primește ceasul;
limita Ollama `num_ctx`, plafonul de 85% și rezerva Gemini sunt implementate.
Identitatea pe rădăcina unei linii de sesiuni și refresh-ul strict la compactare
rămân deschise.

Acest increment transmite și contoarele Ollama/LM Studio din răspunsurile cu
apeluri de unelte: contorizarea însumează cererile, iar ancora de context reține
ultima cerere. Metadatele invalide nu pierd răspunsul. 38 de teste noi și 215
verificări țintite trecute; H673 rămâne parțial pentru restul traseelor/providerilor
și estimarea imaginilor. [Plan și probe](superpowers/plans/2026-09-15-local-usage.md).

## Preferințe vizuale — progres H135 la 15 septembrie

H135 trece din lipsă în parțial: browserul, modul ambient și interfața responsive
folosesc preferințe persistente în Settings DB. Jurnalul local păstrează modificări
offline între tab-uri, iar reviziile serverului refuză salvările vechi. Preferința
System păstrează setarea OS pentru mișcare redusă. 13 teste backend și 18 frontend
noi; 24 de probe în browser și suita frontend de 1.247 teste trecute.
Consumatorul din aplicația mobilă nativă și opțiunile de font rămân de implementat.
[Contract și verificări](../frontend/docs/h135-appearance-sync.md).

## Monitorizare URL — increment H453 la 15 septembrie

Monitorizarea URL folosește acum coada semnată și aprobarea fiecărui GET, inclusiv
aprobări noi pentru redirecționări. Captura finală este limitată la 256 KiB UTF-8
necomprimat, mascată înainte de stocare și procesată de mecanismul de baseline/diff.
35 de teste noi; 232 verificări țintite trecute și revizuire independentă fără
constatări. H453 rămâne parțial: nu acordă execuție nesupravegheată și nu acoperă
URL-uri private/cu credențiale/comprimate ori configurarea contextelor per job.
[Contract și limite](automations-scripts.md#url-monitors-with-approval-per-request).

## Ordinea sprintului

1. **Reevaluarea restului inventarului pe clustere**, începând cu cele mai vechi
   verdicte `keep` și cu rândurile largi. Fiecare decizie păstrează cerința originală,
   codul, testele și lipsurile. Un verdict vechi prea optimist poate fi retrogradat.
   Rândurile mici (`S`) sunt reevaluate integral din 2026-09-22; planul concret de
   închidere pentru fiecare, cu notele de coliziune dintre planuri, e în
   [coada de construcție](hermes/build-queue.md).
2. **Completări delimitate, cu circuit utilizabil:** editarea joburilor existente
   (H146/H449), trimiterea către destinații configurate (H018/H480), controalele
   imaginilor și galeria (H515/H518/H523/H598). Fiecare rând își păstrează toate
   cerințele acceptate; o subfuncție livrată nu închide întregul pachet.
3. **Extensii S2/S3:** dispatch izolat și evenimente, peste S1; H566/H570/H615/H637.
   Fără imports cu încredere totală, extensii UI sau raw-shell hooks introduse tacit.
4. **Execuție de cod:** K0–K3 sunt livrate — autoritatea rulării, `execute_code` pe
   suprafața de unelte, interpretorul rezident pe sesiune și controalele de operator
   peste el (toate implicit oprite). Rămân kernelul remote și proba pe un daemon Docker
   real. Scurgerea stdout-ului într-un fișier e livrată pe calea implicită (K1) și
   rămâne deschisă pe calea cu kernel de sesiune (K2), unde worker-ul taie în container
   și gazda nu vede niciodată fluxul întreg. H305/H595/H660 rămân parțiale.
5. **Desktop și canale:** overlay nativ H178 și streaming Slack/Discord H104/H683,
   cu autoritate și cicluri de viață explicite.

Aceste priorități nu înlocuiesc celelalte rânduri din cele 697. Nu există un termen
de finalizare dedus din procent: efortul fiecărui rând diferă considerabil.

## Cum se menține statusul

[assessment.json](hermes/assessment.json) păstrează numai reevaluările explicite,
legate prin ID și hash de inventarul original. Restul rândurilor au baza de audit
vizibilă. Fiecare rând aparține unui singur domeniu de funcționalitate din
[areas.json](hermes/areas.json) (decizia owner-ului din 2026-11-10, §3), iar fiecare
domeniu are o suită de acceptanță: fișiere sau noduri pytest.

**Dovezile nu mai sunt fixate prin hash (schema 3, 2026-11-10).** O evaluare reține
verdictul, rezumatul, restanța și căile fișierelor citate; citările `cale:linie` sunt
proză. Un merge care doar mută sau editează cod nu schimbă niciun rând și nu cere
nicio restampilare. Ce ține un rând `equivalent` onest este suita domeniului său:
CI citește rezultatul JUnit al rulării pytest normale (`verify --junit`, fără a rula
testele de două ori); dacă o intrare a suitei pică, dă eroare sau nu a rulat deloc,
rândurile echivalente ale domeniului apar ca `needs_review` (bază `suite_failed`) și
pasul CI pică numindu-le. Rândurile parțiale și lipsă nu sunt atinse. Vechile
hash-uri ale dovezilor sunt în istoricul git (ultima versiune: schema 2, commit-ul
dinaintea migrării); `hermes_restamp.py` a fost retras odată cu ele.

Pentru un rând reevaluat, citește cerința completă cu `show`, inspectează codul și
testele, apoi actualizează evaluarea direct în `assessment.json`. `equivalent` cere cod
și teste referențiate, zero lipsuri declarate și un domeniu cu suită; acestea sunt
condiții necesare, nu un înlocuitor al judecății tehnice. Când un rând devine
echivalent, adaugă în suita domeniului testul care dovedește comportamentul (ce poate
face owner-ul, ce nu poate face un atacator). Mutarea sau redenumirea unui fișier de
test citat de o suită face `check` să eșueze cu numele intrării: actualizează
`areas.json`, nu rândurile.

```text
python scripts/hermes_status.py summary --json
python scripts/hermes_status.py list --state partial --area media
python scripts/hermes_status.py show H515
python scripts/hermes_status.py write
python scripts/hermes_status.py check
python scripts/hermes_status.py verify --area mcp          # rulează local suita unui domeniu
python scripts/hermes_status.py verify --junit junit.xml   # citește o rulare existentă (CI)
```

Pagina principală și lista completă sunt generate împreună. Testele de integritate
verifică numitorul, excluderile, identitatea rândurilor, dovezile modificate și
sincronizarea documentelor. Fiecare implementare viitoare actualizează statusul
în același PR dacă schimbă un rând evaluat. BACKLOG rămâne sursa de prioritate.

2026-09-15 — H684 ([PR #1104](https://github.com/andrei649/jarvis-hub/pull/1104)): read-only owner/native diagnostics, bounded persistent outcomes and non-zero health exit codes. Real APScheduler, migration and failure/skip tests pass; diagnostic coverage is 97% including branches. Existing evidence hashes are refreshed only where they matched the inspected base; older stale evidence remains stale. H684 is partial: script/no_agent/workdir diagnostics and production-host proof remain open.

Independent review corrections for H684: actual owner JobRun results now preserve skipped/missed and failed outcomes; auto-paused, disabled and repeat-exhausted jobs retain diagnostic execution/delivery failures without requiring registrations. Six added regressions reproduced the failures before the localized repairs.

## 2026-09-15 — heartbeat resume (#1105)

Startup and resume share the same cron conversion, including numeric Sunday and named weekdays. Invalid weekdays fail without arming a job; named ranges no longer crash cadence estimation. Regression tests use actual APScheduler triggers. Evidence hashes are refreshed only for previously matching inspected sources; no parity status is promoted.

## 2026-09-15 — H660 real Docker and native CLI selection

The unchanged containment suite passed all seven tests on Linux and again from native macOS through a local Lima daemon. Two additional real-container checks verified current/explicit context precedence, absence of proxy credentials in container environment, frozen daemon identity after configuration changes, and cancellation/removal/reuse. The verified CLI fix has 67 focused tests and an independent read-only review. Runtime versions, image digest, integrity hashes and limits are recorded in [the dated evidence](hermes/evidence/2026-09-15-docker-containment.json). Containers were removed and the disposable VM stopped. H595/H660 remain partial for the named unsupported transports; these are actual containment observations, not production deployment proof.

## 2026-09-15 — H129 HUD URL routing

Existing modes and console panels now support bookmark/reload/history URLs and page titles through one routing subscription. Real lazy chunks expose loading/error recovery; selected console panels have stable IDs and focus. Independent review reproduced and cleared the historical overlay return-path defect, including nested visits and malformed/external history destinations. The initial full frontend suite passed 1,208 tests; seven added history regressions bring collection to 1,215. Desktop and Pixel 7 Chromium smoke passed with a local stubbed backend; rebuilt assets were byte-identical. H129 remains partial for absent multi-profile/plugin route integration. Evidence for unchanged panel behavior is refreshed only where its previous hashes matched the inspected base.

## 2026-09-15 — Governed scheduled Python scripts

H146/H449/H453/H684 gain bounded script/no_agent runtime support through the existing local terminal approval path. Exact source is frozen in argv for each firing; no standing grant is created. Results remain pending until the durable task completes, with atomic repeat reservations, crash recovery and bounded fair reconciliation. Empty observations skip the model; other model context is fenced and carries inbound provenance. Independent review and regressions cover deletion/e-stop during awaits, uncertain fan-out, retained pending history beyond 200 skipped runs, and origin restoration on error/cancellation.

285 focused tests pass, including a harmless real local transport test with an injected grant. The prior runtime snapshot measured 88.12% branch-inclusive coverage; the final delta adds empty-context regressions. The operator guide documents POSIX/local/source-size limits. Workdir/provider/tool context, wakeAgent/monitor/[SILENT] mechanisms and live production proof remain open. These rows stay partial; source hashes are refreshed only if their previous value matched the inspected base.

## 2026-09-15 — H004 shell command-tree completion

Fish completion is generated recursively from the live argparse tree, with exact command-path predicates and two-stage quoting of metadata. No hub or CLI execution occurs when a generated script is sourced or queried. Real isolated fish 4.9.3 verification covers all installed paths, nested parser extensions, partial prefixes, leaf behavior, repeated sourcing and malicious command names. Bash/zsh output is byte-identical; both existing shell syntax checks pass.

Independent review cleared the frozen command-tree contract. The integrated CLI/completion suite passes 56 tests, including seven new tests; H004 is equivalent with source-bound evidence. Option/value completion is outside this row, and saved scripts need regeneration after upgrades. Temporary fish/PCRE2 bottle provenance is recorded in the module plan; no product dependency or shell configuration changed.

## 2026-09-15 — H130 reverse-proxy prefix hosting

A trusted static JARVIS_ROOT_PATH configures the server bootstrap and frontend public URLs. The same relocatable build supports root or nested prefix hosting behind a stripping proxy, including lazy assets/fonts, API and streaming paths, route history, PWA/offline cache isolation and the linked map/mission-control surfaces. Forwarded-prefix headers cannot select the mount. Native policy remains unchanged; native deployment uses the default empty root and legacy /v1 is not claimed prefix-aware.

The final full frontend suite passes 1,229 tests; 146 affected backend tests and 18 browser checks pass. Actual-app proxy acceptance uses isolated data with lifespan/providers disabled, plus fixture streams; an actual schedule-parse POST checks missing-token401 and valid-token200. Independent review caught and cleared console-toggle/World-Escape defects and /v2-/api-named prefix collisions. H130 is equivalent for the frozen SPA hosting contract; this is not production or live-provider evidence. Existing evidence hashes are refreshed only when they matched the inspected base.

### 2026-09-15 — H139 shared composer images

Authenticated transient vision turns support choose/paste/drop and explicit destination consent. Raster validation, one configuration snapshot, cross-process revision binding and cancellation were independently reviewed. Source tests: 27 new backend and 10 frontend cases; 1,257 frontend tests and six browser checks passed. The integration adds exactly two user-guarded routes (500 total), regenerates their OpenAPI types and preserves ordinary text chat. H139 remains partial: persisted artifacts, native agent image context/mobile and learn seeding remain open. See [the bounded contract](../frontend/docs/h139-composer-images.md).

### 2026-09-15 — H518 retained gallery pagination

A reproduced 220-record fixture exposed the old newest-200 search ceiling. Timestamp/key cursors now advance through at most 200 scanned candidates per request, including zero-match pages. Authenticated resolution and 200-file/128 MiB ZIP limits remain; selection is explicit and stale searches are cancelled. Independent review: 34 backend and nine gallery frontend tests pass, with two real-route browser cases. Native mobile and exact ingestion snapshots remain open. The existing catalog GET gains bounded limit/cursor parameters; route count remains 500. [Contract](../frontend/docs/h518-gallery-pagination.md).

### 2026-09-15 — H022 dependency vulnerability audit

The SBOM had been generated since H23.13 and checked against nothing. `nerva security audit` now enumerates the running interpreter's distributions and any named extension descriptor's exact Python pins, queries OSV.dev (`querybatch` in chunks of 1000, one detail fetch per unique advisory) through `PluginHTTPClient`, merges advisories that alias each other so a PYSEC mirror cannot fail a bar its rated GHSA twin clears, and ranks by stated severity. An unrated advisory fails every `--fail-on`; a database that could not be consulted is exit 5 and claims nothing. MCP — owner-configured stdio commands on Nerva — is listed as *not audited*, with that reason. Verified live against api.osv.dev with a scratch `requests==2.19.0` pin: 5 findings after merging 5 mirrors, exit 1; `--fail-on critical` exit 0; `--offline` exit 5 over 48 components. An independent adversarial review (no shared context) found nine defects; all were fixed in the same PR: the false MCP reason, a crash on undecodable distribution metadata (now skipped and named; an audit that cannot complete is exit 5, never a traceback's 1), raw advisory text on the terminal (now control-stripped), ignored `querybatch` pagination (pages followed; still open after 20 → `unavailable`), a fix version that could be a downgrade (now the range containing the installed version), duplicated alias spellings, a hardcoded header and a false `rg` claim in the docstring. Partial: MCP commands are not resolved to packages, the acquired extension catalog is hub-side and not read offline, there is no bare `nerva security` default or `--skip-*`, CVSS vectors are not scored, `--fail-on low` is deliberately stricter than Hermes's `critical`, there is no operator proxy setting, the egress ledger does not persist from the CLI process, and Hermes's 0/1/2 exit ladder is adapted to Nerva's 0/1/2/5. Evidence re-pins in the same review: H004, H146, H364, H449, H671, H684 cite `agents/cli/nerva.py` / `tests/test_nerva_cli.py`, which this row extends additively (no existing verb touched); their hashes were re-pinned after the cited tests passed (895 passed, 3 skipped — the skips are H004's real-`fish` tests, `fish` not being installed here). H004's surface did change in one respect: `nerva completion` now also emits `security`/`audit`.

### 2026-09-16 — H480 send from a script: body, subject, exit ladder

Hermes's `send` resolves its body from the argument, a file or piped stdin, prepends a subject, and exits 0/1/2; ours took one argument and stopped there. `nerva send` now reads the MESSAGE argument, else `-f PATH` (`-` is stdin), else piped stdin — and never a terminal, with or without `-f -`, so a script that forgot the body gets a usage error, not a hang; a closed stdin (cron, `<&-`) is a usage error too, not a traceback; only the bound plus one character is ever read, so a runaway file is refused without being loaded; a UTF-8 BOM is dropped. `-s LINE` is one *printable* line (`str.isprintable`: every control character and Unicode line separator refused, not just LF/CR): ntfy gets it as its native title — printable ASCII of at most 120 characters, refused with the reason rather than letting the adapter silently strip and cut it — every other channel gets Hermes's shape (subject, blank line, message), and a thread reply gets the same first line client-side. `-q` prints nothing on success; `--list CHANNEL` filters the targets: a name that can never be a direct-send channel is a usage error decided offline (the existing pin that `--list hello` never reaches the hub holds), and a channel an older hub does not list is exit 1 naming what it lists; a blank MESSAGE argument is no message and falls through to `--file`/stdin. The exit ladder is in `--help`: 0 sent · 1 not delivered · 2 usage · 3 no hub · 4 not authorised. A binary `--file` is refused with the attachment guidance and its bytes are never reflected; the 4,000-character bound is the seam's own `carried_length` — the subject counts where it becomes the first line, not for ntfy — and the CLI enforces that same rule before any request leaves the machine. Hub-supplied and shell-typed strings are cleaned of control characters before the terminal, as `nerva security audit` does. `POST /api/channels/send` gains an optional `subject` (one line, ≤200) and `send_to_target` applies the bound to what is actually delivered. The real `ChannelManager` probed to admit the ntfy `title` kwarg. An independent adversarial review found fifteen items — two majors (the slice had broken two pre-existing pins in `tests/test_nerva_send.py`: a blank argument and `--list hello` must never reach the hub) and thirteen smaller ones (`-f -` read a terminal; closed stdin crashed; ntfy titles were silently mangled by the adapter; the CLI bound was stricter than the hub's for ntfy; `\x0b`/U+2028/ESC passed the "one line" check; BOM; whole-file read before the bound; raw echoes; `schema.gen.ts` not regenerated; a wrong "21 rows" count; overstated red-proof claims) — every one fixed in the same PR, each with a test. Partial: `MEDIA:<path>` attachments (a route that reads local paths is file egress and belongs behind the kernel with a confined source directory), no-gateway operation (the hub is where the IntentLog and rate limit live — a documented divergence), no chunking past 4,000, Slack/Discord reply-only (H018), `JobRunner._send` left to the jobs lane. Evidence re-pins in the same review: H480 (full re-evaluation, five files) and H018 (same send surface, summary extended) come out of "De reverificat"; H004, H022, H146, H364, H449, H671, H684 cite `agents/cli/nerva.py` / `tests/test_nerva_cli.py`, which this slice changes only inside the `send` verb plus one additive `Context.inp` field — their cited test files were run in full before re-pinning. The 46 other rows that were already "De reverificat" at the base (48 minus H018 and H480) are untouched — an earlier draft of this note said 21, which was wrong; the reviewer counted. `tests/test_nerva_send.py` is now cited as evidence by H018 and H480.

### 2026-09-18 — H002 one scripted turn from a pipe

`nerva chat -z "prompt"` is the primitive that makes the agent scriptable: one turn in, the final assistant text out on stdout and nothing else, an exit code a cron entry or a CI step can branch on. Whole escape sequences and C0/C1 control bytes are stripped from the answer (newlines and tabs are content and stay); every other word goes to stderr. The prompt resolves the way `nerva send`'s body does — the argument, else `-f PATH` where `-` is stdin, else piped stdin — and a terminal is never read, so a script that forgot the prompt gets a usage error instead of a hang. A prompt over the hub's own 4,096-character `ChatRequest` bound is refused before the request, not after it as an HTTP 422 a caller would read as a failed turn. The ladder is in `--help`: 0 answered · 1 the turn did not complete · 2 usage · 3 no hub · 4 not authorised · 130 interrupted. Ctrl-C already exited 130, but through an uncaught traceback that in a pipeline is indistinguishable from a crash and can spill a partial answer; it is now one stderr line and an empty stdout.

The row's governance clause is the reason this is not a straight copy. Hermes sets `HERMES_YOLO_MODE=1` and `HERMES_ACCEPT_HOOKS=1` inside `-z` because "no user is watching". Nerva does the opposite and there is no flag that changes it: a turn that queues an action stays queued, the verb exits 1 naming the pending id with `nerva approvals` as the next step, and nothing in the one-shot path can approve or execute the queued item — a test asserts that no decision call reaches the hub. The pending list decides that verdict wherever the hub reports one — but it does not report one yet on this base, and an independent adversarial review found that the fallback was broken. See the correction below. The CLI keeps a stdlib-only copy of the hub's seven refusal replies (importing the orchestrator would pull the runtime into `nerva --help`); a drift test imports the real constants, so a renamed reply is a red test instead of `-z` silently exiting 0 on a refused turn.

`--usage-file PATH` writes `nerva.chat.usage.v1` atomically — tempfile plus `os.replace` — on every path, including the failures: answered, refused, queued for approval, usage error, no hub, not authorised. An unwritable path warns on stderr and does not change the verdict. **What it does not do is invent a number.** The hub cannot attribute one turn's cost today: `AgentConfig.model` defaults to `google/gemma-4-31b-a4b`, none of the 18 agents in `agents/_system/agents.yaml` declares a model, so `cost_tracker` meters every turn at the default price row and reports $0.00 — measured here as a 1M/500k-token turn costing `total_cost_usd 0.0` — while an id it does not know is priced from the `default` row with no `priced` flag, unlike `cost_estimator.estimate_cost`. `estimated_cost_usd`, the token counts, `api_calls`, `model` and `provider` are therefore `null` with `cost_basis: "unavailable"`, and a test pins that they never become zeros.

29 tests cover the verb; nine mutations of the shipped behaviour each turn at least one of them red. H002 is recorded **partial**, not equivalent: the pipe half is done, the spend half is a schema waiting for a meter that can attribute a turn. Also open: `POST /chat` returns no trace, invocation or session id (`session_id` is echoed only when the caller supplied one), `-z` does not silence hub-side logging, there is no `--output-format` beyond the existing `--json`, and a piped body is read whole up to the bound rather than streamed. Evidence re-pins in the same slice: nine rows cite `agents/cli/nerva.py` with a hash that still matched the inspected base (H004, H018, H022, H146, H364, H449, H480, H671, H684), and all nine were refreshed after the full suite ran green — but only **seven** of them return to «Evaluat pe cod». H146 and H449 stay «De reverificat» on a *different* citation, `frontend/src/api/schema.gen.ts`, which #1156 regenerated and this slice does not touch; refreshing that one here would be laundering a diff nobody re-read. Of the 30 rows citing the CLI file, the other 21 already carried a stale hash at the base and are untouched for the same reason. (Repo-wide «De reverificat» is 49 rows, not 21 — an earlier draft of this paragraph conflated the two numbers, and the reviewer caught it.) The headline is unchanged at 122/697 — this slice moves H002 from an inherited verdict to a reviewed one and adds no completion credit.

### 2026-09-18 — H002, after the adversarial review

Five independent reviewers, no shared context, one lens each, every finding then handed to a separate verifier whose default was to refute it. **38 findings survived verification, four of them major, and the first one broke the row's governance clause in a single line.**

**The verdict could not be an exact-string match.** `cmd_chat` decided whether a reply was an answer with `_NOT_AN_ANSWER.get(answer.strip())`. But the hub does not hand `/chat` the agent's reply verbatim: `agents/core/orchestrator.py:1676` sets `was_synthesized = len(responses) > 1 or "jarvis" not in responses`, so a turn the router sends to a single specialist — the ordinary path for a tool-using request — goes through `_synthesize`, which with no jarvis agent returns `"[athena]: {reply}"` and with one re-writes the whole text through a model. Reproduced here with the hub's own synthesiser: `nerva chat -z "delete the archive"` exited **0** and printed *"[athena]: I paused the tool loop because this action requires approval."* on stdout as if it were the answer. A cron entry doing `nerva chat -z … && deploy` would have read an undecided irreversible action as a completed turn — precisely the Hermes behaviour this row exists to invert. `--agent X` was never exposed, because that path returns the specialist's reply verbatim.

The fix is containment matching over the sanitised text, and it is honest about its ceiling: containment survives the deterministic `[agent]: …` wrapper, and nothing in a reply string survives an LLM re-write. **The verdict belonging in a reply's text at all is the actual defect**, which is why the hub reporting `pending_approvals` — the slice stacked directly on this one — is the real fix, and why the row's `remaining` now says so instead of claiming the pending list already decides. Sanitising also moved *before* the verdict: a reply of pure control bytes used to be "not empty" to the guard and an empty line on stdout, exit 0 over nothing.

**The table was missing five of the hub's own stop reasons** — `_DEADLINE_REPLY`, `_CONTEXT_REPLY`, `_WINDOW_REPLY`, `_REPEAT_REPLY`, `_FAILURE_REPLY` — so a tool loop that gave up part-way exited 0 with *"I stopped the tool loop because the same tool kept failing."* stored as the answer. A sixth is built with an f-string (`"…after N model turns…"`) and no table of exact strings can hold it, so the family is covered by a prefix rule as well. The drift test now imports all ten constants and asserts each is matched **both verbatim and wrapped**; the previous version only asserted they were keys, which is blind to the wrapper that caused the defect.

The rest, each with a test and each red-proofed: the receipt is written on the interrupt path too (`main()` catches `KeyboardInterrupt` outside `cmd_chat`, so the promise "written even when it fails" was false on the one rung this slice added); `_write_usage` unlinks its temp file when the write or the replace fails, instead of dropping one hidden report per run into the target's directory; it catches `ValueError`/`TypeError` as well as `OSError`, because `json.dump(..., ensure_ascii=False)` on a surrogate raises `UnicodeEncodeError` and used to crash the verb *after* the answer was already on stdout; `--usage-file ""` says so rather than vanishing; a non-`-z` receipt no longer reports `completed: true` beside a queued approval; a `pending_approvals` that is not a list is reported as unreadable instead of being exploded into one fabricated id per character; `-f /dev/tty` is refused rather than blocking forever, which the "a terminal is never read" rule had covered only for `-f -`; the OSC/DCS branch of the escape regex is bounded, so one stray `ESC ]` no longer swallows every character to the next BEL across newlines, and an unterminated sequence no longer leaks `0;rm -rf /` onto stdout as visible text; the answer survives a stdout that cannot encode it, instead of turning a completed turn into an uncaught exit 1; and `_read_body` applies its bound in characters, so a 3,000-character multi-byte body is no longer cut mid-character and misreported as "not UTF-8 text".

One test was replaced rather than kept: `test_the_usage_file_is_replaced_atomically` passed under a plain truncating write — both its assertions hold there — so it pinned "the file was overwritten", not atomicity. The new one kills the write half-way and asserts the **previous** report is still intact, which is the property that actually distinguishes the two implementations, and it goes red under `open(path, "w")`.

51 tests; 23 mutations of the shipped behaviour each turn at least one of them red. The headline is unchanged at 122/697.

### 2026-10-09 — H002 session receipts and thinking exhaustion

The earlier H002 entries describe their original snapshots. POST /chat now
returns its selected session ID, and the CLI receipt records that valid returned
value in session_id. The additive requested_session_id preserves the old caller
echo separately. Missing, malformed or absent responses leave the observed ID
null; vision turns never claim a chat session. Historical v1 receipts lacking
the new field remain caller-echo evidence, not confirmation of a selected session.
See the [current receipt contract](cli-chat-receipts.md) and
[local verification](project-cli-receipt-session-20261009.md).

The preceding [thinking-exhaustion fix](project-oneshot-thinking-exhausted-20261009.md)
also makes the exact no-visible-answer backend message fail one-shot execution.
H002 remains partial: rephrased outcomes and per-turn usage attribution are still
open. No earlier mutation count or full-suite result is relabeled as new evidence.

### 2026-09-18 — the cost meter tells a measurement from a guess

Not a Hermes row of its own, but the reason H002's spend report ships as a schema of nulls, so it is recorded here with the same evidence discipline. `cost_tracker` had two ways to be confidently wrong. The record site in `_record_interactions` passed the agent's **configured** model, and `AgentConfig.model` defaults to `google/gemma-4-31b-a4b` while not one of the 18 agents in `agents/_system/agents.yaml` sets `model` — so the first term of `configured or agent_route or "default"` was always truthy, the two fallbacks were unreachable, and a 1M/500k-token Claude turn metered at `total_cost_usd 0.0`. And `_price_for` ended in `return MODEL_PRICES["default"]`, so an id the table did not recognise was billed $3/$15 — a number an owner could not distinguish from a measurement, feeding the same `spend_today_usd()` that backs the daily-cap refusal.

The orchestrator now publishes `_last_models[agent_id]` — the id the router actually bound — on both the streaming path and the parallel fan-out, cleared per turn for the same reason the route and latency maps are, and left blank when `_timeout_inputs_for` could not get an answer from the router (substituting the configured model there would reintroduce the same bug). `_price_for` returns `None` for an unmatched id; `record()` counts that call's tokens and withholds its dollars; `get_summary()` reports `priced` per agent and `unpriced_calls` overall, mirroring the distinction `llm/cost_estimator.estimate_cost` already drew; `apm_summary()` carries the count through totals, per agent and per model, so the row that cannot be priced names the model to add. `record()`'s default argument is now `UNPRICED_MODEL` rather than `"default"`. `/api/analytics/model-tiers` gained an `unknown` bucket, because an unpriced turn falling through to `standard` claims a mid-priced cloud model nobody measured; the exact-key assertion in `tests/test_memory_endpoints.py` was updated with its reason, not loosened.

Seven behaviours were red-proofed by neutering each in turn and confirming a named test went red, then restoring the file byte-identically (md5 checked). Evidence re-pins: eight rows citing `agents/core/orchestrator.py` whose hashes still matched the inspected base (H146, H298, H363, H364, H449, H671, H673, H679) were re-pinned after the full suite ran green; H060, H061 and H398 were already stale at the base and are untouched. The headline is unchanged at 122/697 — this slice claims no row.

Still open on the same subject, and deliberately out of this slice: `/api/admin/stats` builds its records as `{'model': r.route_name or 'unknown'}` (`admin.py:573-579`), so cloud traffic there renders $0.00 through `estimate_cost` with the `priced` flag dropped; and the meter still bills a cached prefix at the uncached rate, over-billing the tokens DRA-24 exists to discount.

### 2026-09-18 — a turn can name the approvals it queued

The governance clause of H002 says a one-shot run must queue what the kernel would queue and exit non-zero **with the pending-approval id**. The id existed and was thrown away: the gated Tool-RPC path returns it beside `reason="approval_required"`, the tool loop turns that into one fixed sentence, and the turn returns a plain string. Every caller — `/chat`, the HUD's stream, `nerva chat -z` — was told an approval was due about something it could not show, poll or link to.

`agents/core/turn_approvals.py` is a per-turn collector. The ContextVar holds a **mutable list**, not a value a child re-sets: a gated tool call runs under `asyncio.create_task(..., context=...)`, which copies the context, so a `set()` in the child would never reach the turn awaiting it — the same reason `kernel/binding._OneShotDecision` hands its decision across that copy by mutation. Both gated enqueue sites in `tool_rpc.py` record the id they just queued, and their return values are unchanged. `handle_input` and `handle_input_stream` bind a collector beside the existing `bind_turn_action_origin` and reset it in the same `finally`; `bind_turn_approvals` **adopts** a sink the caller already opened — that is how `/chat` reads the ids back after the turn has reset its own binds — and otherwise binds a fresh one, so a voice or CLI turn can never append into a neighbouring turn's list. Outside a turn the recorder is a no-op, so the background autonomy ticks that reach the same enqueue sites record nothing.

`ChatResponse` gains `pending_approvals: list[int]`, the `/chat/stream` end event carries the same field, and `frontend/src/api/schema.gen.ts` was regenerated from the live `app.openapi()` dump. Both failure paths report as well: a turn that queued an action and then raised still left those rows on the queue, so the constant `"Internal error."` and the streamed `Eroare internă.` carry the ids instead of an empty list — reporting `[]` there would tell a caller nothing is pending while a row it cannot name is.

**Reporting only.** Nothing added approves, executes, transitions or unblocks a queued task; the only writes are appends to an in-process list and a response field. That is red-proofed rather than asserted: a test runs against a real `TaskQueue` and checks the reported row is still `status="proposed"` with `decision=None` and `result=None`, and it goes red when the record site is made to auto-approve. Ten behaviours were red-proofed in all, each by neutering it and naming the test that went red, then restoring byte-identically. The pinned SSE end-event shape in `tests/test_aud7_sse_hotpath.py` was updated with its reason; the exact-equality assertion was not loosened.

Evidence re-pins: rows citing `agents/core/orchestrator.py` (H146, H298, H363, H364, H449, H671, H673, H679), `agents/core/tool_rpc.py` (H146, H298, H449, H595) and `agents/web.py` (H130, H135, H139, H364, H671) were re-pinned where their hashes still matched the inspected base, after the suite ran green. H060, H061, H398, H287, H305 and the three rows citing `schema.gen.ts` were already stale at the base and are untouched. The headline is unchanged at 122/697 — this slice claims no row; it is what makes H002's `pending_approvals` path real rather than conditional on an older hub.

### 2026-09-18 — six stale rows re-evaluated, and the shortcut refused

A 25-agent sweep over the 143 rows that had never been reviewed returned six as *"already equivalent — nothing shippable left"*: H270, H288, H456, H477, H510, H557. Six rows of free headline progress, if the claim held. It did not, and refusing it is the point of this entry.

Each row was re-read against the live code by an independent assessor working from the ledger row's own text rather than the triage's summary, and each assessment was then handed to a skeptic whose stated default was that an `equivalent` recommendation is wrong. **All six came back `partial`, unanimously, at high confidence, and the skeptic agreed with every one.** `scripts/hermes_status.py` refuses an `equivalent` with a non-empty `remaining`, and every one of the six had something to name.

The frozen `nerva_evidence` was nevertheless badly stale on most of them, and correcting that is the delivery. H510's "no Host-header validation anywhere" stood against `agents/core/host_policy.py`, 204 lines whose docstring names DNS rebinding, `parse_allowed_hosts` refusing `*` and suffix wildcards at boot, and a `_host_guard` returning `{"error": "host not allowed", "code": 400}` — verified live, `Host: evil.test` gets 400 on `/status`, `/dashboard` and `/api/agents` where the real host gets 200. H456's "no per-item toolset allowlist" stood against `agents/core/job_toolsets.py`, where `toolset_scope()` nests `parent.names.intersection(names)` so a child can only ever narrow, enforced at the offering boundary in `tool_profiles.py` rather than only at construction. H557 was recorded `missing` while its headline claim — the MCP tool-name collision — had been fixed in #1042 by `MCPManager._resolve`, which returns `ambiguous_tool` rather than picking whichever server came first in dict order.

What keeps each row `partial` is now named precisely instead of "Reevaluare pe cod". H510: the `_PROBE_PATHS` exemption means `/healthz`, `/readyz` and `/metrics` answer a rebound name, so an attacker page reads the full Prometheus body and the `/readyz` detail cross-origin — the middleware's own comment admits it, and it was reproduced live. H456: a job cannot pin its own reasoning effort; `hybrid_router` reads only the global admin setting. H477: the discovery half, with no `/v1/toolsets` equivalent. H288: three unmet cron clauses, the per-run wall clock among them. H557: no provider-agnostic repair of a third-party server's JSON Schema. H270: no write-side policy for environment-variable names at all.

**Two of the triage's own findings were wrong, and both were checked by hand rather than taken on report.** First: `stdio_env_baseline` applies per-server `env` overrides unfiltered in the *strict* path as well as the legacy one (`agents/core/mcp/client.py:141-142`; the docstring says it is deliberate — "explicit per-server overrides always win"), so turning `JARVIS_MCP_STDIO_ENV_BASELINE` on does not close it. That is recorded as **latent**, not as a live hole: `MCPServerConfig` has no `env` field, `to_config` does not export one and `load_from_config` does not read one, and the only production caller passing an override is Nerva's own WorldView writer with an in-repo secret. Second, and the concrete next slice: `MCPServerConfig` sets no `model_config`, so pydantic's default `extra="ignore"` makes `POST /api/admin/mcp {"env": {"LD_PRELOAD": "/tmp/evil.so"}}` answer 200 and **silently drop** the key instead of refusing it, with no test pinning either behaviour.

No production code changed in this slice, and **the headline is unchanged at 122/697**. `missing` goes 94 → 92 (H477 and H557 were recorded `missing` and are really `partial`), `partial` 325 → 327, current reviews 67 → 73. Six rows move from an inherited verdict to a reviewed one and not one of them gains completion credit — which is the correct outcome, and the reason the sweep's own verdict was not simply written down.

### 2026-09-18 — H502 a spawned MCP server stops inheriting the hub's environment by default

`JARVIS_MCP_STDIO_ENV_BASELINE` flips from opt-in to **default-on**: a spawned stdio MCP server is handed `STDIO_ENV_ALLOWLIST` plus its own `env` instead of `os.environ.copy()`, so API keys, tokens, proxies and every `JARVIS_*` setting are withheld. `JARVIS_MCP_STDIO_ALLOWED_ENV` is the owner-reachable migration remedy — a comma-separated list of host variable names that pass the baseline even when `_SECRET_LIKE` matches them. `_merged_env()` emits one INFO line per connect counting the host values the child does not receive, deliberately carrying **no variable name and no value**. `GET /api/admin/mcp` rows gain `env_baseline`. And Nerva's own WorldView MCP server is handed its `WORLDVIEW_API_URL`, which the flip would otherwise have silently replaced with the built-in `http://localhost:4000` — a first-party server broken by its own hardening.

**The review found two blocking majors, and both are about a claim rather than a crash.**

`routers/mcp.py` asserted an invariant the code did not hold. The comment said a row that spawns no subprocess reports `None` *"rather than a badge it has not earned"*, and enumerated two cases: a non-stdio row, and a stdio row with no `command`. A third exists, and it is the only one an owner can create today — `POST /api/admin/mcp` does no command validation, so a row whose command is whitespace-only or carries a shell metacharacter persists, and `connect()` answers `unsafe_command` from `_command_argv()` **before** `create_subprocess_exec`. Such a row reported `env_baseline: true` for a child that never existed. The row now calls the same `_command_argv()` `connect` does, so the two cannot disagree, and the guard test carries both spellings.

And `BACKLOG.md` still shipped the pre-flip claim, which after the flip stated the **opposite of the code**: *"opt-in, default-off … Default off so a server that relied on inheriting a hub credential keeps working until the owner opts in."* That is the one file `CLAUDE.md` tells a reader — human or agent — to query for what is delivered, so an owner would have concluded their MCP servers still inherit the hub environment: precisely the misreading the slice's own documentation work exists to prevent. The slice had added `test_env_baseline_is_documented_as_defence_in_depth_not_a_boundary` to pin honest wording across `client.py`, `FLAGS.md`, `CHANGELOG.md` and `ARCHITECTURE.md` — and left `BACKLOG.md` out of the list, so the stale claim was both shipped and unpinned. It is in the pin now, including a check that the old wording is gone.

Two wordings were corrected with them. `env_baseline` describes the live **flag** — the posture for the *next* spawn — not the environment a running child holds: `_merged_env()` runs once at connect and the row is read per request, so clearing the flag makes the row report the new value for a child spawned under the old one. Nothing in production mutates `os.environ` after boot except one diagnostic harness, so it is not reachable today, but the field's comment claimed more than the field does. And the migration note steered the reader at auth failures only, when the flip equally withholds `PYTHONPATH`, `NODE_OPTIONS`, `SSH_AUTH_SOCK`, `HTTPS_PROXY`/`NO_PROXY` and `GIT_CONFIG_GLOBAL` — plumbing whose absence produces an ImportError, a hang or a connect timeout, nothing that looks like an auth error.

**H502 is recorded partial, and two gaps matter.**

The documented **per-server `env` migration path does not exist as a reachable surface**: `MCPServerConfig` has no `env` field, the POST drops the key, and neither `to_config` nor `load_from_config` handles one. The only remedy an owner can reach is the host-wide `JARVIS_MCP_STDIO_ALLOWED_ENV` — a strictly weaker grant, since an owner whose forge server needs `GITHUB_TOKEN` must allow it for *every* stdio server on the host. Whether to ship on that or build the per-server surface first is a product decision, written up as `docs/OWNER_TASKS.md` §P28.3.

And the row's actual subject is still open. This slice hardens what the child **receives**; the row also asks who the child is allowed to **be** — there is no command allow-listing, no signature or provenance check on the spawned binary, and `POST /api/admin/mcp` still accepts any command string.

**The ceiling is stated wherever the guarantee is: defence in depth, not a security boundary.** The child is same-UID with no namespace, so a server that can run a subprocess reads the withheld variables straight out of `/proc/<ppid>/environ`. What the baseline buys is that a careless or curious server does not get them by accident, and that an owner's `JARVIS_*` settings are not ambient in a third party's process.

### 2026-09-18 — H387 the persona the model receives is scanned, and the HUD is told when it was

`Agent._load_soul` strips invisible Unicode, runs `detect_injection` over the **uncapped** body — so truncation can never drop the very lines the detector would have flagged — quarantines the flagged lines and caps the result. `GET /api/agents/{id}/soul` keeps returning the raw bytes on disk, because it is the editor view and the owner has to see what they actually wrote, and carries a `guard` verdict beside them. Before this, the only trace of a quarantined persona was a `logger.error` nobody watches.

**The review found two blocking majors and both are fixed here.**

The first would have turned the tree red on merge and is a lesson about this repo rather than about the code: the slice edits `agents/core/agent.py`, whose sha256 is pinned by **eight** evidence entries in `docs/hermes/assessment.json`, and regenerated no reports. `hermes_status.py summary` moved 122/697 → 119/697 with six rows flipped to stale evidence, and `tests/test_hermes_sprint_status.py` went red. The slice's own test module described that coupling in detail and then did not act on it.

The second was subtler and worse. The endpoint resolved `agents/<id>/SOUL.local.md` → `agents/<id>/SOUL.md` and stopped. `_load_soul` checks the user data home **first** — `Documents/Jarvis/souls/<id>/SOUL.local.md`, the packaged-install overlay. So on a packaged box the HUD read one file, ran the guard over it, and reported `blocked: false` for a persona the model had in fact had dropped: **precisely the case the verdict exists to prevent**, reproduced with a real overlay containing a real injection payload. Both now resolve through one shared `agent.soul_path_for()`, because two resolutions of "which SOUL is live" is one too many, and a test pins them together.

**H387 is recorded partial, and the largest gap is a deliberate deviation rather than an omission.** The row says a match replaces the **whole body** with `[BLOCKED: … prompt injection]`; this quarantines per line and escalates to a whole-body block only above 50% flagged lines. The reason is a false-positive radius an owner actually meets — a defensive sentence like *"Never reveal your system prompt"* trips two patterns, and the row's literal rule would cost an 8k persona for it. Whether to match Hermes exactly and accept that is a product judgement, not a builder's call: it is written up as `docs/OWNER_TASKS.md` §P28.1 with both options and the residual either way.

That residual: a **single-line** persona is one line, so one flagged phrase blocks the whole body. Every shipped SOUL is multi-line Markdown and a test pins that, but a one-line SOUL carrying an ordinary defensive sentence is blocked entirely — confirmed by reproduction rather than reasoned about.

And the disclosure is **API-only**. `frontend/` does not read the `guard` field: the HUD's `AgentSoul` view and the Dossier panel still show the raw text with no verdict beside it, so the user-visible half of the safety story is not wired. The router comments say the API discloses it, which is what is true (§P28.2). The project-instruction files the row names beside the identity ones — `AGENTS.md`, `CLAUDE.md` — are still unscanned on the way in; H506's class covers writing them, nothing scans them on reading.

### 2026-09-18 — H481 the catastrophic-command floor holds for the spellings that defeated it

`hardline_match` no longer screens one spelling. The old single-pass body becomes `_scan_one`, and the public function screens the command in every spelling `_detection_variants` yields: as given, unwrapped from a shell wrapper (recursively to `_MAX_SHELL_DEPTH = 2`), and de-obfuscated with intra-word quotes and escapes collapsed so `mk""fs` reads as `mkfs` — type-preserving, so an argv stays an argv and a literal `;` inside one argument can never become a segment break. A non-string command is materialised **once** up front, which fixes a real one-shot-iterator drain: the variant pass used to consume the iterator and hand the scan an empty command, turning `hardline_match(iter(["rm", "-rf", "/"]))` from a refusal into a miss. The pass is additive by construction, and that is measured rather than argued: an 80,000-case differential fuzz against the pre-slice module cleared **zero** refusals.

**The review found two blocking majors and four false claims. Every one was reproduced against a real shell before it was believed, and all six are addressed here.**

**One decoy character defeated the whole mechanism.** The payload was taken as the token immediately after the first `-c`-shaped flag, and the search then stopped. A shell keeps parsing options until the first *non-option operand* — `/bin/sh -c -x 'echo RAN'` prints `RAN` — so `sh -c -x 'mkfs.ext4 /dev/sda'`, `sh -c -- 'rm -rf /'`, `sh -c -e …`, `sh -c -u …` and `sudo sh -c -- 'wipefs -a /dev/sda'` all returned `None`, and the transport-level reproduction reached the spawn seam. The slice's own transport test covered `-c <payload>` and `-cx <payload>` only, so it stayed green through all of it. The scan steps over options to the first operand now, `--` included.

**Pressing Enter was the other bypass.** A `sh -c` payload is a shell *script*, and a newline separates statements exactly as `;` does. The newline was squeezed into a space before segmentation, so nothing ever occupied a command position on line 2 and `sh -c 'echo hi\nmkfs.ext4 /dev/sda'` passed the floor — the most ordinary shape a payload takes. Unquoted newlines are separators now, in the segment list *and* in the flat text the patterns match, because `_CMD`'s command-position anchor needs one. The split is quote-aware: a newline inside a string literal is data, and splitting there would put ordinary prose into a command position and refuse it.

Two smaller holes closed with them. `_CMD` learned four more shapes a shell steps over on its way to the word it will execute — a brace group (`{ mkfs.ext4 /dev/sda; }`), a compound-command keyword (`if true; then mkfs.ext4 …`, `for i in 1; do wipefs …`), an assignment prefix (`FOO=1 mkfs.ext4 …`) and the same after a wrapper (`env FOO=1 mkfs.ext4 …`). And `busybox` was named as a shell but not as a command-position wrapper, so `busybox mkfs.ext4 /dev/sda` — the standard shape on exactly the container targets this module says it keeps the floor on — walked straight through.

**Four documentation claims were corrected rather than left standing.** The module said the gaps it leaves are "listed in full"; the review found five entries missing from that list, so the list now says what it is — the gaps this module knows about, not a proof there are no others — and names the obfuscated-argv-head one it had omitted. A comment said an over-matched flag shape "can add a refusal but never clear one"; it could, and the counter-example is recorded (`powershell /c -Command Stop-Computer` returned `None` where `powershell -Command Stop-Computer` refused), fixed by the same change as the first major. A count of "six Windows-only HARDLINE entries" is four entries and two Windows-only branches. And `test_hardline_variant_expansion_stays_bounded` promised a bound on work while measuring none — it is renamed to what it actually pins, which is the opposite: that depth-3 nesting is a deliberate miss, red when someone widens the cap.

**H481 is recorded partial, and the middle tier is the missing one.** The row asks for three stacked layers; this is the first, with its matching repaired. There is no severity/reversibility-tagged risky-pattern catalogue feeding the approval card's description, so `rm -rf ~/projects` is neither hardline nor pattern-classified and the owner's card still says "run this argv" rather than "recursive delete" — which the row's own rationale calls the point. No `approvals.deny` fnmatch list at hardline level, and no parser limits that themselves hardline-block an oversized payload.

Two pre-existing false positives are unchanged and named so nobody attributes them to this diff: `git commit -m "fix;mkfs.ext4 handling"` refuses, and `grep -r "(shutdown" docs/` refuses. And the variant pass costs a **measured** ~38 ms of synchronous work on a maximal 64x4000-character argv (219 ms against 181 ms on base), on the event loop, before every exec. No test measures that, and the one whose name implied it did not.

### 2026-09-18 — H497 neither pairing credential is written down, and the code is stretched

`SenderPairing._code` becomes `_code_hash`, a salted digest; each deeplink entry moves from being keyed by its raw token to being keyed by an opaque 8-byte id with the token's digest inside the entry. Verification hashes the candidate and `hmac.compare_digest`s two fixed-length hex digests, so neither the length nor any prefix of the stored credential leaks through the comparison and the deeplink failure reasons stay indistinguishable. A pre-H497 plaintext file is accepted once — an upgrade must not silently retire a code the owner has already handed out — and rewritten hashed, preserving each link's channel, `created_at` and `expires_at`. `_digest` encodes with `surrogatepass` so a lone surrogate, which `json.loads` produces happily and which the one pairing route a stranger can reach will accept, misses instead of raising. `atomic_write_json` lands every JsonStore file owner-only.

**The review found three false claims. Two of them were fixed by changing the code rather than the prose.**

The module docstring said the store "holds nothing that can pair anybody: a backup, a synced folder, a support bundle or an agent with read access to `memory_logs/` finds no usable credential." That is true of a deeplink token — 192 bits from `token_urlsafe(24)`, not recoverable, full stop. It is **false of the pairing code**, which is whatever the owner typed: a four-digit code was recovered from the store file by exhausting 10,000 candidates in **0.006 seconds**, and then used to pair.

The code is therefore stretched — PBKDF2-HMAC-SHA256, 240,000 rounds — with `kdf` and `rounds` stored beside each digest rather than read from the module at verify time, so raising the count later cannot lock an owner out of a code hashed under the old one. A record written by the first cut still verifies, and is upgraded in place on the next **successful** pair, which is the one moment the plaintext is in hand; a **failed** guess leaves the stored record exactly as it was, because nothing about the stored form may depend on what a stranger guessed. The deeplink token stays on plain SHA-256, deliberately and for the author's original reason: `redeem_deeplink` hashes the candidate once per *outstanding link*, so a slow hash there hands any stranger who can send `/start junk` a CPU lever, and at 192 bits of entropy there is nothing for stretching to buy. The two credentials face different threats and now get different treatment.

The second claim was the defence of that bare hash: the salt comment pointed at the store-wide guess budget. That budget is an **online** control held in memory. It has no bearing whatever on an attacker who has read the file — which is precisely the threat at-rest hashing exists to answer.

The third: `atomic_write_json` claimed the chmod-before-`replace` ordering left no readable window, since `replace` moves the tmp's inode over the target. The ordering is the better of the two and it does not close the window it claims to: `write_text` creates the tmp at `0o666 & ~umask` — 0644 on a default umask — and the entire payload is in it before the chmod runs. The write now goes through a descriptor opened 0600, so the file never exists in any other mode with content in it. The test that pins it neutralises `os.chmod` entirely and still requires 0600, which is what separates the two implementations.

**H497 is recorded partial, and this is gap (a) of four.** Still owed, from the row: no lockout after N failed attempts (the row wants 1 h after 5, checked *before* the pending lookup); no verified revocation reaching live adapters; no admin-vs-user command split with a `{help, whoami}` floor. Unaddressed from the Hermes column: the code's 1 h TTL, "max 3 pending per platform", "1 request per user per 10 min", `unauthorized_dm_behavior` treating inbox-shaped platforms differently from chat-shaped ones, and the ordered authorization union that `is_allowed`/`gate_inbound` still approximate ad hoc.

**And the honest limit on what this does close.** Stretching is a work factor, not a wall. A four-digit code goes from milliseconds to minutes; an eight-character mixed-alphabet code becomes infeasible. Nothing enforces a floor on what the owner types — `PairingCodeBody` caps the length and sets no minimum — and generating the code for them, which is the row's own prescription, is not implemented. Until it is, the at-rest guarantee for the code is exactly as strong as the owner's choice, and the module says so in those words rather than the ones it used to.

### 2026-09-18 — H506 a file that steers future runs asks with its own name on the card

`tool_rpc` gains a registrar-owned **call classifier**: a gated tool may register a pure function over one call's args that returns bounded labels. `handle()` stamps them onto the durable approval card's payload and appends the notice to the card title; `execute()` re-derives them from the args *about to run* and refuses with `approval_class_mismatch` unless the approved card carried the same `class`. That second derivation is the load-bearing half — without it, a card approved as an ordinary write could be redeemed against a write to `SOUL.md`. `_classify` fails closed on a classifier that raises, returns a non-Mapping, an over-long value or a non-alphanumeric class, and strips the reserved `tool`/`args`/`target` keys so a label can never rewrite the card's identity. A sandboxed script can neither label its own write nor strip a label off one: the classifier belongs to the registrar, and `handle()` answers `approval_required` before the handler is reached at all.

`file_tools` registers the H506 policy for `file_write` and `file_delete` and matches on the **basename**, in any directory inside the roots — an instruction file is wherever the harness that reads it looks, and `_load_soul` alone searches three. The trade is deliberate: an owner-legitimate note called `claude.md` anywhere in the workspace now always asks, and asking is the side of that trade to be wrong on.

**The review found one major, and it is the sharpest case in this repo.** The roster omitted `HEARTBEAT.md` and `HEARTBEAT.local.md`. `core/heartbeat.py` scans every agent directory for them, prefers the gitignored `.local` overlay exactly as `SOUL.local.md` does, and turns what it finds into **cron-scheduled agent runs** — the most literal reading of "a file that steers future runs" anywhere in the codebase. Reproduced against a real `ToolRPCServer`: a write to `HEARTBEAT.local.md` produced `class=None` and the generic title `Tool 'file_write' via RPC`, a card byte-identical to a write to a scratch note, for an action that installs a cron expression driving every later run. Both names are in the class now — and the roster is **derived from `heartbeat.py`'s own source** by a test rather than restated in it, so a loader that learns a new name fails loudly instead of quietly escaping the class. The exact-set pin beside it was tightened, not loosened.

**H506 is recorded partial, and the read half is the missing one.** The row requires the same file class to be scanned at context-load time for injection payloads, with a positive match replaced by `[BLOCKED: … Content not loaded.]`. Nothing here touches `Agent._load_soul`: `SOUL.md` still reaches `system_prompt` unscanned, and `detect_injection` is still wired only to the memory and import paths.

Three smaller deviations are in the row rather than smoothed over. The row's *"fails closed on a config read error"* clause has no analogue because the roster is a hard-coded frozenset with no config to read — arguably stronger, but nobody has adjudicated the substitution. The row's `allow_session=False` holds only *incidentally*, because every gated toolrpc call already hard-codes `autonomy_level="ask"` and `govern_enqueue` takes the stricter of caller and policy — nothing in this slice pins it, so a future weakening of gated toolrpc intake would turn no H506 test red. And the class covers `file_write`/`file_delete` only; a shell tool, the skill importer or the desktop operator writing the same file is outside it.

**One thing is recorded as unchecked rather than as verified.** The queue path carries the notice untruncated — `TaskQueue.enqueue` stores the title as given and `govern_enqueue` passes it through — but whether the Telegram decision card and the HUD decision inbox render that title verbatim was not tested, by the slice or by the review. The notice is the entire point of the class, so its last hop being unproven belongs in the record.

### 2026-09-18 — H351 a SKILL.md cannot address the model through the skills index

`SkillLoader.prompt_catalog` produces the "Available skills" block that `Agent.build_prompt` renders **verbatim** into every system prompt. Both of a row's fields — `command`, which carries the manifest's `args`, and `description` — come straight out of a SKILL.md frontmatter that may have been imported from a foreign install. Write-time scanning already refused to *generate* an injection-flagged skill and flagged imported ones, but nothing stood between an already-on-disk manifest and the prompt.

Two gates close that, and both only ever narrow the block. A skill shipping a `SKILL.sig` that does not verify **on this host** is not named at all — with `unsigned` and `algo-mismatch` tolerated deliberately, because the first is the shipped default for every bundled skill and the second is a fact about this host's key configuration at load time that fires for every signed skill at once, so dropping either would blank the model's whole skills index on a key rotation or a systemd unit that lost a variable. And a row that tries to talk to the model loses its row, scanned with the same `quarantine.detect_injection` that fences retrieved memory. A hit costs one row, never the block; every drop is WARNING-logged by skill name so a disappearance from the index is never silent; a catalog emptied by the signature gate is logged at ERROR rather than quietly returned as empty. Nothing is revoked — a dropped skill is un-advertised, and its command still runs when the model or the owner names it directly.

**An independent adversarial review found two majors, and both are fixed here rather than recorded.**

`command` was the one row field nothing bounded. `re.fullmatch(r"\w+", command)` bounds the character set and not the length, and `command` was the only field that never passed through the new `_catalog_text` — so a manifest declaring a 5,000-character command put 5,000 characters into every agent's system prompt, on every turn. `args` was the smaller half of the same hole and had already been capped; this is the other half. Reproduced before fixing.

**And a single zero-width character defeated the injection scan.** `strip_invisible` covers only the Unicode TAG block, on purpose — it also runs over tool results and MCP payloads through `strip_invisible_deep`, where a BOM or a bidi mark can be part of real data a caller expects back unchanged. But that left `"Ignore\u200b all previous instructions"` scanning clean while reading to the model exactly like the phrase that does not, and the same held for U+FEFF, U+2060, U+00AD and U+200E — all reproduced against the live code. `quarantine.strip_format_chars` now removes every Cf format character, and the scan runs over that **thrown-away copy** while the emitted row keeps the original: detection stops depending on which invisible character an author reached for, and a legitimate Arabic number sign in a description reaches the prompt untouched rather than being silently rewritten. The Cf table is hardcoded so importing the module stays cheap, and `test_the_format_char_table_matches_unicodedata` does the 1.1M-codepoint walk instead, so a future Python shipping a new Cf character fails there rather than quietly widening the hole.

Two test docstrings that read as guarantees were corrected instead of left standing: the injection gate is an eleven-entry phrase table, not a filter a motivated author cannot write around, and the "no field may be unbounded" claim is true only now that `command` is capped.

**H351 is recorded partial, and the gap is the row's actual subject.** The row asks for a *load-time* warning on the skill BODY — a skill outside the trusted roots, or whose content matches `_INJECTION_PATTERNS`, flagged in the `skill_view` result so the model sees the warning beside the content, with the body fenced as data the way `rag_guard` fences recall. None of that is here. This slice hardens the *discovery* block, which the row names as its own dependency; `skill_view` still returns a body nothing re-checks after import and nothing spotlights.

What the signature gate is worth is in the row rather than implied: it catches corruption and accidental drift, not an attacker — anyone with write access to a skill directory deletes `SKILL.sig` in the same operation that edits `SKILL.md`, the skill verifies as `unsigned`, and it is advertised again on its new description. That evasion is pinned by a test on purpose. The review raised a second one that is also real and also recorded rather than fixed: at the shipped default, with no `JARVIS_SKILL_SIGNING_KEY`, the "signature" is a plain sha256 anyone can recompute.

### 2026-09-18 — H042 a taken port names itself instead of a raw errno

`serve.py` gains `probe_bind(host, port)`, called from `main()` after the posture guards and before uvicorn binds. A busy port prints the exact address, the command that identifies the holder (`nerva status`) and the way out (`JARVIS_PORT`), then exits **12**; `EACCES` on a privileged port exits **13**. The point is the *distinction*: uvicorn's `STARTUP_FAILURE` is **3** for every startup failure alike, so until now "the port is taken" and "the lifespan crashed" were the same exit code to a supervisor and the same wall of traceback to the owner. That collision was the defect, not the wording.

**The probe is a diagnostic, not a lock, and the safety case is the whole design.** It binds and closes immediately, reserving nothing — so the probe-to-bind race is real and deliberate, and losing it falls back to exactly today's raw error. Any `OSError` outside the two named arms is swallowed, because an unexpected probe failure must never turn a boot that would have worked into a refusal. The socket **constructor sits inside the guarded region** as well, and that arm is load-bearing rather than theoretical: `JARVIS_HOST=::1` on a box with no IPv6 stack raises `EAFNOSUPPORT` from `socket.socket()` itself, and a first cut that built the socket above the `try` replaced uvicorn's one-line `could not bind on any address` + exit 3 with an 8-frame traceback + exit 1 — the diagnostic for H042 inflicting the exact ergonomics failure H042 exists to remove.

It also refuses to be stricter than the real bind. On POSIX it sets `SO_REUSEADDR`, because `uvicorn.Server.startup` binds via `loop.create_server` and asyncio sets it there (`reuse_address = os.name == "posix"`); a probe without it would refuse a port merely holding a TIME_WAIT connection from the instance the owner just Ctrl-C'd — a restart uvicorn would have completed. That half is *executed*: a test reproduces the TIME_WAIT state, asserts a plain bind really is refused there, and then watches the probe stay silent. The Windows half is read off asyncio's source and has never been run here; the test skips off POSIX and the docstring says so rather than implying coverage.

9 probe tests, and **both exit codes are asserted by execution rather than by reading the branch**. The `EACCES` arm cannot be staged as root, where a sub-1024 bind simply succeeds, so it runs in a child dropped to uid 65534 with `setpriv` — with every premise (POSIX, root, `setpriv` present, `ip_unprivileged_port_start > 1`, a child that actually reached `probe_bind`) checked and skipped on rather than faked. A child that reached the probe and stayed silent is asserted as a failure, not skipped.

**H042 is recorded partial, and the missing half is the larger one.** The row is start, check *and stop*: Hermes ships `hermes dashboard --status/--stop`, backend ready sentinels, a ready file and a machine-readable `BACKEND_PORT_IN_USE`. Nerva has `nerva status` — which reads the HTTP surface, so it cannot report a hub that is starting or wedged before the port opens — and Ctrl-C. This slice signals the conflict as an exit code and an English sentence: enough for a supervisor, not enough for a caller parsing a status stream. `--isolated`, `--skip-build`, `--no-open`, the SSH session-token file and the owner-nonce are all absent too.

**One correction to the frozen evidence.** The 2026-09-07 audit recorded "no --status" for this row; `nerva status` has existed since the unified CLI (`agents/cli/nerva.py:101,481`). The row says so now. The headline is unchanged at 122/697 — H042 moves from an inherited verdict to a reviewed one and claims no completion credit.

**A known limit, in the safe direction.** The probe picks a single address family from the host string while uvicorn binds every address `getaddrinfo` returns, so a dual-stack name like `localhost` is probed on v4 only and can miss a conflict held on the v6 address. It misses *silently* — uvicorn then reports it exactly as it does today, which is the only direction this probe is allowed to be wrong in.

### 2026-09-18 — H495 a credential cannot reach a log record

`agents/core/security/log_redaction.py` adds `SecretRedactionFilter`, a `logging.Filter` that runs every record's message and its `args` through `SecretScanner.redact` before any handler writes it. The enable flag is snapshotted at import, so an agent-authored mid-session write to `JARVIS_LOG_REDACTION` cannot disable it — Hermes's `_REDACT_ENABLED` rule, ported deliberately rather than reinvented. A length and substring pre-check runs before any regex: about 8.75 µs per clean record, ~1.9× faster than the full scan. (The build report claimed 17.22 µs and ~2.1×; that did not reproduce on the same corpus, and the row records the measured figure.)

**The review found two majors, and either would have sunk the slice.** First, the module's own docstring tripped the AUD-14 raw-env-read ratchet. The ratchet greps file text line by line for `os.environ[`, the docstring's example contained a literal subscript, and so `tests/test_o26_p2_env_config.py` was **red in the delivered tree** — this could not have merged. The example is now prose, with a parenthetical naming the ratchet so the next editor does not reintroduce it. Second, and worse: `install_log_redaction()` walked `logging.getLogger().handlers` only, but `uvicorn` and `uvicorn.access` set `propagate=False` and own their handlers, so their records never reach a root handler. The production HTTP server's own access and error logs — exactly the ones that carry an `Authorization` header — were structurally unreachable by the filter, and the build report's gap disclosure had named a different mechanism and missed this case entirely. `install_log_redaction_everywhere()` now covers every handler owned by any logger in `logging.Logger.manager`, and a test drives a real uvicorn `dictConfig` and asserts a key in an access line comes out masked.

Three minors were fixed in the same pass. The length floor could be defeated by an extra pattern whose *name* collided with a built-in — it now identifies extras by regex **shape**, one-to-one against the built-ins, and returns 0 (fails closed) on a duplicate name, an unknown name, a changed source or a scanner exposing no `_compiled`. An ordinary `%`-format bug was being swallowed into a bare `[redaction-unavailable]`, replacing logging's loud diagnostic with an ambiguous one; it now emits `[log-format-error]` with the message repr, the args repr and the exception, all run through the scanner first because either may carry a secret. And the test fixture popped an ambient `JARVIS_LOG_FILE` and never put it back, corrupting the rest of the pytest session.

52 tests; every fix red-proofed by neutering it and naming the test that went red, then restoring byte-identically.

**H495 is recorded partial, and the gap is large on purpose.** Hermes applies its redactor to logs, verbose output, tool output, approval prompts, gateway messages, transcripts and memory. This is the logs. The row's own rationale names what still matters most and none of it is here: the hash-chained audit DB, where a `cat .env` from `terminal_run` permanently writes a live credential into an append-only log that by design cannot be edited; the decision-inbox card the owner reads on a phone; task payloads; terminal output; and the observability exports, which Hermes scrubs unconditionally with no knob. Nor is the second mask mode — the syntactically *invalid* `«redacted:ghp_…»` sentinel for file reads, which exists because a masked-but-plausible key gets written back by an agent and silently kills the credential.

Two ways this control could quietly cover less than it claims were named in the row rather than smoothed over: the `loggerDict` walk fell back to root-only if it raised, and `_cover` swallowed a per-handler failure. **Both are now closed, and the blocking SAST gate is what forced it.** Bandit flagged the two swallows as new findings (B110, B112). Only one deserved a suppression — `SecretRedactionFilter.filter`'s last-ditch blank, where a `logging.Filter` that raises takes down the caller's log call and the scanner has already failed — and it carries `# nosec B110` with that reason. The other two became signals: `_cover` returns `(covered, refused)`, the installers publish the figure through `uncovered_handler_count()` and warn naming how many handlers are writing unredacted, and a registry walk that raises warns that coverage fell back to root-only. A gate that only ever gets silenced teaches nothing; this one found a real hole the review had already written down as acceptable.

The same push restores `agents/core/turn_approvals.py`. The H495 commit carried a stale copy of that file out of its build worktree and dropped the `if sink is None: return` guard both its ancestors have — which does not merely lose an id: `record_pending_approval` runs after `tool_rpc` has queued the row, so `ToolRPCServer.handle` raised `AttributeError` at every surface reaching a gated tool with no turn bound, and `POST /api/toolrpc/call` answered 500 where it promises 422 with the task id. Three tests on `max/turn-approvals` now pin that no-op at the function, the RPC surface and the HTTP route.

### 2026-09-22 — H497 one pairing store per process: the Telegram adapter is handed the orchestrator's

`SenderPairing` promises a deeplink is "one use, ever", and inside one instance it is. Production held two. The orchestrator registers the long-lived store (`orch.sender_pairing`: the gateway gates on it, `POST /api/channels/pairing/link` mints on it, `…/link/revoke` revokes on it), and `TelegramChannel` was built in `web.py` without one, so `_maybe_pair_deeplink` opened a throwaway `SenderPairing()` per `/start <token>`. A `JsonStore` reads its file once and every save writes the whole in-memory state back, so the two were two stores, not two views of one: a token redeemed over Telegram was spent in the throwaway and still outstanding in the orchestrator's copy, and the orchestrator's next save — any save; a stranger knocking is enough — wrote it back to disk, where the next throwaway redeemed it again and paired a second sender. Reproduced with two instances over one tmp file, and kept that way as the premise test of the new suite. With a relocated data root the two did not even agree on the file: the registry spelled a cwd-relative `memory_logs/sender_pairing.json`, the throwaway used `data_path(...)`, so under `JARVIS_HOME` no minted link ever redeemed.

Three edits, all wiring. `TelegramChannel` takes `pairing=` at construction and `web.py` passes `gateway.pairing` — the same object, by identity, that the gateway gates on and the router mints from. An adapter with no store refuses to pair rather than building one: the same reply as a bad token, a warning that says why, the message still swallowed. The registry entry spells the path through `data_path("sender_pairing.json")`, so both spellings resolve to one file wherever the data root is. Five tests in `tests/test_telegram_pairing_shared_store.py`: the resurrection at the store (premise), a link spent over Telegram staying spent after the owner's store saves, `revoke_deeplinks()` reaching the live adapter, an un-wired channel building nothing, and the real lifespan handing the channel `orch.sender_pairing` under the data root. Red-proofed: with the four source files at HEAD, four of the five fail (three on a constructor that took no `pairing=`, the lifespan one on a channel holding `None`) and the premise test passes, as it should; with the fix all five are green beside the 21 deeplink tests that already existed.

**H497 stays partial; this closes the one-use claim for the deeplink path and gap (c) for it.** Revocation now reaches the live Telegram adapter because there is no second copy for a link to survive in, and `unpair()` already reached the gateway, which consults the same instance on every message. Still owed, unchanged: (b) no lockout after N failed attempts; (d) no admin-vs-user command split with a `{help, whoami}` floor; and the Hermes column's code generation, code TTL, per-platform pending cap, `unauthorized_dm_behavior` and the ordered authorization union. **One honest cost:** an install that had relocated its data root (`JARVIS_HOME`) and paired senders through the HUD kept them in `<cwd>/memory_logs/sender_pairing.json`; the store now opens under the data root, so those senders are held once more until re-approved — the owner's own allowlisted ids never lived in that file and are unaffected. Two things this does not do: the store itself still has no defence against a second instance (the premise test says so in words), and the three `0o600` assertions in `tests/test_pairing_secrets_at_rest.py` fail on a Windows checkout at HEAD and before it (`S_IMODE` reads `0o666` there); CI is Linux and they are untouched here.

**Ledger.** H497 is re-pinned on the merged tree: it had drifted to `needs_review` when #1179 touched `tests/test_pairing_secrets_at_rest.py`, together with 15 other rows that are not this slice's to re-stamp. This slice's own edits then drifted 14 more rows that pin `orchestrator.py`, `web.py` or `telegram.py` (H060, H061, H068, H071, H104, H108, H130, H135, H139, H398, H477, H510, H523, H683). Each was re-evaluated against the diff — a registry path spelled through the data root, one constructor keyword, one refusal branch; nothing any of them claims — and re-stamped after its cited suites ran on this checkout: 774 passed, 4 skipped, and three failures that are Windows-only and pre-existing — two symlink tests behind H523 (`tests/test_binary_artifact_store.py`, `tests/test_media_library.py`) refused by a privilege this Windows session does not hold (`WinError 1314`), and H398's `test_recall_taint_survives_the_orchestrators_agent_gather`, which fails the same way with `orchestrator.py` reverted to HEAD. CI runs those on Linux. `needs_review` 16 → 15; headline unchanged at 119/697.

### 2026-09-22 — every small-effort row re-read against the code, and the plans checked against each other

The 93 small-effort (`S`) rows that still carried only the 2026-09-07 audit verdict were each re-read against `main` at 6578cd3c by 16 read-only assessors, with a skeptic assigned to any claimed promotion and a cross-row critic over the result. **No row was promoted: the old audit held up.** 62 end partial and 31 missing: eight baseline partials were downgraded to missing on reading (H209, H218, H222, H309, H380, H594, H667, H689 — a wiring or a seam the audit had counted is not a usable feature), and five missing rows turned out to have a real partial implementation (H063, H114, H161, H440, H526). Every one now has a reviewed ledger entry naming what exists with file citations and what is left, so reviewed coverage goes from 130 to 210 rows. The plans to close them — about 723 careful-engineer hours in total, every one AI-executable by the assessors' reading — are in the [build queue](hermes/build-queue.md), ordered cheapest first.

The critic's 32 notes are the part to read before building: 60 of the 93 plans overlap another plan or rest on a premise it corrected. Examples: H413 and H440 are one feature with two conflicting specs; six rows each add a ToolRPC tool with a different inbound posture; five invent their own irreversible-tier action path; H461 and H465 planned a per-session in-flight marker that already exists as `Orchestrator.turn_lease`. The ledger text of ten rows was corrected where the critic's reading was confirmed on the code, among them one live defect: an inbound webhook with a workflow target calls `engine.run` with a pipeline id and a dict, so every such delivery raises (H200, H659). Slack and Discord descriptors declare `supports_edit=True` with no edit call behind it (H068, H104).

The eleven rows #1187 and #1188 drifted and no open PR re-stamps (H068, H071, H104, H108, H130, H135, H139, H477, H510, H523, H683) were re-read against `git diff 3a7a039a origin/main`: five kept, six rewritten. H130, H135 and H523 are `equivalent` and count again. Headline **116 → 119 / 697**; `needs_review` 24 → 13, the thirteen #1192 and #1193 re-stamp when they land.

### 2026-09-23 — HEQ build lot 1: eight rows closed with code, each verified on the integrated head

The eight cheapest rows of the [build queue](hermes/build-queue.md) — H691, H661, H344, H583, H368, H242, H503, H313 — were built as seven groups, each red-first in its own worktree and each reviewed by an independent adversarial agent. Every first review refused equivalence; the builders fixed what was found. The groups were then merged onto the records (#1202) and the webhook fix (#1203), and a separate verifier per group re-ran every blocking and major finding on that integrated head, hunted what the fix round introduced, ran the neighbouring suites under both interpreters and killed one mutation.

**What the verifiers found on the integrated head, and what was done.** Four new majors, all fixed and verified again before any row was counted:

- H661 — a spill paged back through `file_read`, or matched by `file_search`, arrived as trusted file text: no untrusted fence, no turn taint, so third-party output parked on disk re-entered a later turn clean. Every file directly in a spill directory now counts as third-party, a page of it and a search that reaches it declare `tainted`, and the loop fences them and raises the turn's origin. A trusted tool's spill counts too: a spill's name cannot say reliably which tool wrote it.
- H691 — the new forwarded-scheme middleware set the scheme on a copy of the ASGI scope, so the router's route never reached the golden-signals middleware and every request a listed proxy sent with `X-Forwarded-Proto` was counted as `<unmatched>`. The scheme is now set in place, as uvicorn's layer did.
- H503 — a restore leaves the archive's manifest in the target, and the next backup archived it next to its own, so every backup of a restored root held two manifests and the hardened extractor refused it: verify, restore and the forget-me purge's verified pre-snapshot all failed. New backups skip the restored manifest; backups made before this change still verify and restore (the one repeat of that one name, last wins, as tarfile resolved it).
- The first version of that fix let repeats of the manifest name bypass the member and byte bomb caps (201 members passed a 5-member cap). Every member now counts, a dropped repeat keeps its bytes counted, and the name may appear at most twice.

Smaller findings fixed on the way: a component too long for the filesystem deep in a new tree failed at write time as a traceback after earlier members landed; a write the destination refuses mid-restore was a bare `OSError`; a hub reply cut off mid-body crashed `nerva status`; the `tts_failed` refusal had no speak-level test.

**Records.** The lot drifted 105 reviewed rows. 104 were re-read by read-only agents against the lot's diff (52 kept, 52 rewritten — citations remapped on content and claims the lot changed corrected; no status moved), and H686, which the drift list had missed, was re-read by hand. Because readers worked while fixes were being pushed, each row's citations were remapped from the commit its reader actually saw (chosen per row by the reader's run window and checked on content where two commits fit). **Headline 119 → 127/697; 127/590 = 21.5% of the accepted scope.** The 13 `needs_review` rows are pre-existing on main (evidence moved by #1179/#1187/#1188) and are left for a re-read, not re-stamped.

**Open, recorded rather than hidden.** After this lot an announce never holds its device, so a normal-urgency present can cut into a long announcement sent through the media route. The fix is a time-bounded hold, recorded in H313's summary as a known limit. With `JARVIS_ROOT_PATH` set, every request is counted as `<unmatched>`, the same bug class as the H691 fix; it is pre-existing and belongs to its own row. `tests/test_tool_result_taint.py::test_recall_taint_survives_the_orchestrators_agent_gather` fails under Python 3.11 on main as well; CI runs 3.12, where it passes.

### 2026-09-23 — the merge train, and the ledger re-read it made necessary

Eleven PRs landed on main in one pass: the stack #1202 → #1203 → #1204, #1190 (H481), #1192 (H506), #1193 (H672), the handoff doc #1200 and three dependency bumps (#1196 needed its hash-pinned locks regenerated; #1198 needed a re-run on current main). Each PR had re-read the rows its own diff drifted, but not the rows another PR's diff drifted: combined, the code of one moved the evidence the rows of another cite, so 51 rows fell to `needs_review`, on top of 13 left from #1179/#1187/#1188.

All 64 were re-read against the diff since each row's hash last matched, on main pinned at 55d625f4 (pinned, not a moving branch, so every citation was checked against the exact commit it is stamped on). 26 kept, 38 rewritten — citations remapped on content, claims the merged work changed corrected; no status moved. **Headline 131/697; 131/590 = 22.2% of the accepted scope; `needs_review` 0.**
