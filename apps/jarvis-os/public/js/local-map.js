import { apiGet, apiPost } from "./api.js";
import { createScene, folderColor } from "./local-map-scene.js";
import { obsidianOpenUri } from "./obsidian-source.js";

const $ = id => document.getElementById(id);
const fmt = n => n.toLocaleString("ro-RO");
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
      next.textContent = "Mai multe";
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
    $("list-title").textContent = "Foldere";
    for (const [name, indices] of [...groups].sort(([a], [b]) => a.localeCompare(b, "ro"))) {
      list.append(item(name || "Rădăcina vaultului", notes[indices[0]], () => {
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
  $("list-title").textContent = (filter === null ? "Rezultate" : filter || "Rădăcină") + " · " + fmt(matches.length);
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
  for (const [label, indices] of [["Trimite către", outgoing[selected]], ["Menționată în", incoming[selected]]]) {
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
  $("vault").textContent = "Hartă indisponibilă";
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
  $("limits").textContent = "Am omis " + fmt(data.unresolved) +
    " trimiteri fără o destinație clară. Numărul de fișiere al căror text nu a putut fi citit este " +
    fmt(data.unreadable) + ". Folderele ascunse și legăturile de sistem sunt omise.";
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
      throw new Error([401, 403].includes(response.status) ?
        "Deschide Nerva ca proprietar pe acest calculator, apoi revino aici." :
        "Vault indisponibil. Verifică folderul în Conectare Obsidian.");
    }
    const data = await response.json();
    if (current !== generation) return;
    $("disconnect").hidden = !data.connected;
    if (!data.connected) {
      clearMap();
      $("vault").textContent = "Conectează un vault";
      status("Alege folderul Obsidian pentru a construi harta.");
      if (first) setup();
    } else {
      if (!data.unchanged) display(data);
      status("Sincronizare automată · " + new Date().toLocaleTimeString("ro-RO"));
    }
    first = false;
  } catch (error) {
    if (current !== generation) return;
    clearMap();
    status(error.message || "Nu pot încărca harta.", true);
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
      $("problem").textContent = [401, 403].includes(response.status) ?
        "Conectarea cere sesiunea locală a proprietarului." :
        "Verifică dacă ai ales calea completă a unui folder local care conține .obsidian.";
      return;
    }
    clearMap();
    first = false;
    $("connect").reset();
    $("setup").close();
    if (!disconnect) $("vault").textContent = "Citesc notițele…";
    status(disconnect ? "Deconectat." : "Prima încărcare poate dura un minut pentru un vault mare.");
    history.replaceState(null, "", disconnect ? "?view=local" : location.pathname);
  } catch {
    $("problem").textContent = "Conexiunea cu Nerva a fost întreruptă.";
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
