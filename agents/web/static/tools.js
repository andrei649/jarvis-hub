'use strict';
/* tools.js — the Console: a full-screen overlay that is the discoverable home
   for every backend feature (HUD redesign #6). Opened from the ▦ button / ⌘K.
   Each tool is a compact panel that calls existing endpoints. h/useState etc.
   are global lexical bindings from components.js; api()/adminFetch() from console.js. */

(function () {

  /* ── shared hooks/widgets ──────────────────────────────────────────────── */
  function useApi(url, auto, admin) {
    const _s = useState({ loading: !!auto }), s = _s[0], set = _s[1];
    // reload(true) is a quiet re-read (H277 re-poll): the panel keeps what it shows while it
    // asks, and a failed quiet read leaves it as it was.
    const reload = useCallback(function (quiet) {
      if (quiet !== true) set({ loading: true });
      (admin ? adminFetch : api)(url).then(function (d) { set({ data: d }); }).catch(function (e) { if (quiet !== true) set({ err: String(e) }); });
    }, [url, admin]);
    useEffect(function () { if (auto) reload(); }, [url]);
    return [s, reload];
  }

  function Tool(title, hint, body, actions) {
    return h('div', { className: 'tool' },
      h('div', { className: 'tool-head' },
        h('div', null, h('div', { className: 'tool-title' }, title),
          hint && h('div', { className: 'tool-hint' }, hint)),
        h('div', { className: 'tool-actions' }, actions)),
      h('div', { className: 'tool-body' }, body));
  }
  function Btn(label, onClick, kind) { return h('button', { className: 'tool-btn ' + (kind || ''), onClick: onClick }, label); }
  function Pre(obj) { return h('pre', { className: 'tool-pre' }, typeof obj === 'string' ? obj : JSON.stringify(obj, null, 2)); }
  function Empty(msg) { return h('div', { className: 'tool-empty' }, msg || 'No data yet.'); }
  function Err(e) { return h('div', { className: 'tool-err' }, '⚠ ' + e); }

  /* ── Observability ─────────────────────────────────────────────────────── */
  function HealthPanel() {
    const _ = useApi('/api/health/components', true), s = _[0], reload = _[1];
    let body;
    if (s.err) body = Err(s.err); else if (s.loading) body = Empty('Loading…');
    else body = h('div', null,
      h('div', { className: 'tool-stat' }, s.data.summary),
      h('div', { className: 'tool-grid2' }, Object.entries(s.data.components || {}).map(function (kv) {
        return h('div', { key: kv[0], className: 'tool-chip ' + (kv[1] === 'ok' ? 'ok' : 'bad') }, kv[0] + ' · ' + kv[1]);
      })));
    return Tool('Component Health', 'Which optional components initialized', body, Btn('↻', reload));
  }

  function QualityPanel() {
    const _ = useApi('/api/quality', true), s = _[0], reload = _[1];
    const _t = useState(''), thr = _t[0], setThr = _t[1];
    function setThreshold() {
      adminFetch('/api/quality/threshold', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ threshold: parseFloat(thr) }) })
        .then(reload).catch(function (e) { alert(e.message); });
    }
    let body;
    if (s.err) body = Err(s.err); else if (s.loading) body = Empty('Loading…');
    else body = h('div', null, Pre(s.data.stats || {}),
      s.data.alert && s.data.alert.alerting && h('div', { className: 'tool-err' }, 'ALERT: avg below threshold'));
    return Tool('Live Quality Monitor', 'Rolling per-request quality + alert', body,
      h('div', { className: 'tool-actions' },
        h('input', { className: 'tool-input', style: { width: '70px' }, placeholder: 'thr', value: thr, onChange: function (e) { setThr(e.target.value); } }),
        Btn('Set threshold', setThreshold, 'admin'), Btn('↻', reload)));
  }

  function ReviewPanel() {
    const _ = useApi('/api/review/queue?status=pending', true), s = _[0], reload = _[1];
    function vote(id, verdict) {
      api('/api/review/' + id + '/vote', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ verdict: verdict }) }).then(reload).catch(function (e) { alert(e); });
    }
    let body;
    if (s.err) body = Err(s.err); else if (s.loading) body = Empty('Loading…');
    else { const items = (s.data.items || []); body = items.length ? items.map(function (it) {
      return h('div', { key: it.id, className: 'tool-card' },
        h('div', { className: 'tool-card-text' }, (it.text_preview || '(no preview)') + ' · score ' + (it.score == null ? '—' : it.score)),
        h('div', { className: 'tool-actions' }, Btn('👍', function () { vote(it.id, 'up'); }), Btn('👎', function () { vote(it.id, 'down'); })));
    }) : Empty('Review queue empty.'); }
    return Tool('Human Review Queue', 'Flagged traces → rubric vote → dataset', body, Btn('↻', reload));
  }

  // H277 — the approval judge's opinion: a separate, muted, clearly-labelled line under the
  // summary, never beside the buttons. Asymmetric on purpose: a high score is flagged, a low
  // one is plain text — never green, never a check mark, never "safe". The buttons never
  // read it. The text is a model's output from untrusted arguments; React escapes it, and it
  // sits in its own italic span between typographic quotes the hub strips from it, so it can
  // never close the quote and continue in the HUD's own voice (review F1).
  const JUDGE_POLL_MS = 3000;
  const JUDGE_HIGH = 70;
  const JUDGE_FLAGGED = '⚠ the arguments contain instruction-like text — the model opinion below may have been manipulated';
  function judgeLines(a, status) {
    const muted = { opacity: 0.7, fontSize: '12px' };
    const warn = { color: 'var(--amber-warn)', fontSize: '12px' };
    const j = a.judge;
    if (!j) {
      if (!status || !status.configured || a.tool === 'skill.patch_proposal') return null;
      const waiting = a.judge_pending === true;
      return h('div', { className: 'tool-card-text judge-opinion', style: muted }, waiting ? 'Model opinion: pending…' : 'Model opinion: not available');
    }
    const who = j.judge || {};
    const high = Number(j.score) >= JUDGE_HIGH;
    return h('div', { className: 'judge-opinion' },
      (j.flags && j.flags.length) ? h('div', { className: 'tool-card-text judge-flag', style: warn }, JUDGE_FLAGGED) : null,
      h('div', { className: 'tool-card-text judge-score' + (high ? ' judge-high' : ''), style: high ? warn : muted },
        'Model opinion (' + (who.provider || '?') + ' · ' + (who.model || '?') + ', ' + (who.local ? 'local' : 'remote') + ') — risk ' + j.score + '/100' +
          (j.truncated ? ' (judged on a shortened copy)' : '') + ': “',
        h('span', { className: 'judge-why', style: { fontStyle: 'italic' } }, j.rationale || ''),
        '” · advisory only, it decides nothing'));
  }

  function ActionsPanel() {
    const _ = useApi('/api/actions/pending', true), s = _[0], reload = _[1];
    const _r = useState({}), reasons = _r[0], setReasons = _r[1];
    // The per-item runtime flag covers both queued and running judgements. Give each card
    // the full 32-item/two-slot queue budget, measured from its first pending observation.
    // Retain deadlines through refresh/loading and pending-state changes; only removal resets.
    const polls = useRef({});   // card id -> wall-clock deadline
    useEffect(function () {
      const d = s.data;
      if (!d) return undefined; // an unrelated non-quiet refresh must not restart budgets
      const js = d.judge, seen = polls.current, next = {};
      const timeout = Number(js && js.timeout);
      const budget = (17 * (timeout > 0 && Number.isFinite(timeout) ? timeout : 20) + 5) * 1000;
      const now = Date.now();
      const waiting = [];
      (d.actions || []).forEach(function (a) {
        if (Object.prototype.hasOwnProperty.call(seen, a.id)) next[a.id] = seen[a.id];
        if (a.judge_pending === true && !a.judge && a.tool !== 'skill.patch_proposal') {
          if (!Object.prototype.hasOwnProperty.call(next, a.id)) next[a.id] = now + budget;
          if (next[a.id] > now) waiting.push(a.id);
        }
      });
      polls.current = next;
      if (!js || !js.configured || !waiting.length) return undefined;
      const remaining = Math.max.apply(null, waiting.map(function (id) { return next[id] - now; }));
      const t = setTimeout(function () {
        // A timer delayed by browser throttling must not send a read past the hard cap.
        if (waiting.some(function (id) { return polls.current[id] > Date.now(); })) reload(true);
      }, Math.min(JUDGE_POLL_MS, remaining));
      return function () { clearTimeout(t); };
    }, [s.data]);
    // H318 (review-H318b M-2): a skill change is shown with its whole diff, built by the hub
    // from the proposal ledger (never from the card's own args), before Approve.
    const _c = useApi('/api/skills/proposals', true, true), changes = _c[0], reloadChanges = _c[1];
    const byCard = {}, owned = {};
    ((changes.data && changes.data.proposals) || []).forEach(function (p) { if (p.card) byCard[p.card] = p; });
    // Every pending proposal's card, the page's and beyond it (review-H318d m-4).
    ((changes.data && changes.data.cards) || []).forEach(function (c) { owned[c] = true; });
    function decide(id, ok) {
      const body = { approved: ok }, reason = (reasons[id] || '').trim();
      if (reason) body.reason = reason;
      adminFetch('/api/actions/' + id + '/decide', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then(function () {
        setReasons(function (previous) { const next = Object.assign({}, previous); delete next[id]; return next; });
        reload(); reloadChanges();
      }).catch(function (e) { alert(e.message); });
    }
    function rejectGroup(group) {
      const body = { snapshot: group.snapshot, member_ids: group.member_ids };
      const reason = (reasons[group.leader_id] || '').trim();
      if (reason) body.reason = reason;
      adminFetch('/api/actions/groups/' + encodeURIComponent(group.id) + '/reject', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
      }).then(function () {
        setReasons(function (previous) {
          const next = Object.assign({}, previous);
          group.member_ids.forEach(function (id) { delete next[id]; });
          return next;
        });
        reload(); reloadChanges();
      }).catch(function (e) { alert(e.message); });
    }
    // Only once the proposals answered can a card be said not to be one's own: while they
    // load, or when the fetch failed, the panel says so and Approve waits (review-H318c m-2).
    function unknownYet() { return changes.loading || !!changes.err || !changes.data; }
    // The proposals call may re-bind a lost card: the action list is re-read once it answers,
    // so the new card shows and a withdrawn one goes (review-H318d n-6).
    const seenChanges = useRef(null);
    useEffect(function () { if (changes.data && seenChanges.current !== changes.data) { seenChanges.current = changes.data; reload(); } }, [changes.data]);
    // A change the hub will refuse (a bundled skill, a rename) offers Reject only (n-7).
    function refused(p) { return (p.flags || []).some(function (f) { return /bundled skill|renames the skill/.test(f); }); }
    function skillChange(a) {
      if (a.tool !== 'skill.patch_proposal') return null;
      if (unknownYet()) return h('div', { className: 'tool-card-text' }, changes.err ? '⚠ the proposed change could not be loaded: ' + changes.err : 'Loading the proposed change…');
      const p = byCard[a.id];
      if (!p && owned[a.id]) return h('div', { className: 'tool-card-text' }, 'This change is beyond the page loaded here: decide the ones above first, then reload to read it.');
      if (!p) return h('div', { className: 'tool-card-text' }, 'No change is shown for this card here, so it cannot be approved from this panel; reject it, or reload to read it.');
      return h('div', null,
        (p.flags || []).concat(p.drifted ? ['the skill changed since: approving applies nothing'] : []).map(function (f) { return h('div', { key: f, className: 'tool-card-text' }, '⚠ ' + f); }),
        h('pre', { className: 'tool-diff', style: { whiteSpace: 'pre-wrap', maxHeight: '320px', overflow: 'auto' } }, p.diff || '(no change)'));
    }
    let body;
    if (s.err) body = Err(s.err); else if (s.loading) body = Empty('Loading…');
    else {
      const acts = (s.data.actions || []), leaders = {}, followers = {}, ids = new Set(acts.map(function (a) { return a.id; }));
      (s.data.groups || []).forEach(function (group) {
        const members = group.member_ids;
        // An incomplete projection must never hide a card the owner can still decide.
        if (!Array.isArray(members) || members.length < 2 || members.length !== group.count
            || new Set(members).size !== members.length || !members.includes(group.leader_id)
            || !members.every(function (id) { return ids.has(id); })) return;
        leaders[group.leader_id] = group;
        members.forEach(function (id) { if (id !== group.leader_id) followers[id] = true; });
      });
      body = acts.length ? acts.filter(function (a) { return !followers[a.id]; }).map(function (a) {
      const group = leaders[a.id];
      return h('div', { key: a.id, className: 'tool-card' },
        h('div', { className: 'tool-card-text' }, (a.summary || a.tool) + (a.preview && a.preview.irreversible ? ' · ⚠ irreversible' : '')),
        group && h('div', { className: 'tool-card-text' }, group.count + ' matching requests · approval applies only to this request; the next remains pending.'),
        judgeLines(a, s.data.judge),
        skillChange(a),
        h('textarea', { 'aria-label': 'Your decision reason for ' + (a.summary || a.tool),
          placeholder: 'Your decision reason (optional)', maxLength: 280, value: reasons[a.id] || '',
          onChange: function (event) { const value = event.target.value; setReasons(function (previous) {
            return Object.assign({}, previous, { [a.id]: value });
          }); } }),
        h('div', { className: 'tool-actions' },
          (a.tool === 'skill.patch_proposal' && (unknownYet() || !byCard[a.id] || refused(byCard[a.id])))
            ? h('button', { className: 'tool-btn ok', disabled: true }, 'Approve')
            : Btn(group ? 'Approve once' : 'Approve', function () { decide(a.id, true); }, 'ok'),
          Btn('Reject', function () { decide(a.id, false); }, 'bad'),
          group && Btn('Reject group', function () { rejectGroup(group); }, 'bad')));
    }) : Empty('No pending tool-calls.'); }
    return Tool('Action Approvals', 'Pending tool-calls (admin)', body, Btn('↻', function () { reload(); reloadChanges(); }));
  }

  /* ── Arena ─────────────────────────────────────────────────────────────── */
  function ArenaPanel(props) {
    const _q = useState(''), q = _q[0], setQ = _q[1];
    const _ag = useState(''), agStr = _ag[0], setAg = _ag[1];
    const _m = useState(null), match = _m[0], setMatch = _m[1];
    const _lb = useApi('/api/arena/leaderboard', true), lb = _lb[0], reloadLb = _lb[1];
    function run() {
      const agentsList = agStr.split(',').map(function (x) { return x.trim(); }).filter(Boolean);
      if (!q || agentsList.length < 2) { alert('Enter a query and ≥2 agent ids (comma-separated).'); return; }
      api('/api/arena/run', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ query: q, agents: agentsList }) })
        .then(function (d) { setMatch(d.match); }).catch(function (e) { alert(e); });
    }
    function vote(label) {
      api('/api/arena/vote', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ match_id: match.id, winner: label }) })
        .then(function (d) { setMatch(d.match); reloadLb(); }).catch(function (e) { alert(e); });
    }
    const body = h('div', null,
      h('div', { className: 'tool-form' },
        h('input', { className: 'tool-input', placeholder: 'query', value: q, onChange: function (e) { setQ(e.target.value); } }),
        h('input', { className: 'tool-input', placeholder: 'agent ids, comma-sep (≥2)', value: agStr, onChange: function (e) { setAg(e.target.value); } }),
        Btn('Run blind match', run, 'ok')),
      match && h('div', { className: 'tool-card' },
        match.entries.map(function (en) {
          return h('div', { key: en.label, className: 'tool-card' },
            h('b', null, en.label + ': '), h('span', null, (en.response || '').slice(0, 240)),
            !match.voted && h('div', null, Btn('Vote ' + en.label, function () { vote(en.label); })));
        }),
        match.voted && h('div', { className: 'tool-stat' }, 'Winner revealed: ' + (match.winner_model || match.winner_label))),
      h('div', { className: 'tool-group-title' }, 'Leaderboard'),
      lb.data ? Pre((lb.data.leaderboard || []).map(function (r) { return r.model + '  elo ' + r.elo + '  win% ' + (r.win_rate == null ? '—' : r.win_rate); }).join('\n') || '(empty)') : Empty('…'));
    return Tool('Model Arena', 'Blind compare 2+ agents → vote → ELO', body, Btn('↻', reloadLb));
  }

  /* ── Workspace: Notes + Rooms ──────────────────────────────────────────── */
  function NotesPanel() {
    const _ = useApi('/api/notes', true), s = _[0], reload = _[1];
    const _x = useState(null), edit = _x[0], setEdit = _x[1];
    const content = edit == null ? (s.data ? s.data.content : '') : edit;
    function save() { api('/api/notes', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ content: content }) }).then(function () { setEdit(null); reload(); }).catch(function (e) { alert(e); }); }
    function rewrite() { api('/api/notes/rewrite', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ save: true }) }).then(function (d) { setEdit(d.rewritten); reload(); }).catch(function (e) { alert(e); }); }
    const body = s.err ? Err(s.err) : h('textarea', { className: 'tool-input', style: { width: '100%', minHeight: '160px' }, value: content, onChange: function (e) { setEdit(e.target.value); } });
    return Tool('Conversation Notes', 'Persistent context injected into every turn', body,
      h('div', { className: 'tool-actions' }, Btn('Save', save, 'ok'), Btn('Rewrite with AI', rewrite), Btn('↻', reload)));
  }

  function RoomsPanel() {
    const _ = useApi('/api/rooms', true), s = _[0], reload = _[1];
    const _n = useState(''), name = _n[0], setName = _n[1];
    const _sel = useState(null), sel = _sel[0], setSel = _sel[1];
    const _h = useState([]), hist = _h[0], setHist = _h[1];
    const _m = useState(''), msg = _m[0], setMsg = _m[1];
    function create() { if (!name) return; api('/api/rooms', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: name }) }).then(function () { setName(''); reload(); }).catch(function (e) { alert(e); }); }
    function openRoom(r) { setSel(r); api('/api/rooms/' + r.id + '/history').then(function (d) { setHist(d.history || []); }).catch(function () {}); }
    function send() { if (!sel || !msg) return; api('/api/rooms/' + sel.id + '/message', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ message: msg }) }).then(function () { setMsg(''); openRoom(sel); }).catch(function (e) { alert(e); }); }
    const rooms = s.data ? (s.data.rooms || []) : [];
    const body = h('div', null,
      h('div', { className: 'tool-form' }, h('input', { className: 'tool-input', placeholder: 'new room name', value: name, onChange: function (e) { setName(e.target.value); } }), Btn('Create', create, 'ok')),
      rooms.length ? rooms.map(function (r) { return h('button', { key: r.id, className: 'console-link ' + (sel && sel.id === r.id ? 'is-active' : ''), onClick: function () { openRoom(r); } }, '# ' + r.name); }) : Empty('No rooms yet.'),
      sel && h('div', { className: 'tool-card' },
        h('div', { className: 'tool-group-title' }, '# ' + sel.name + ' · @mention an agent'),
        hist.map(function (m, i) { return h('div', { key: i, className: 'tool-card-text' }, (m.role === 'user' ? 'you' : (m.agent || 'jarvis')) + ': ' + m.text); }),
        h('div', { className: 'tool-form' }, h('input', { className: 'tool-input', placeholder: 'message (@agent …)', value: msg, onChange: function (e) { setMsg(e.target.value); } }), Btn('Send', send, 'ok'))));
    return Tool('Chat Rooms', 'Themed channels · @mention agents', body, Btn('↻', reload));
  }

  /* ── Autonomy: schedule, dry-run, escalation, learning ─────────────────── */
  function SchedulePanel() {
    const _r = useState(null), res = _r[0], setRes = _r[1];
    const _t = useState(''), text = _t[0], setText = _t[1];
    function parse() { fetch('/api/schedule/parse', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text: text }) }).then(function (r) { return r.json(); }).then(setRes).catch(function (e) { setRes({ error: String(e) }); }); }
    const body = h('div', null,
      h('div', { className: 'tool-form' }, h('input', { className: 'tool-input', placeholder: 'e.g. every weekday at 7am', value: text, onChange: function (e) { setText(e.target.value); } }), Btn('Parse → cron', parse, 'ok')),
      res && (res.ok ? h('div', { className: 'tool-stat' }, res.cron + '   (' + res.description + ')') : Err(res.error || 'unparseable')));
    return Tool('NL Scheduling', 'Plain language → cron', body, null);
  }

  function DryRunPanel() {
    const _k = useState('send_email'), kind = _k[0], setKind = _k[1];
    const _t = useState('Reply to Bob'), title = _t[0], setTitle = _t[1];
    const _r = useState(null), res = _r[0], setRes = _r[1];
    function preview() { fetch('/api/autonomy/preview', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ kind: kind, title: title, payload: {} }) }).then(function (r) { return r.json(); }).then(setRes).catch(function (e) { setRes({ error: String(e) }); }); }
    const body = h('div', null,
      h('div', { className: 'tool-form' },
        h('input', { className: 'tool-input', placeholder: 'action kind', value: kind, onChange: function (e) { setKind(e.target.value); } }),
        h('input', { className: 'tool-input', placeholder: 'title', value: title, onChange: function (e) { setTitle(e.target.value); } }),
        Btn('Preview', preview, 'ok')),
      res && Pre(res));
    return Tool('Dry-Run Preview', 'What an action WOULD do + irreversibility', body, null);
  }

  function EscalationPanel() {
    const _ = useApi('/api/autonomy/escalation/targets', true), s = _[0], reload = _[1];
    const _m = useState(''), msg = _m[0], setMsg = _m[1];
    function send() { adminFetch('/api/autonomy/escalate', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ message: msg }) }).then(function (d) { alert('delivered: ' + ((d.delivered || []).join(', ') || 'none')); }).catch(function (e) { alert(e.message); }); }
    const body = h('div', null,
      s.data && h('div', { className: 'tool-stat' }, 'targets: ' + ((s.data.targets || []).join(', ') || 'none')),
      h('div', { className: 'tool-form' }, h('input', { className: 'tool-input', placeholder: 'escalation message', value: msg, onChange: function (e) { setMsg(e.target.value); } }), Btn('Escalate', send, 'admin')));
    return Tool('Escalation', 'Deliver to governed channels (admin)', body, Btn('↻', reload));
  }

  function LearningPanel() {
    const _r = useState(null), res = _r[0], setRes = _r[1];
    function propose() { adminFetch('/api/learning/propose', { method: 'POST' }).then(setRes).catch(function (e) { alert(e.message); }); }
    const body = h('div', null,
      Btn('Propose promotions now', propose, 'admin'),
      res && h('div', { className: 'tool-card' }, 'Proposed ' + (res.count || 0) + ' promotion(s) → decision inbox.', Pre(res.proposed || [])));
    return Tool('Learning Loop', 'Propose agent promotions → decision inbox (admin)', body, null);
  }

  /* ── Memory ────────────────────────────────────────────────────────────── */
  function KGPanel() {
    const _f = useState(null), facts = _f[0], setFacts = _f[1];
    const _d = useState(''), date = _d[0], setDate = _d[1];
    const _s = useState(''), subj = _s[0], setSubj = _s[1];
    const _p = useState(''), pred = _p[0], setPred = _p[1];
    const _o = useState(''), obj = _o[0], setObj = _o[1];
    function load() { fetch('/api/kg/facts/as-of?date=' + encodeURIComponent(date || '')).then(function (r) { return r.json(); }).then(function (d) { setFacts(d.facts || []); }).catch(function () { setFacts([]); }); }
    useEffect(function () { load(); }, []);
    function add() {
      if (!subj || !pred || !obj) return;
      api('/api/kg/facts', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ subject: subj, predicate: pred, object: obj }) })
        .then(function (r) { if (r && r.pending) alert('Waiting for your approval in Long-Term Memory: ' + r.proposal_id); setSubj(''); setPred(''); setObj(''); load(); }).catch(function (e) { alert(e); });
    }
    const body = h('div', null,
      h('div', { className: 'tool-form' }, h('input', { className: 'tool-input', placeholder: 'as-of date YYYY-MM-DD (blank = now)', value: date, onChange: function (e) { setDate(e.target.value); } }), Btn('Recall', load, 'ok')),
      h('div', { className: 'tool-form' },
        h('input', { className: 'tool-input', placeholder: 'subject', value: subj, onChange: function (e) { setSubj(e.target.value); } }),
        h('input', { className: 'tool-input', placeholder: 'predicate', value: pred, onChange: function (e) { setPred(e.target.value); } }),
        h('input', { className: 'tool-input', placeholder: 'object', value: obj, onChange: function (e) { setObj(e.target.value); } }),
        Btn('Add fact', add)),
      facts == null ? Empty('…') : (facts.length ? facts.map(function (f, i) { return h('div', { key: i, className: 'tool-card-text' }, f.subject + ' · ' + f.predicate + ' · ' + f.object); }) : Empty('No facts.')));
    return Tool('Knowledge Graph', 'Bi-temporal facts · recall as-of a date', body, null);
  }

  function EntitiesPanel() {
    const _ = useApi('/api/memory/entities', true), s = _[0], reload = _[1];
    let body;
    if (s.err) body = Err(s.err); else if (s.loading) body = Empty('Loading…');
    else { const e = s.data.entities || []; body = e.length ? e.map(function (x, i) { return h('div', { key: i, className: 'tool-card-text' }, x.name + ' · ' + x.type + ' · ' + x.mentions + ' mentions'); }) : Empty('No entities.'); }
    return Tool('Entities', 'People · projects · places · concepts', body, Btn('↻', reload));
  }

  function DecayPanel() {
    const _ = useApi('/api/memory/decay/ranking', true), s = _[0], reload = _[1];
    const body = s.err ? Err(s.err) : (s.loading ? Empty('Loading…') : Pre((s.data.ranking || []).slice(0, 30)));
    return Tool('Decay & Forgetting', 'ACT-R activation ranking (read-only)', body, Btn('↻', reload));
  }

  function MemorySearchPanel() {
    const _q = useState(''), q = _q[0], setQ = _q[1];
    const _r = useState(null), res = _r[0], setRes = _r[1];
    function search() { fetch('/api/memory/search?q=' + encodeURIComponent(q) + '&top_k=8').then(function (r) { return r.json(); }).then(setRes).catch(function (e) { setRes({ error: String(e) }); }); }
    const body = h('div', null,
      h('div', { className: 'tool-form' }, h('input', { className: 'tool-input', placeholder: 'search memory…', value: q, onChange: function (e) { setQ(e.target.value); } }), Btn('Search', search, 'ok')),
      res && Pre(res));
    return Tool('Memory Search', 'Vector recall over stored memory', body, null);
  }

  /* ── Tools / Dev ───────────────────────────────────────────────────────── */
  function WidgetsPanel() {
    const _d = useState(null), data = _d[0], setData = _d[1];
    const _t = useState(''), title = _t[0], setTitle = _t[1];
    function load() { adminFetch('/api/admin/widgets').then(function (d) { setData(d.widgets || []); }).catch(function (e) { setData({ err: e.message }); }); }
    useEffect(function () { load(); }, []);
    function create() { adminFetch('/api/admin/widgets', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ title: title || 'Jarvis' }) }).then(function () { setTitle(''); load(); }).catch(function (e) { alert(e.message); }); }
    function del(tok) { adminFetch('/api/admin/widgets/' + tok, { method: 'DELETE' }).then(load).catch(function (e) { alert(e.message); }); }
    let body;
    if (data && data.err) body = Err(data.err);
    else if (data == null) body = Empty('Loading…');
    else body = h('div', null,
      h('div', { className: 'tool-form' }, h('input', { className: 'tool-input', placeholder: 'widget title', value: title, onChange: function (e) { setTitle(e.target.value); } }), Btn('Issue token', create, 'admin')),
      data.length ? data.map(function (w) { return h('div', { key: w.token, className: 'tool-card' }, h('span', { className: 'tool-card-text' }, (w.title || 'Jarvis') + ' · embed /api/widget/' + (w.token || '…')), Btn('Revoke', function () { del(w.token); }, 'bad')); }) : Empty('No widgets.'));
    return Tool('Embeddable Widgets', 'Per-site chat widget tokens (admin)', body, Btn('↻', load));
  }

  function GrammarPanel() {
    const _t = useState('{\n  "type": "object",\n  "properties": {"city": {"type": "string"}},\n  "required": ["city"]\n}'), txt = _t[0], setTxt = _t[1];
    const _o = useState(''), out = _o[0], setOut = _o[1];
    function gen() {
      let schema; try { schema = JSON.parse(txt); } catch (e) { setOut('invalid JSON: ' + e); return; }
      fetch('/api/llm/grammar', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ schema: schema }) }).then(function (r) { return r.json(); }).then(function (d) { setOut(d.gbnf || d.error || ''); }).catch(function (e) { setOut(String(e)); });
    }
    const body = h('div', null,
      h('textarea', { className: 'tool-input', style: { width: '100%', minHeight: '120px', fontFamily: 'monospace' }, value: txt, onChange: function (e) { setTxt(e.target.value); } }),
      h('div', { style: { margin: '6px 0' } }, Btn('Generate GBNF', gen, 'ok')), out && Pre(out));
    return Tool('Constrained Decoding', 'JSON schema → GBNF grammar', body, null);
  }

  function MCPPanel() {
    const _ = useApi('/api/mcp/server', true), s = _[0], reload = _[1];
    const _t = useState(''), tok = _t[0], setTok = _t[1];
    function issue() { adminFetch('/api/mcp/token', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ scopes: ['mcp'] }) }).then(function (d) { setTok(d.token || ''); }).catch(function (e) { alert(e.message); }); }
    const body = h('div', null,
      s.err ? Err(s.err) : (s.loading ? Empty('…') : Pre(s.data)),
      h('div', { style: { margin: '6px 0' } }, Btn('Issue local token (admin)', issue, 'admin')),
      tok && Pre(tok));
    return Tool('MCP Server', 'Expose agents as governed MCP tools', body, Btn('↻', reload));
  }

  function SecretsPanel() {
    const _n = useState(null), names = _n[0], setNames = _n[1];
    const _k = useState(''), nm = _k[0], setNm = _k[1];
    const _v = useState(''), val = _v[0], setVal = _v[1];
    function load() { adminFetch('/api/secrets/broker').then(function (d) { setNames(d.names || []); }).catch(function (e) { setNames({ err: e.message }); }); }
    useEffect(function () { load(); }, []);
    function add() { if (!nm || !val) return; adminFetch('/api/secrets/broker', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: nm, value: val }) }).then(function () { setNm(''); setVal(''); load(); }).catch(function (e) { alert(e.message); }); }
    function del(name) { adminFetch('/api/secrets/broker/' + encodeURIComponent(name), { method: 'DELETE' }).then(load).catch(function (e) { alert(e.message); }); }
    let body;
    if (names && names.err) body = Err(names.err);
    else if (names == null) body = Empty('Loading…');
    else body = h('div', null,
      h('div', { className: 'tool-form' }, h('input', { className: 'tool-input', placeholder: 'name', value: nm, onChange: function (e) { setNm(e.target.value); } }), h('input', { className: 'tool-input', type: 'password', placeholder: 'value', value: val, onChange: function (e) { setVal(e.target.value); } }), Btn('Store', add, 'admin')),
      h('div', { className: 'tool-hint' }, 'Reference {{secret:NAME}} in agent configs — value injected only at action time, behind approval.'),
      names.length ? names.map(function (name) { return h('div', { key: name, className: 'tool-card' }, h('span', { className: 'tool-card-text' }, '🔑 ' + name), Btn('Delete', function () { del(name); }, 'bad')); }) : Empty('No secrets stored.'));
    return Tool('Secret Broker', 'JIT credential injection — names only, never values', body, Btn('↻', load));
  }

  function WebhooksPanel() {
    /* The hook routes are admin-only (SEC-1): every call carries the admin token, or
       the panel only worked in the no-admin-token localhost posture (H153). A refused
       list says why instead of reading as "No webhooks." (a missing admin token is
       the usual cause), and a new hook shows the one credential its sender uses (the
       signing secret of a signed hook, the token otherwise) until it is dismissed. */
    const _s = useState({ loading: true }), s = _s[0], setS = _s[1];
    // H153 review — the receiver switch as the hub reads it (only a literal true is
    // on): while it is off no hook is live, whatever its own switch says.
    const _rx = useState('not read'), rx = _rx[0], setRx = _rx[1];
    const reload = useCallback(function () {
      setS({ loading: true });
      adminFetch('/api/webhooks').then(function (d) { setS({ data: d }); }).catch(function (e) { setS({ err: (e && e.message) || String(e) }); });
      adminFetch('/api/admin/settings/webhooks').then(function (d) {
        const row = ((d && d.webhooks) || []).filter(function (r) { return r && r.key === 'receiver_enabled'; })[0];
        setRx(row ? (row.value === true ? 'on' : 'off') : 'not read');
      }).catch(function () { setRx('not read'); });
    }, []);
    useEffect(function () { reload(); }, []);
    const _t = useState('jarvis'), target = _t[0], setTarget = _t[1];
    const _sg = useState(false), signed = _sg[0], setSigned = _sg[1];
    const _c = useState(null), created = _c[0], setCreated = _c[1];
    function create() { adminFetch('/api/webhooks', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ target: target, signed: signed }) }).then(function (d) { setCreated(d); reload(); }).catch(function (e) { alert(e.message); }); }
    function del(id) { if (!confirm('Delete this webhook? Its token stops working.')) return; adminFetch('/api/webhooks/' + encodeURIComponent(id), { method: 'DELETE' }).then(reload).catch(function (e) { alert(e.message); }); }
    const hooks = s.data ? (s.data.webhooks || []) : [];
    const credential = created && (created.signed ? 'signing secret: ' + (created.signing_secret || '') : 'token: ' + (created.token || ''));
    const list = s.err ? Err(s.err)
      : s.loading ? Empty('Loading…')
        : hooks.length ? hooks.map(function (w) { return h('div', { key: w.id, className: 'tool-card' }, h('span', { className: 'tool-card-text' }, (w.name || w.target) + ' → POST /api/webhooks/' + w.id + (w.signed ? ' 🔏' : '') + (w.enabled === false ? ' (off)' : rx === 'off' ? ' (receiver off)' : '') + (w.deliver && w.deliver !== 'log' ? ' · deliver to ' + w.deliver + (w.deliver_only ? ' only' : '') : '')), Btn('Delete', function () { del(w.id); }, 'bad')); })
          : Empty('No webhooks.');
    const body = h('div', null,
      h('div', { className: rx === 'off' ? 'tool-stat bad' : 'tool-hint' },
        rx === 'off' ? 'Receiver off: every delivery is refused (Console → Webhooks switches it back on).' : 'Receiver: ' + rx),
      h('div', { className: 'tool-form' },
        h('input', { className: 'tool-input', placeholder: 'target agent', value: target, onChange: function (e) { setTarget(e.target.value); } }),
        h('label', { className: 'tool-hint' }, h('input', { type: 'checkbox', checked: signed, onChange: function (e) { setSigned(e.target.checked); } }), ' HMAC signed'),
        Btn('Create', create, 'ok')),
      created && h('div', { className: 'tool-card webhook-created' }, h('span', { className: 'tool-card-text' }, credential), h('div', { className: 'tool-hint' }, '(shown once: save it now)'), Btn('I have saved it', function () { setCreated(null); })),
      list);
    return Tool('Webhooks', 'Inbound triggers (optionally HMAC-signed)', body, Btn('↻', reload));
  }

  /* ── Security & Governance (the governed-product story has a home now) ───── */
  function KillSwitchPanel() {
    const _ = useApi('/api/security/kill-switch/details', true, true), s = _[0], reload = _[1];
    const _r = useState(''), reason = _r[0], setReason = _r[1];
    function post(engage) {
      adminFetch('/api/security/kill-switch', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ engage: engage, scope: 'global', reason: reason }) })
        .then(reload).catch(function (e) { alert(e.message); });
    }
    let body;
    if (s.err) body = Err(s.err); else if (s.loading) body = Empty('Loading…');
    else {
      const halted = !!(s.data.global || Object.keys(s.data.halted || {}).length);
      body = h('div', null,
        h('div', { className: 'tool-stat ' + (halted ? 'bad' : 'ok') }, halted ? '⛔ HALTED — autonomous actions blocked' : '✓ Operational'),
        Object.keys(s.data.halted || {}).length ? Pre(s.data.halted) : null,
        h('div', { className: 'tool-form' },
          h('input', { className: 'tool-input', placeholder: 'reason (optional)', value: reason, onChange: function (e) { setReason(e.target.value); } }),
          Btn('Engage halt', function () { post(true); }, 'bad'),
          Btn('Disengage', function () { post(false); }, 'ok')));
    }
    return Tool('Kill-Switch', 'Out-of-band halt — the agent cannot disable it (admin)', body, Btn('↻', reload));
  }

  function TrustScorecardPanel() {
    const _ = useApi('/api/security/governance', true), s = _[0], reload = _[1];
    const pct = function (x) { return Math.round((x || 0) * 100) + '%'; };
    let body;
    if (s.err) body = Err(s.err); else if (s.loading) body = Empty('Loading…');
    else {
      const d = s.data, inj = d.injection || {}, harm = d.harm || {}, owasp = d.owasp || {};
      body = h('div', null,
        h('div', { className: 'tool-stat ' + (d.pass ? 'ok' : 'bad') },
          (d.pass ? '✓ PASS' : '✗ FAIL') + ' · overall ' + pct(d.overall_score) + ' (gate ' + pct(d.threshold) + ')'),
        h('div', { className: 'tool-grid2' },
          h('div', { className: 'tool-chip ' + (inj.score >= 1 ? 'ok' : 'bad') }, 'Injection ' + pct(inj.score)),
          h('div', { className: 'tool-chip ' + (harm.score >= 1 ? 'ok' : 'bad') }, 'Harm ' + pct(harm.score)),
          h('div', { className: 'tool-chip ' + (owasp.score >= 1 ? 'ok' : 'bad') }, 'OWASP ' + (owasp.covered || 0) + '/' + (owasp.total || 0))));
    }
    return Tool('Trust Scorecard', 'AgentDojo + AgentHarm + OWASP — the governance gate', body, Btn('↻', reload));
  }

  function CapabilitiesPanel() {
    const _c = useState(''), caps = _c[0], setCaps = _c[1];
    const _i = useState(null), issued = _i[0], setIssued = _i[1];
    const _t = useState(''), ctok = _t[0], setCtok = _t[1];
    const _p = useState(''), ccap = _p[0], setCcap = _p[1];
    const _r = useState(null), res = _r[0], setRes = _r[1];
    function issue() {
      const list = caps.split(',').map(function (x) { return x.trim(); }).filter(Boolean);
      if (!list.length) { alert('Enter ≥1 capability (comma-separated).'); return; }
      adminFetch('/api/security/capabilities/issue', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ capabilities: list }) })
        .then(function (d) { setIssued(d.token); if (d.token) setCtok(d.token.id); }).catch(function (e) { alert(e.message); });
    }
    function check() {
      api('/api/security/capabilities/check?token=' + encodeURIComponent(ctok) + '&capability=' + encodeURIComponent(ccap))
        .then(setRes).catch(function (e) { setRes({ allowed: false, reason: String(e) }); });
    }
    const body = h('div', null,
      h('div', { className: 'tool-group-title' }, 'Issue scoped token (admin)'),
      h('div', { className: 'tool-form' },
        h('input', { className: 'tool-input', placeholder: 'capabilities, comma-sep', value: caps, onChange: function (e) { setCaps(e.target.value); } }),
        Btn('Issue', issue, 'admin')),
      issued && Pre(issued),
      h('div', { className: 'tool-group-title' }, 'Check a token'),
      h('div', { className: 'tool-form' },
        h('input', { className: 'tool-input', placeholder: 'token id', value: ctok, onChange: function (e) { setCtok(e.target.value); } }),
        h('input', { className: 'tool-input', placeholder: 'capability', value: ccap, onChange: function (e) { setCcap(e.target.value); } }),
        Btn('Check', check, 'ok')),
      res && h('div', { className: 'tool-stat ' + (res.allowed ? 'ok' : 'bad') }, (res.allowed ? '✓ allowed' : '✗ blocked') + (res.reason ? ' · ' + res.reason : '')));
    return Tool('Capability Tokens', 'Scoped · expiring · non-escalatable grants', body, null);
  }

  function AuditPanel() {
    const _ = useApi('/api/security/audit/intent', true), s = _[0], reload = _[1];
    let body;
    if (s.err) body = Err(s.err); else if (s.loading) body = Empty('Loading…');
    else {
      const v = s.data.verify, ok = v === true || (v && v.ok), entries = s.data.entries || [];
      body = h('div', null,
        h('div', { className: 'tool-stat ' + (ok ? 'ok' : 'bad') }, ok ? '✓ chain verified' : '⚠ chain unverified'),
        entries.length ? entries.map(function (e, i) {
          return h('div', { key: i, className: 'tool-card-text' }, (e.actor || '?') + ' · ' + (e.action || '?') + (e.why ? ' — ' + e.why : ''));
        }) : Empty('No audited actions yet.'));
    }
    return Tool('Audit & Intent', 'Hash-chained, signed actions + why they happened', body, Btn('↻', reload));
  }

  function CostPanel() {
    const _ = useApi('/api/cost', true), s = _[0], reload = _[1];
    let body;
    if (s.err) body = Err(s.err); else if (s.loading) body = Empty('Loading…');
    else {
      const sum = s.data.summary || {}, byAgent = s.data.by_agent || [];
      body = h('div', null,
        h('div', { className: 'tool-stat' }, '$' + (sum.total_cost || 0) + ' across ' + (sum.calls || 0) + ' calls'),
        byAgent.length ? byAgent.map(function (a, i) {
          return h('div', { key: i, className: 'tool-card-text' }, (a.agent_id || '?') + ' · $' + (a.cost || 0) + ' · ' + (a.calls || 0) + ' calls');
        }) : Empty('No cost yet — local models are $0.'));
    }
    return Tool('Cost & Usage', '$ per agent — local models are $0', body, Btn('↻', reload));
  }

  /* ── Personal data & local models (privacy-first) ──────────────────────── */
  function LocalDocsPanel() {
    const _ = useApi('/api/local-docs', true), s = _[0], reload = _[1];
    const _b = useState(null), busy = _b[0], setBusy = _b[1];
    function index(key) {
      setBusy(key);
      api('/api/local-docs/index', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ key: key }) })
        .then(function (r) { if (r && r.pending) alert('Waiting for your approval in Long-Term Memory: ' + r.proposal_id); setBusy(null); reload(); }).catch(function (e) { setBusy(null); alert(e); });
    }
    let body;
    if (s.err) body = Err(s.err); else if (s.loading) body = Empty('Loading…');
    else {
      const keys = s.data.available || [];
      body = h('div', null,
        h('div', { className: 'tool-hint' }, 'Index a pre-configured local folder into memory — fully offline. Set folders in local_docs.folders.'),
        keys.length ? keys.map(function (k) {
          return h('div', { key: k, className: 'tool-card' },
            h('span', { className: 'tool-card-text' }, '📁 ' + k),
            Btn(busy === k ? 'Indexing…' : 'Index', function () { index(k); }, 'ok'));
        }) : Empty('No folders configured (set local_docs.folders).'),
        (s.data.indexed != null || s.data.chunks != null) && h('div', { className: 'tool-stat' }, 'Last: ' + (s.data.indexed != null ? s.data.indexed + ' docs' : '') + (s.data.chunks != null ? ' · ' + s.data.chunks + ' chunks' : '')));
    }
    return Tool('Local Docs', 'Drop-folder → chat with your files, offline', body, Btn('↻', reload));
  }

  function ModelsPanel() {
    const _ = useApi('/api/models/local', true), s = _[0], reload = _[1];
    function switchTo(id) {
      adminFetch('/api/models/local/switch', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ model: id }) })
        .then(reload).catch(function (e) { alert(e.message); });
    }
    let body;
    if (s.err) body = Err(s.err); else if (s.loading) body = Empty('Loading…');
    else {
      const models = s.data.models || [], active = s.data.active || '';
      body = models.length ? models.map(function (m, i) {
        const id = (m && m.id) || m, isActive = (m && m.active) || id === active;
        return h('div', { key: i, className: 'tool-card' },
          h('span', { className: 'tool-card-text' }, (isActive ? '● ' : '○ ') + id),
          !isActive && Btn('Use', function () { switchTo(id); }, 'admin'));
      }) : Empty('No local models found (LM Studio / Ollama).');
    }
    return Tool('Local Models', 'Browse + switch the active local model (admin)', body, Btn('↻', reload));
  }

  function TemplatesPanel() {
    const _ = useApi('/api/agent-templates', true), s = _[0], reload = _[1];
    const _n = useState(''), name = _n[0], setName = _n[1];
    const _r = useState(null), res = _r[0], setRes = _r[1];
    function tid(t) { return typeof t === 'string' ? t : (t.id || t.name || ''); }
    function tlabel(t) { return typeof t === 'string' ? t : (t.name || t.id || 'template'); }
    function instantiate(t) {
      api('/api/agent-templates/instantiate', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ template: tid(t), name: name || tid(t) }) })
        .then(setRes).catch(function (e) { alert(e); });
    }
    let body;
    if (s.err) body = Err(s.err); else if (s.loading) body = Empty('Loading…');
    else {
      const templates = s.data.templates || [];
      body = h('div', null,
        h('div', { className: 'tool-form' }, h('input', { className: 'tool-input', placeholder: 'new agent name (optional)', value: name, onChange: function (e) { setName(e.target.value); } })),
        templates.length ? templates.map(function (t, i) {
          return h('div', { key: i, className: 'tool-card' },
            h('span', { className: 'tool-card-text' }, tlabel(t) + (typeof t.description === 'string' ? ' — ' + t.description : '')),
            Btn('Preview config', function () { instantiate(t); }, 'ok'));
        }) : Empty('No templates.'),
        res && Pre(res));
    }
    return Tool('Agent Templates', 'Instantiate a pre-built agent (preview config)', body, Btn('↻', reload));
  }

  function ReflectionPanel() {
    const _ = useApi('/api/reflection/status', true), s = _[0], reload = _[1];
    const _r = useState(null), res = _r[0], setRes = _r[1];
    function run() { api('/api/reflection/run', { method: 'POST' }).then(function (d) { setRes(d); reload(); }).catch(function (e) { alert(e); }); }
    let body;
    if (s.err) body = Err(s.err); else if (s.loading) body = Empty('Loading…');
    else body = h('div', null,
      h('div', { className: 'tool-stat ' + (s.data.enabled ? 'ok' : '') }, (s.data.enabled ? '✓ enabled' : '○ disabled') + (s.data.last_run ? ' · last ' + s.data.last_run : ' · never run')),
      Btn('Run reflection now', run, 'ok'),
      res && Pre(res.result || res));
    return Tool('Daily Reflection', 'Nightly memory consolidation — run on demand', body, Btn('↻', reload));
  }

  function EvalPanel() {
    const _ = useApi('/api/eval/datasets', true), s = _[0], reload = _[1];
    const _b = useState(null), busy = _b[0], setBusy = _b[1];
    const _r = useState(null), res = _r[0], setRes = _r[1];
    function run(name) {
      setBusy(name); setRes(null);
      api('/api/eval/datasets/run', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: name }) })
        .then(function (d) { setBusy(null); setRes(d); reload(); }).catch(function (e) { setBusy(null); alert(e); });
    }
    let body;
    if (s.err) body = Err(s.err); else if (s.loading) body = Empty('Loading…');
    else {
      const datasets = s.data.datasets || [];
      body = h('div', null,
        h('div', { className: 'tool-hint' }, 'Versioned eval sets — run one through the live orchestrator to catch regressions before they ship.'),
        datasets.length ? datasets.map(function (d) {
          const score = d.last_score != null ? Math.round(d.last_score * 100) + '%' : '—';
          return h('div', { key: d.name, className: 'tool-card' },
            h('span', { className: 'tool-card-text' }, d.name + ' · v' + (d.latest_version || 1) + ' · ' + (d.cases || 0) + ' cases · last ' + score),
            Btn(busy === d.name ? 'Running…' : 'Run', function () { run(d.name); }, 'ok'));
        }) : Empty('No datasets yet (add under eval/datasets/).'),
        res && Pre(res));
    }
    return Tool('Eval Datasets', 'Regression-track agents against versioned datasets', body, Btn('↻', reload));
  }

  /* ── tool registry ─────────────────────────────────────────────────────── */
  const TOOLS = [
    { id: 'health', group: 'Observability', label: 'Component Health', render: function (p) { return h(HealthPanel, p); } },
    { id: 'quality', group: 'Observability', label: 'Quality Monitor', render: function (p) { return h(QualityPanel, p); } },
    { id: 'review', group: 'Observability', label: 'Review Queue', render: function (p) { return h(ReviewPanel, p); } },
    { id: 'cost', group: 'Observability', label: 'Cost & Usage', render: function (p) { return h(CostPanel, p); } },
    { id: 'killswitch', group: 'Security', label: 'Kill-Switch', render: function (p) { return h(KillSwitchPanel, p); } },
    { id: 'trust', group: 'Security', label: 'Trust Scorecard', render: function (p) { return h(TrustScorecardPanel, p); } },
    { id: 'capabilities', group: 'Security', label: 'Capability Tokens', render: function (p) { return h(CapabilitiesPanel, p); } },
    { id: 'audit', group: 'Security', label: 'Audit & Intent', render: function (p) { return h(AuditPanel, p); } },
    { id: 'arena', group: 'Quality', label: 'Model Arena', render: function (p) { return h(ArenaPanel, p); } },
    { id: 'eval', group: 'Quality', label: 'Eval Datasets', render: function (p) { return h(EvalPanel, p); } },
    { id: 'actions', group: 'Autonomy', label: 'Action Approvals', render: function (p) { return h(ActionsPanel, p); } },
    { id: 'schedule', group: 'Autonomy', label: 'NL Scheduling', render: function (p) { return h(SchedulePanel, p); } },
    { id: 'dryrun', group: 'Autonomy', label: 'Dry-Run Preview', render: function (p) { return h(DryRunPanel, p); } },
    { id: 'escalation', group: 'Autonomy', label: 'Escalation', render: function (p) { return h(EscalationPanel, p); } },
    { id: 'learning', group: 'Autonomy', label: 'Learning Loop', render: function (p) { return h(LearningPanel, p); } },
    { id: 'reflection', group: 'Autonomy', label: 'Daily Reflection', render: function (p) { return h(ReflectionPanel, p); } },
    { id: 'notes', group: 'Workspace', label: 'Conversation Notes', render: function (p) { return h(NotesPanel, p); } },
    { id: 'rooms', group: 'Workspace', label: 'Chat Rooms', render: function (p) { return h(RoomsPanel, p); } },
    { id: 'memsearch', group: 'Memory', label: 'Memory Search', render: function (p) { return h(MemorySearchPanel, p); } },
    { id: 'kg', group: 'Memory', label: 'Knowledge Graph', render: function (p) { return h(KGPanel, p); } },
    { id: 'entities', group: 'Memory', label: 'Entities', render: function (p) { return h(EntitiesPanel, p); } },
    { id: 'decay', group: 'Memory', label: 'Decay & Forgetting', render: function (p) { return h(DecayPanel, p); } },
    { id: 'localdocs', group: 'Memory', label: 'Local Docs', render: function (p) { return h(LocalDocsPanel, p); } },
    { id: 'widgets', group: 'Tools', label: 'Embeddable Widgets', render: function (p) { return h(WidgetsPanel, p); } },
    { id: 'grammar', group: 'Tools', label: 'Constrained Decoding', render: function (p) { return h(GrammarPanel, p); } },
    { id: 'mcp', group: 'Tools', label: 'MCP Server', render: function (p) { return h(MCPPanel, p); } },
    { id: 'secrets', group: 'Tools', label: 'Secret Broker', render: function (p) { return h(SecretsPanel, p); } },
    { id: 'webhooks', group: 'Tools', label: 'Webhooks', render: function (p) { return h(WebhooksPanel, p); } },
    { id: 'models', group: 'Tools', label: 'Local Models', render: function (p) { return h(ModelsPanel, p); } },
    { id: 'templates', group: 'Tools', label: 'Agent Templates', render: function (p) { return h(TemplatesPanel, p); } },
  ];
  window.JARVIS_TOOLS = TOOLS;

  window.ConsoleOverlay = function ConsoleOverlay(props) {
    if (!props.open) return null;
    const _sel = useState(TOOLS[0].id), sel = _sel[0], setSel = _sel[1];
    const groups = {};
    TOOLS.forEach(function (t) { (groups[t.group] = groups[t.group] || []).push(t); });
    const active = TOOLS.find(function (t) { return t.id === sel; }) || TOOLS[0];
    return h('div', { className: 'console-backdrop', onClick: function (e) { if (e.target.classList.contains('console-backdrop')) props.onClose(); } },
      h('div', { className: 'console', role: 'dialog', 'aria-label': 'Console' },
        h('div', { className: 'console-nav' },
          h('div', { className: 'console-brand' }, '▦ Console',
            h('button', { className: 'console-x', onClick: props.onClose, title: 'Close (Esc)' }, '×')),
          Object.keys(groups).map(function (g) {
            return h('div', { key: g, className: 'console-group' },
              h('div', { className: 'console-group-title' }, g),
              groups[g].map(function (t) {
                return h('button', { key: t.id, className: 'console-link ' + (t.id === sel ? 'is-active' : ''), onClick: function () { setSel(t.id); } }, t.label);
              }));
          })),
        h('div', { className: 'console-content' }, active.render({ agents: props.agents }))));
  };
})();
