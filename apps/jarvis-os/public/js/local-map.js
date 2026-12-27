import { apiGet, apiPost } from "./api.js";
import { createScene, folderColor } from "./local-map-scene.js";
import { obsidianOpenUri } from "./obsidian-source.js";

const I18N = {
  ro: {
    pageTitle: "Nerva Galaxy · Galaxia memoriei",
    backAria: "Înapoi la Nerva",
    heading: "Galaxia memoriei",
    badge: "Doar local",
    settings: "Conectare Obsidian",
    spaceAria: "Harta notițelor. Folosește căutarea pentru navigare din tastatură.",
    libraryAria: "Vault Obsidian",
    noVault: "Niciun vault conectat",
    notesWord: " notițe ",
    linksWord: " legături",
    checking: "Verific conexiunea…",
    allEdges: " Arată toate legăturile",
    searchPlaceholder: "Caută o notiță sau un folder",
    foldersUpper: "FOLDERE",
    folders: "Foldere",
    showAll: "Arată tot",
    showMore: "Mai multe",
    vaultRoot: "Rădăcina vaultului",
    rootShort: "Rădăcină",
    results: "Rezultate",
    legendSummary: "Ce apare pe hartă?",
    legendBody: "Fiecare punct este un fișier Markdown. Culorile indică folderele. Numărăm o singură trimitere în fiecare sens între două notițe. Debifează „Arată toate legăturile” pentru o vedere simplificată a hărților dense.",
    assistantLink: "Deschide Galaxia pentru AI ↗",
    inspectorAria: "Notița selectată",
    closeAria: "Închide detaliile",
    noteEyebrow: "NOTIȚĂ",
    openObsidian: "Deschide în Obsidian ↗",
    nativeError: "Deschide această cale direct în Obsidian.",
    outgoing: "Trimite către",
    incoming: "Menționată în",
    libraryBtn: "Bibliotecă",
    fitBtn: "Recentrează",
    refreshBtn: "Actualizează",
    hint: "Trage pentru rotire · Shift + trage pentru deplasare · Rotița pentru zoom · Selectează un punct pentru detalii",
    setupEyebrow: "NERVA / CONEXIUNI LOCALE",
    setupTitle: "Conectează Obsidian",
    setupIntroPrefix: "Alege folderul principal al vaultului, cel care conține directorul ",
    setupIntroSuffix: ". Nerva reține alegerea în profilul local și reconstruiește harta la pornire.",
    folderLabel: "Calea completă a folderului",
    folderPlaceholder: "Lipește calea din Explorer",
    consentLabel: " Include și notițele private și arhivele în această hartă locală.",
    setupPrivacy: "Nerva citește fișierele pentru a identifica legăturile. Harta arată numele, căile relative și legăturile. Nu modifică fișierele și nu extinde accesul AI. Textul se deschide în Obsidian.",
    disconnectBtn: "Deconectează",
    cancelBtn: "Închide",
    saveBtn: "Conectează",
    mapUnavailable: "Hartă indisponibilă",
    limits: (u, r) => `Am omis ${u} trimiteri fără o destinație clară. Numărul de fișiere al căror text nu a putut fi citit este ${r}. Folderele ascunse și legăturile de sistem sunt omise.`,
    errOwner: "Deschide Nerva ca proprietar pe acest calculator, apoi revino aici.",
    errVault: "Vault indisponibil. Verifică folderul în Conectare Obsidian.",
    connectPromptTitle: "Conectează un vault",
    connectPromptStatus: "Alege folderul Obsidian pentru a construi harta.",
    autoSync: "Sincronizare automată · ",
    loadFailed: "Nu pot încărca harta.",
    errConnectOwner: "Conectarea cere sesiunea locală a proprietarului.",
    errConnectPath: "Verifică dacă ai ales calea completă a unui folder local care conține .obsidian.",
    readingNotes: "Citesc notițele…",
    disconnected: "Deconectat.",
    firstLoadSlow: "Prima încărcare poate dura un minut pentru un vault mare.",
    connLost: "Conexiunea cu Nerva a fost întreruptă.",
  },
  en: {
    pageTitle: "Nerva Galaxy · Memory Galaxy",
    backAria: "Back to Nerva",
    heading: "Memory Galaxy",
    badge: "Local only",
    settings: "Connect Obsidian",
    spaceAria: "Notes map. Use search for keyboard navigation.",
    libraryAria: "Obsidian vault",
    noVault: "No vault connected",
    notesWord: " notes ",
    linksWord: " links",
    checking: "Checking connection…",
    allEdges: " Show all links",
    searchPlaceholder: "Search a note or folder",
    foldersUpper: "FOLDERS",
    folders: "Folders",
    showAll: "Show all",
    showMore: "Show more",
    vaultRoot: "Vault root",
    rootShort: "Root",
    results: "Results",
    legendSummary: "What appears on the map?",
    legendBody: "Each dot is a Markdown file. Colors indicate folders. One link is counted in each direction between two notes. Uncheck “Show all links” for a cleaner view on dense maps.",
    assistantLink: "Open AI Galaxy ↗",
    inspectorAria: "Selected note",
    closeAria: "Close details",
    noteEyebrow: "NOTE",
    openObsidian: "Open in Obsidian ↗",
    nativeError: "Open this path directly in Obsidian.",
    outgoing: "Links to",
    incoming: "Backlinks",
    libraryBtn: "Library",
    fitBtn: "Recenter",
    refreshBtn: "Refresh",
    hint: "Drag to orbit · Shift + drag to pan · Wheel to zoom · Select a dot for details",
    setupEyebrow: "NERVA / LOCAL CONNECTIONS",
    setupTitle: "Connect Obsidian",
    setupIntroPrefix: "Choose the main vault folder containing the ",
    setupIntroSuffix: " directory. Nerva remembers this choice in your local profile and rebuilds the map at startup.",
    folderLabel: "Full folder path",
    folderPlaceholder: "Paste the full folder path",
    consentLabel: " Also include private notes and archives in this local map.",
    setupPrivacy: "Nerva reads files to discover links. The map shows names, relative paths and links. It never modifies files or widens AI access. Note text opens in Obsidian.",
    disconnectBtn: "Disconnect",
    cancelBtn: "Close",
    saveBtn: "Connect",
    mapUnavailable: "Map unavailable",
    limits: (u, r) => `Omitted ${u} unresolved links. Unreadable files skipped: ${r}. Hidden folders and system links are omitted.`,
    errOwner: "Open Nerva as the owner on this computer, then return here.",
    errVault: "Vault unavailable. Check the folder in Connect Obsidian.",
    connectPromptTitle: "Connect a vault",
    connectPromptStatus: "Choose your Obsidian folder to build the map.",
    autoSync: "Auto-sync · ",
    loadFailed: "Unable to load map.",
    errConnectOwner: "Connecting requires the local owner session.",
    errConnectPath: "Check that you entered the full path to a local folder containing .obsidian.",
    readingNotes: "Reading notes…",
    disconnected: "Disconnected.",
    firstLoadSlow: "Initial load can take up to a minute for a large vault.",
    connLost: "Connection to Nerva was interrupted.",
  },
};

