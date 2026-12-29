/**
 * One seam between the interface and whichever backend serves it.
 *
 * - Standalone (`server.py`, port 4719): the app's own `/api/*` routes.
 * - Nerva hub (`/os` on the hub, port 8080): the hub injects
 *   `<meta name="jarvis-os-hub" content="<base path>">`. Vault routes then live under
 *   `/api/os/*`, chat goes through the hub's own `/chat` (orchestrator, guards and
 *   approval gates), and speech through the hub's `/tts`.
 */

const hubMeta = document.querySelector('meta[name="jarvis-os-hub"]');

/** True when the page is served by the Nerva hub rather than the standalone server. */
export const HUB = hubMeta !== null;

const HUB_ROOT = HUB ? (hubMeta.getAttribute("content") || "").replace(/\/+$/, "") : "";

/** Build a same-origin hub page URL using the injected deployment base path. */
export function hubPageUrl(path) {
  return HUB_ROOT + path;
}

// Hub routes are written out in full: the hub's route-coverage gate looks for each one.
const HUB_ROUTES = {
  "/local-map": "/api/os/local-map",
  "/status": "/api/os/status",
  "/brain": "/api/os/brain",
  "/brain/note": "/api/os/brain/note",
  "/brain/retrieve": "/api/os/brain/retrieve",
  "/brain/reindex": "/api/os/brain/reindex",
  "/brain/capture": "/api/os/brain/capture",
  "/workshop/edit": "/api/os/workshop/edit",
  "/workshop/projects": "/api/os/workshop/projects",
  "/workshop/project": "/api/os/workshop/project",
};

function apiUrl(path) {
  if (!HUB) return `/api${path}`;
  const [name, query] = path.split("?");
  const route = HUB_ROUTES[name];
  // Provider config and CLI sign-in exist only on the standalone server.
  if (!route) throw new Error(`"${name}" is not available when served by the hub`);
  return HUB_ROOT + route + (query ? `?${query}` : "");
}

function authHeaders() {
  if (!HUB) return {};
  // Same key the hub's own HUD stores the user token under (agents/web/static/auth.js).
  let token = "";
  try {
    token = localStorage.getItem("hud.user_token") || "";
  } catch (_) {
    /* storage unavailable: a localhost hub needs no token */
  }
  return token ? { "X-User-Token": token } : {};
}

// An owner signed in through the hub's browser session (cookie, no stored token) must echo
// the session's CSRF token on every write; the hub refuses cookie-authenticated POSTs without it.
let csrfToken = null;

async function loadCsrfToken(force = false) {
  if (csrfToken !== null && !force) return csrfToken;
  csrfToken = "";
  try {
    const res = await fetch(`${HUB_ROOT}/api/auth/session`, {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    });
    if (res.ok) {
      const session = await res.json();
      csrfToken = session && session.signed_in ? session.csrf || "" : "";
    }
  } catch (_) {
    /* no session to read: a localhost hub needs none */
  }
  return csrfToken;
}

// The local map is for the owner alone. A hub on this machine with an owner token set knows the
// owner by a browser session or by that token, which its HUD keeps under this key. The map is
// asked without it first; the token goes to the map's own route, and to no other.
let ownerToken = "";       // the one the map answered to
let refusedOwnerToken = "";

async function askLocalMap(ask) {
  let saved = "";
  try {
    saved = localStorage.getItem("hud.admin_token") || "";
  } catch (_) {
    /* storage unavailable: no token to offer */
  }
  if (saved !== ownerToken) ownerToken = "";   // taken out of this browser, or replaced
  const res = await ask(ownerToken ? { "X-Admin-Token": ownerToken } : {});
  if (!HUB || ![401, 403].includes(res.status)) return res;
  if (!saved || saved === ownerToken || saved === refusedOwnerToken) return res;
  const second = await ask({ "X-Admin-Token": saved });
  if ([401, 403].includes(second.status)) refusedOwnerToken = saved;
  else ownerToken = saved;
  return second;
}

const isLocalMap = path => path.split("?")[0] === "/local-map";

async function postJson(url, body, retried = false, owner = {}) {
  const headers = { "Content-Type": "application/json", ...authHeaders(), ...owner };
  // Sent only when no header credential rides along, as the hub's own client does.
  if (HUB && !headers["X-User-Token"] && !headers["X-Admin-Token"]) {
    const csrf = await loadCsrfToken();
    if (csrf) headers["X-CSRF-Token"] = csrf;
  }
  const res = await fetch(url, {
    method: "POST",
    credentials: "same-origin",
    headers,
    body: JSON.stringify(body ?? {}),
  });
  // A stale token (the session was re-opened in another tab) is re-read once.
  if (HUB && res.status === 403 && !retried && headers["X-CSRF-Token"]) {
    let detail = "";
    try {
      detail = String((await res.clone().json()).detail || "");
    } catch (_) {
      /* not a JSON refusal */
    }
    if (detail.startsWith("csrf") && (await loadCsrfToken(true))) return postJson(url, body, true, owner);
  }
  return res;
}

