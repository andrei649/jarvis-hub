# Nerva — Alpha FAQ (întrebări reale de la testeri)

> Răspunsuri oneste la întrebările recurente din recrutarea alpha (culese din firul de FB,
> 2026-07). Sursă unică pentru DM-uri, reply-uri publice și pentru copy-ul de recrutare
> ([`../recruiting/2026-07-tester-call-ro.md`](../recruiting/2026-07-tester-call-ro.md)).
> Fiecare afirmație tehnică e verificabilă în cod (open-source).

---

### Cheia mea API rămâne locală sau trece prin serverele voastre?
Rămâne **strict la tine**. Cheia stă în fișierul `.env` de pe mașina ta, iar aplicația apelează
**direct** furnizorul (OpenAI / Anthropic / Google / OpenRouter). Nu există un backend operat de owner
prin care să treacă cheia sau conversațiile. Codul e open-source → verificabil. Pentru zero apeluri
externe: **mod strict-local** (rulezi modelul pe mașina ta, fără nicio cheie).

### Pot folosi abonamentul ChatGPT Plus / Claude Pro în loc de o cheie API?
Nu. Abonamentele de chat **nu** includ acces API — sunt produse diferite. Ai nevoie de o **cheie de
platformă cu billing activ** (`platform.openai.com` etc.; câțiva dolari/lună la testare), **sau** mergi
complet local cu un GPU de 8+ GB sau un Mac cu chip M (memorie unificată) și nu plătești API deloc.

### Merge pe macOS / Apple Silicon (M1–M4)?
Instalarea `./install.sh` acoperă **Linux și macOS**, iar un Mac cu chip M (memorie unificată) e o
gazdă foarte bună pentru modele locale. **Apple Silicon (seria M) e suportat.** Pe macOS, CI rulează
doar părțile care ating sistemul; restul e verificat de comunitate, și încă ne dorim un raport de la
o rulare reală pe un Mac cu chip M. Dacă ai
unul și vrei să testezi, spune.

### De ce Windows 11 și nu Windows 10?
Windows 10 a ajuns End-of-Life pe 14 oct. 2025. Nu e o barieră tehnică dură (stack-ul Python rulează),
dar nu susținem un OS EOL — matricea de suport e **Windows 11 / Linux / macOS**.

### E open-source? Pot adăuga OpenRouter / alte endpoint-uri OpenAI-compatible / modele locale?
Da, open-source. **OpenRouter e deja integrat**: o singură cheie → sute de modele pe un endpoint
OpenAI-compatible, cu hot-swap din chat prin `/model <id>`. Local merge prin **LM Studio / Ollama**.
Orice endpoint OpenAI-compatible se conectează prin `base_url`.

### Local-only pe 8GB VRAM — chiar e utilizabil?
Ne așteptăm să fie, dar **nu e măsurat**: nimeni n-a rulat încă testul pe o placă de 8 GB. Așteptarea e că ține
**bucla de asistent guvernat + voce (Whisper) + managementul memoriei** pe un model mic. Rândurile de 8 GB din
[tabelul de măsurători](../../docs/HARDWARE_BENCHMARKS.md#local-model-throughput-by-vram) sunt goale; dacă ai o
astfel de placă, `python scripts/bench_local_model.py --model qwen2.5:7b` îl completează pe primul.
Pentru raționament de nivel „frontier" ai două căi: (a) un model local mai mare — mai mult
VRAM (pe un Mac, mai multă memorie unificată) sau offload în RAM DDR5, cu scădere de viteză;
(b) **hybrid** — un model mare în cloud ca orchestrator, restul local. Recomandarea implicită e **hybrid**. Pragul exact de la care local-only
devine incomod e chiar una din întrebările pe care le testăm în alpha.

### Ce date pleacă de pe mașina mea?
Local-first. Niciun model din cloud nu e folosit până nu conectezi tu unul, iar agentul de familie nu
folosește unul nici atunci. În hybrid pleacă doar ce are nevoie un tur de orchestrator cloud, iar un serviciu
pe care îl conectezi (de exemplu Telegram) vede ce trimiți prin el. Acțiunile
ireversibile trec oricum prin **coada de aprobare** cu preview.

### E sigur să-l rulez pe calculatorul personal?
E construit exact pe frica asta: orice acțiune ireversibilă **se oprește și cere aprobarea ta cu
preview**, fiecare acțiune autonomă intră într-un **audit log înlănțuit criptografic**, local (devine
tamper-evident după ce setezi `NERVA_AUDIT_KEY`), iar codul e open-source (inspectabil
linie cu linie). Cine vrea maxim de izolare → **mod strict-local**, fără apeluri externe.

### Cât mă costă?
Software-ul e gratuit / open-source, fără abonament către owner. Costul e fie **curentul** (model local),
fie **consumul tău de API** (tipic câțiva dolari/lună la testare). Atât.

### De ce specificațiile alea (GPU/API) dacă „rulează local"?
Pentru că asistentul are nevoie de „un creier": ori un **model local** (de-aici GPU-ul de 8+ GB, un
Mac cu memorie unificată sau DDR5 pentru offload), ori un **model prin API** (de-aici cheia).
Fără una din două nu are cu ce raționa. Whisper + managementul memoriei rulează local în ambele cazuri.