function detectLang() {
  try {
    const q = new URLSearchParams(location.search).get("lang");
    if (q === "en" || q === "ro") return q;
  } catch { /* ignore */ }
  try {
    const direct = localStorage.getItem("hud.lang");
    if (direct === "en" || direct === "ro") return direct;
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i);
      if (k && k.startsWith("hud.appearance.v")) {
        const parsed = JSON.parse(localStorage.getItem(k) || "{}");
        const pref = parsed?.preferences?.lang;
        if (pref === "en" || pref === "ro") return pref;
      }
    }
  } catch { /* ignore */ }
  return document.documentElement.lang === "en" ? "en" : "ro";
}

const $ = id => document.getElementById(id);
const LANG = detectLang();
const LOCALE = LANG === "en" ? "en-US" : "ro-RO";
// A text that a language lacks, or has blank, is the English one (H136).
const T = { ...I18N.en, ...Object.fromEntries(Object.entries(I18N[LANG]).filter(([, text]) => typeof text !== "string" || text.trim())) };

function setTrailingText(el, text) {
  if (!el) return;
  for (let i = el.childNodes.length - 1; i >= 0; i--) {
    if (el.childNodes[i].nodeType === 3) { el.childNodes[i].nodeValue = text; return; }
  }
  el.append(document.createTextNode(text));
}