/** GET a vault/status route, e.g. `apiGet("/brain?reindex=1")`. */
export function apiGet(path) {
  const url = apiUrl(path);
  const ask = (owner = {}) => fetch(url, { headers: { ...authHeaders(), ...owner } });
  return isLocalMap(path) ? askLocalMap(ask) : ask();
}

/** POST a vault/config route, e.g. `apiPost("/brain/capture", {...})`. */
export function apiPost(path, body) {
  const ask = (owner = {}) => postJson(apiUrl(path), body, false, owner);
  return isLocalMap(path) ? askLocalMap(ask) : ask();
}

/**
 * Ask the assistant. Resolves to `{ reply, action, provider }`, or `null` when the
 * backend has no answer and the caller should fall back to a local galaxy search.
 */
export async function chat({ prompt, brain, context }) {
  if (!HUB) {
    const res = await apiPost("/chat", { prompt, brain, context });
    const data = await res.json();
    return data && data.reply && data.mode !== "local" ? data : null;
  }

  // The owner's choice applies to one AI message, including one sent by voice.
  const choice = document.getElementById("vault-grounding");
  let grounding = { attachments: [], focus: null };
  if (choice?.checked) {
    choice.checked = false;
    const res = await apiGet(`/brain/retrieve?q=${encodeURIComponent(prompt)}`);
    if (!res.ok) throw new Error("Could not check vault notes");
    grounding = await res.json();
    if (grounding?.ok !== true || !Array.isArray(grounding.attachments)) throw new Error("Could not check vault notes");
  }

  const body = { message: prompt.slice(0, 4096) };
  if (Array.isArray(grounding.attachments) && grounding.attachments.length) {
    body.attachments = grounding.attachments;
  }
  // This window speaks the reply, so the hub asks the model for words and not for formatting (H388).
  // It shows no question of an agent, so the hub must not wait here for an answer.
  const res = await postJson(`${HUB_ROOT}/chat`, body, false, { "X-Nerva-Spoken": "1", "X-Nerva-Pending": "none" });
  if (!res.ok) {
    throw new Error(`hub chat answered ${res.status}`);
  }
  const data = await res.json();
  if (!data || !data.reply) return null;

  // This window draws no files; the hub keeps them with the conversation (H580).
  const attached = (Array.isArray(data.attachments) ? data.attachments : []).map(file => file.name).join(", ");
  const refused = (Array.isArray(data.notices) ? data.notices : [])
    .filter(notice => notice.code === "attachment_refused").map(notice => notice.text);
  const said = [data.reply, ...(attached ? [`Attached: ${attached}. Open this conversation in Nerva's console to see or save it.`] : []),
    ...refused].join("\n\n");
  const focusGalaxy = grounding.focus && context && context.activeView === "galaxy";
  return {
    reply: said,
    action: focusGalaxy
      ? { type: "focus_hub", params: { query: grounding.focus } }
      : { type: "none", params: {} },
    provider: "nerva hub",
    vaultSources: grounding.attachments.map(note => note.name),
  };
}

/**
 * Synthesize speech. Resolves to an audio `Response`, or `null` when the caller should
 * use the browser's own speech synthesis.
 */
export async function tts(text) {
  const res = HUB
    ? await postJson(`${HUB_ROOT}/tts`, { text: text.slice(0, 4096), lang: /[ăâîșț]/i.test(text) ? "ro" : "en" })
    : await apiPost("/tts", { text });
  const ctype = res.headers.get("Content-Type") || "";
  return res.ok && res.status === 200 && ctype.startsWith("audio/") ? res : null;
}

/**
 * In hub mode the provider chain, API keys and vault paths belong to the hub, so the
 * standalone-only settings are hidden instead of offering controls that do nothing.
 */
export function applyBackendMode() {
  if (!HUB) return;
  document.body.dataset.backend = "hub";
  document.getElementById("local-map-link").hidden = false;
  document.getElementById("local-map-settings").hidden = false;
  const hubChat = document.getElementById("hub-chat-link");
  hubChat.href = HUB_ROOT + "/v2/chat";
  hubChat.hidden = false;
  const cockpit = document.getElementById("hub-cockpit-link");
  cockpit.href = HUB_ROOT + "/v2/cockpit";
  cockpit.hidden = false;
  const mobileHome = document.getElementById("mobile-home-link");
  mobileHome.href = HUB_ROOT + "/v2/cockpit";
  mobileHome.hidden = false;
  document.getElementById("vault-grounding-choice").hidden = false;
  for (const el of document.querySelectorAll("[data-standalone-only]")) {
    el.hidden = true;
  }
  for (const id of ["cfg-vault-path", "cfg-nerva-path"]) {
    const input = document.getElementById(id);
    if (input) input.readOnly = true;
  }
}