function applyLocale() {
  document.documentElement.lang = LANG;
  if (!location.pathname.startsWith("/os/")) {
    const homeLink = document.querySelector("header .home");
    if (homeLink) homeLink.setAttribute("href", "./");
  }
  if (LANG === "ro") return;
  document.title = T.pageTitle;
  const home = document.querySelector("header .home");
  if (home) home.setAttribute("aria-label", T.backAria);
  const h1 = document.querySelector("header h1");
  if (h1) h1.textContent = T.heading;
  const badge = document.querySelector("header .badge");
  if (badge) badge.textContent = T.badge;
  if ($("settings")) $("settings").textContent = T.settings;
  if ($("space")) $("space").setAttribute("aria-label", T.spaceAria);
  if ($("library")) $("library").setAttribute("aria-label", T.libraryAria);
  if ($("vault")) $("vault").textContent = T.noVault;
  const stats = document.querySelector("#library .stats");
  if (stats) {
    const countEl = $("count"), linksEl = $("links");
    if (countEl?.nextSibling?.nodeType === 3) countEl.nextSibling.nodeValue = T.notesWord;
    if (linksEl?.nextSibling?.nodeType === 3) linksEl.nextSibling.nodeValue = T.linksWord;
  }
  if ($("state")) $("state").textContent = T.checking;
  setTrailingText(document.querySelector("label.edge-choice"), T.allEdges);
  if ($("search")) {
    $("search").setAttribute("placeholder", T.searchPlaceholder);
    $("search").setAttribute("aria-label", T.searchPlaceholder);
  }
  if ($("list-title")) $("list-title").textContent = T.foldersUpper;
  if ($("reset")) $("reset").textContent = T.showAll;
  const summary = document.querySelector("#explore details > summary");
  if (summary) summary.textContent = T.legendSummary;
  const legendP = document.querySelector("#explore details > p");
  if (legendP && legendP.id !== "limits") legendP.textContent = T.legendBody;
  const asst = document.querySelector("a.assistant");
  if (asst) asst.textContent = T.assistantLink;
  if ($("inspector")) $("inspector").setAttribute("aria-label", T.inspectorAria);
  if ($("close-note")) $("close-note").setAttribute("aria-label", T.closeAria);
  const inspEyebrow = document.querySelector("#inspector .eyebrow");
  if (inspEyebrow) inspEyebrow.textContent = T.noteEyebrow;
  if ($("open")) $("open").textContent = T.openObsidian;
  if ($("native-error")) $("native-error").textContent = T.nativeError;
  if ($("library-toggle")) $("library-toggle").textContent = T.libraryBtn;
  if ($("fit")) $("fit").textContent = T.fitBtn;
  if ($("refresh")) $("refresh").textContent = T.refreshBtn;
  if ($("hint")) $("hint").textContent = T.hint;
  const setupEyebrow = document.querySelector("#connect .eyebrow");
  if (setupEyebrow) setupEyebrow.textContent = T.setupEyebrow;
  if ($("setup-title")) $("setup-title").textContent = T.setupTitle;
  const connectPs = document.querySelectorAll("#connect > p:not(#problem)");
  if (connectPs[0]) {
    const code = connectPs[0].querySelector("code");
    if (code) connectPs[0].replaceChildren(document.createTextNode(T.setupIntroPrefix), code, document.createTextNode(T.setupIntroSuffix));
  }
  if (connectPs[1]) connectPs[1].textContent = T.setupPrivacy;
  const folderLabel = document.querySelector('label[for="folder"]');
  if (folderLabel) folderLabel.textContent = T.folderLabel;
  if ($("folder")) $("folder").setAttribute("placeholder", T.folderPlaceholder);
  setTrailingText(document.querySelector("label.consent"), T.consentLabel);
  if ($("disconnect")) $("disconnect").textContent = T.disconnectBtn;
  if ($("cancel")) $("cancel").textContent = T.cancelBtn;
  if ($("save")) $("save").textContent = T.saveBtn;
}

applyLocale();

const fmt = n => n.toLocaleString(LOCALE);
const title = path => path.split("/").pop().replace(/\.md$/i, "");
const folder = path => path.includes("/") ? path.split("/")[0] : "";
const fold = text => text.normalize("NFD").replace(/\p{M}/gu, "").toLowerCase();
const scene = createScene($("space"), index => choose(index, false));
let notes = [], incoming = [], outgoing = [], searchable = [], groups = new Map();
let vault = "", revision = "", selected = -1, filter = null, flat = false;
let running = false, generation = 0, first = true, saving = false;

function status(message, error = false) {
  $("state").textContent = message;
  $("state").dataset.error = String(error);
}

function library(show) {
  $("library").hidden = !show;
  $("library-toggle").setAttribute("aria-expanded", String(show));
}

function item(label, path, action, detail, count) {
  const button = document.createElement("button");
  button.className = "item";
  const dot = document.createElement("i");
  dot.style.backgroundColor = folderColor(path);
  const text = document.createElement("span");
  text.textContent = label;
  if (detail) {
    const sub = document.createElement("em");
    sub.textContent = detail;
    text.append(sub);
  }
  button.append(dot, text);
  if (count !== undefined) {
    const num = document.createElement("small");
    num.textContent = fmt(count);
    button.append(num);
  }
  button.addEventListener("click", action);
  return button;
}

function noteList(parent, indices) {
  let offset = 0;
  function more() {
    for (const i of indices.slice(offset, offset + 50)) {
      const path = notes[i];
      parent.append(item(title(path), path, () => {
        filter = null;
        $("search").value = "";
        showList();
        choose(i, true);
      }, path));
    }
    offset += 50;
    if (offset < indices.length) {
      const next = document.createElement("button");
      next.className = "text";
      next.textContent = T.showMore;
      next.onclick = () => { next.remove(); more(); };
      parent.append(next);
    }
  }
  more();
}

function showList() {
  const query = fold($("search").value.trim());
  const list = $("results");
  list.replaceChildren();
  list.scrollTop = 0;
  const all = !query && filter === null;
  $("reset").hidden = all;
  if (all) {
    $("list-title").textContent = T.folders;
    for (const [name, indices] of [...groups].sort(([a], [b]) => a.localeCompare(b, LANG))) {
      list.append(item(name || T.vaultRoot, notes[indices[0]], () => {
        filter = name;
        choose(-1);
        showList();
        scene.fit();
      }, "", indices.length));
    }
    scene.filter(null);
    return;
  }
  const indices = (filter === null ? notes.keys() : groups.get(filter) || []);
  const matches = Array.from(indices).filter(i => searchable[i].includes(query));
  $("list-title").textContent = (filter === null ? T.results : filter || T.rootShort) + " · " + fmt(matches.length);
  noteList(list, matches);
  scene.filter(matches);
}

function choose(index, focus = false) {
  selected = notes[index] ? index : -1;
  scene.select(selected, focus);
  $("neighbors").replaceChildren();
  $("open").removeAttribute("href");
  $("title").textContent = $("path").textContent = "";
  $("inspector").hidden = selected < 0;
  if (selected < 0) return;
  if (matchMedia("(max-width: 780px)").matches) library(false);
  const path = notes[selected];
  $("title").textContent = title(path);
  $("path").textContent = path;
  const uri = obsidianOpenUri({vault, file: path, readable: true});
  $("open").hidden = !uri;
  $("native-error").hidden = Boolean(uri);
  if (uri) $("open").href = uri;
  for (const [label, indices] of [[T.outgoing, outgoing[selected]], [T.incoming, incoming[selected]]]) {
    const heading = document.createElement("div");
    heading.className = "eyebrow";
    heading.textContent = label + " · " + fmt(indices.length);
    $("neighbors").append(heading);
    noteList($("neighbors"), indices);
  }
  $("neighbors").scrollTop = 0;
}

function clearMap() {
  vault = revision = "";
  notes = []; incoming = []; outgoing = []; searchable = []; groups = new Map();
  filter = null;
  $("search").value = "";
  $("results").replaceChildren();
  $("limits").textContent = "";
  $("explore").hidden = true;
  $("vault").textContent = T.mapUnavailable;
  $("count").textContent = $("links").textContent = "—";
  scene.setData([], []);
  choose(-1);
  library(true);
}

function display(data) {
  const previous = vault === data.vault ? notes[selected] : null;
  const initial = !revision || vault !== data.vault;
  if (initial) { filter = null; $("search").value = ""; }
  vault = data.vault;
  notes = data.notes;
  incoming = notes.map(() => []);
  outgoing = notes.map(() => []);
  for (const [a, b] of data.edges) {
    outgoing[a].push(b);
    incoming[b].push(a);
  }
  searchable = notes.map(fold);
  groups = new Map();
  notes.forEach((path, i) => {
    const name = folder(path);
    if (!groups.has(name)) groups.set(name, []);
    groups.get(name).push(i);
  });
  if (!groups.has(filter)) filter = null;
  $("vault").textContent = vault;
  $("count").textContent = fmt(notes.length);
  $("links").textContent = fmt(data.edges.length);
  $("limits").textContent = T.limits(fmt(data.unresolved), fmt(data.unreadable));
  $("explore").hidden = false;
  scene.setData(notes, data.edges);
  showList();
  choose(notes.indexOf(previous));
  if (initial) scene.fit();
  revision = data.revision;
}

function setup() {
  $("problem").textContent = "";
  $("connect").reset();
  if (!$("setup").open) $("setup").showModal();
}

async function refresh(force = false) {
  if (running || saving || (document.hidden && !force)) return;
  const current = generation;
  running = true;
  $("refresh").disabled = true;
  try {
    const query = revision && !force ? "?since=" + encodeURIComponent(revision) : "";
    const response = await apiGet("/local-map" + query);
    if (current !== generation) return;
    if (!response.ok) {
      $("disconnect").hidden = response.status !== 409;
      throw new Error([401, 403].includes(response.status) ? T.errOwner : T.errVault);
    }
    const data = await response.json();
    if (current !== generation) return;
    $("disconnect").hidden = !data.connected;
    if (!data.connected) {
      clearMap();
      $("vault").textContent = T.connectPromptTitle;
      status(T.connectPromptStatus);
      if (first) setup();
    } else {
      if (!data.unchanged) display(data);
      status(T.autoSync + new Date().toLocaleTimeString(LOCALE));
    }
    first = false;
  } catch (error) {
    if (current !== generation) return;
    clearMap();
    status(error.message || T.loadFailed, true);
  } finally {
    if (current === generation) {
      running = false;
      $("refresh").disabled = false;
    }
  }
}

async function configure(disconnect) {
  if (saving) return;
  saving = true;
  generation++;
  running = false;
  $("save").disabled = $("disconnect").disabled = true;
  $("problem").textContent = "";
  try {
    const folder = $("folder").value.trim().replace(/^"(.*)"$/, "$1");
    const response = await apiPost("/local-map", disconnect ? {disconnect: true} :
      {folder, includePrivate: $("consent").checked});
    if (!response.ok) {
      $("problem").textContent = [401, 403].includes(response.status) ? T.errConnectOwner : T.errConnectPath;
      return;
    }
    clearMap();
    first = false;
    $("connect").reset();
    $("setup").close();
    if (!disconnect) $("vault").textContent = T.readingNotes;
    status(disconnect ? T.disconnected : T.firstLoadSlow);
    history.replaceState(null, "", disconnect ? "?view=local" : location.pathname);
  } catch {
    $("problem").textContent = T.connLost;
  } finally {
    saving = false;
    $("save").disabled = $("disconnect").disabled = false;
    void refresh(true);
  }
}

$("connect").onsubmit = event => { event.preventDefault(); void configure(false); };
$("disconnect").onclick = () => void configure(true);
$("settings").onclick = setup;
$("cancel").onclick = () => $("setup").close();
$("library-toggle").onclick = () => library($("library").hidden);
$("refresh").onclick = () => void refresh(true);
$("fit").onclick = () => scene.fit();
$("all-edges").onchange = event => scene.showAllEdges(event.target.checked);
$("flat").onclick = () => {
  flat = !flat;
  scene.setFlat(flat);
  $("flat").setAttribute("aria-pressed", String(flat));
  $("flat").textContent = flat ? "3D" : "2D";
};
$("search").oninput = () => { choose(-1); showList(); };
$("reset").onclick = () => { filter = null; $("search").value = ""; showList(); scene.fit(); };
$("close-note").onclick = () => choose(-1);
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && !$("setup").open) choose(-1);
});
window.addEventListener("pagehide", () => {
  generation++;
  running = false;
  clearMap();
});
window.addEventListener("pageshow", () => void refresh(true));
document.addEventListener("visibilitychange", () => { if (!document.hidden) void refresh(); });
setInterval(() => void refresh(), 10000);
void refresh(true);
