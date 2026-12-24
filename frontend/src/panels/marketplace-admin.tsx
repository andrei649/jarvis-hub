/* MARKETPLACE ADMIN — the three skill-lifecycle WRITES that shipped with no caller:
   POST /api/skills/marketplace/publish, /install-zip and /uninstall (all admin_guard'ed,
   agents/core/routers/skills.py:225 / :270 / :321).

   BOUNDARY. This is not the shipped SKILLS MARKETPLACE panel (gap.tsx:1626) in another
   coat. That one mirrors the REGISTRY (GET /api/skills/marketplace) and owns review +
   rollback. This one mirrors the INSTALLED TREE (GET /skills) and owns the lifecycle
   writes. The registry table is deliberately NOT re-rendered here.

   What the handlers actually do, and what this panel is therefore forbidden to imply:

   1. GET /skills answers `{"skills": {<name>: {...}}}` — an OBJECT MAP, not a list
      (skills.py:32-42). `arr(d,'skills')` returns [] for it, which would paint a
      permanent, honest-looking zero over a full skills tree. Object.keys is used.
      The 503 {"error":"not initialized"} makes apiGet throw, so it surfaces through
      <State e=…/> as "offline · …" and is never drawn as an empty tree.

   2. THE NAME-SPACE TRAP, and it is the whole ergonomic story of this panel: publish and
      uninstall are keyed by the ON-DISK DIRECTORY NAME under skills_dir
      (marketplace.py:326 / :622), while every read surface in the repo — GET /skills
      (loader keys = manifest names), GET /api/skills/marketplace and GET /api/packs
      (registry names = manifest names) — reports the MANIFEST TITLE. In this repo they
      differ for most bundled skills (skills/weather ships "# Weather Intel";
      skills/email_triage ships "# Email Triage"). A picker seeded from any read would
      post "Weather Intel" and collect a 404. So the folder is a TYPED field, and for the
      uninstall it is PREFILLED with the installer's own derivation
      (lower-case, spaces→underscores, marketplace.py:585) and labelled as derived —
      right for anything installed through the marketplace, wrong for repo-bundled
      skills, and the backend's 404 is what tells the difference.

   3. publish has unconditional side effects its response never mentions
      (marketplace.py:340-385): it SIGNS the folder (writes SKILL.sig), archives the row
      it replaces into marketplace_skill_versions, and INSERT-OR-REPLACEs the registry row
      with review_status hard-reset to REVIEW_PENDING. Re-publishing an approved skill
      silently makes it un-installable again under JARVIS_REQUIRE_REVIEWED_SKILLS. That
      is stated as STATIC text about the route — never as a field of the response, which
      carries only {name, version, author, description}.

   4. install-zip answers {"ok": true} and, when the package scan (H332) found anything,
      `scan` with its findings; `quarantined` when the package waits for the owner's review.
      A 403 with reason scan_dangerous carries the same `scan`. No name, no version, no path, no count.
      The destination folder is derived INSIDE the zip (first "# " heading of SKILL.md,
      marketplace.py:673-692) and is not reported, so this panel never prints a
      destination and never says "installed <skill>". The only honest evidence of what
      landed is a DELTA of GET /skills taken across the call — and discover() is additive
      (loader.py:494-516), so an empty delta means "nothing new appeared, the package may
      have replaced an existing folder", which is exactly what is rendered. Not a failure,
      not a success naming a skill.

   5. install-zip also DELETES the owner-approval marker and writes source=marketplace
      (marketplace.py:718-725): the package loads external/untrusted and cannot self-grant
      in-process execution. GET /skills exposes no trusted/sandboxed/signature_reason
      field, so this is static text about the route, never a per-response tag. Installing
      is not approving.

   6. THE COLLAPSED REFUSALS ARE LEFT COLLAPSED. publish's 404 is one string,
      "skill not found", for BOTH "no such directory" and "SKILL.md missing" (error_json,
      CWE-209 — the path is logged, not sent). install-zip's 400 is one string,
      "skill package rejected (unsafe path or signature policy)", for missing SKILL.md,
      an unsafe derived folder, a zip-slip member, the signature gate AND invalid base64
      padding. The 403s discard the supply-chain contract's machine reason
      (invalid_skill_name / missing_field:name / contract_error) before answering. This
      panel prints what arrived and explains the collapse; it never guesses which cause
      fired.

   7. uninstall's success is `removed`, NOT `ok`. With purge=true and nothing on disk the
      route answers 200 {"ok":true,"removed":false,"purged":true} — nothing was deleted.
      The result branches on r.removed and the false branch is amber and never uses the
      word "uninstalled". rmtree is irreversible; the registry row and its package blob
      are a separate store, and the documented recovery is the already-shipped marketplace
      INSTALL control (frontend/src/api/actions.ts:77), which is why that is named instead
      of being re-implemented here.

   7b. `purged` IS A REAL RESULT NOW — it was not when this panel was written, and the
      difference is the whole point of the card below. The route used to answer
      `"purged": body.purge`, this panel's own request flag handed straight back, while
      underneath uninstall_skill called remove_from_registry with the ON-DISK FOLDER
      against a registry keyed by the MANIFEST TITLE (publish_skill stores
      manifest["name"]). Every skill bundled in this repo has a title that differs from
      its folder (weather -> "Weather Intel", brief -> "Brief", pm -> "PM"), so the purge
      box deleted NOTHING while reporting success — the published package survived, blob
      and all, re-installable by anyone with the admin token.
      Fixed in the backend: the registry key is resolved from the manifest BEFORE the
      directory is removed, remove_from_registry's boolean is kept, and the route now
      OBSERVES the row before and after instead of echoing the flag. So `purged` can be
      rendered as an outcome — and false is meaningful: it means no row went.

   8. apiPost THROWS on 4xx and the parsed body rides on err.body (client.ts:98-104);
      err.message is only "POST <path> -> <status>". Every write passes onErr and renders
      the backend's own body.error / body.detail (admin_guard 401/403 and 422 use
      `detail`) verbatim, in role="alert". No invented cause, ever.

   9. The zip arrives from a FILE PICKER, never a base64 textarea — a textarea for
      zip_base64 would be a form no human can honestly fill. The data: prefix is stripped
      before posting (gap.tsx:2007 idiom) because b64decode(validate=False) would corrupt
      it into a 500 rather than reject it. No size limit is claimed: the backend has none.

   10. H647 — a chosen file is read by the hub before it can be installed (zip-preview, which
      places nothing): its name, the files that would change and what it may do or needs. The
      button waits for that answer; a preview that fails is said and leaves the button to the
      install route's own refusals.

   All three writes are admin tier (actA → X-Admin-Token); /skills is read at user tier. */
import React, { useRef, useState } from 'react';
import { useApi, mono, note, asLive, Card, State, Row, Tag, Btn, actA, inpS, Json } from '../panel-kit';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { LABEL, IDENT } from '../theme/type';
import { PackageScan, PackageScanHistory, scanBlocks } from './package-scan';
import { SkillAsks } from './skill-asks';

const PUBLISH_PATH = '/api/skills/marketplace/publish';
const INSTALL_ZIP_PATH = '/api/skills/marketplace/install-zip';
const ZIP_PREVIEW_PATH = '/api/skills/marketplace/zip-preview';
const UNINSTALL_PATH = '/api/skills/marketplace/uninstall';

/* The refusal string, straight off the wire. `error` covers the three handlers,
   `detail` covers admin_guard's 401/403 (a string) and FastAPI's 422 (an array of
   {loc,msg,type}), `message` covers the generic 500 shape. err.message is the LAST
   resort because it holds only "POST <path> -> <status>". */
const why = (err: any): string => {
  const b = err && err.body;
  const d = b && b.detail;
  return (b && typeof b.error === 'string' ? b.error : '')
    || (typeof d === 'string' ? d : d != null ? JSON.stringify(d) : '')
    || (b && typeof b.message === 'string' ? b.message : '')
    || (err && err.message)
    || 'request failed';
};

/* A section head. A route inside it is an IDENT span (theme/type.ts): the mono face in its
   own case and spacing (contract §5). */
const H = ({ children }) => (
  <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', margin: '10px 0 5px' }}>{children}</div>
);
const Note = ({ children }) => (
  <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4, lineHeight: 1.5 }}>{children}</div>
);
const Fail = ({ msg, status }: { msg: any; status?: any }) => (
  <div role="alert" style={{ ...note, fontSize: 'var(--n-fs-meta)', marginTop: 6, color: 'var(--red)' }}>
    {msg} · HTTP {status == null ? '?' : status}
  </div>
);
const Good = ({ children }) => (
  <div style={{ ...note, fontSize: 'var(--n-fs-meta)', marginTop: 6, color: 'var(--green)' }}>{children}</div>
);
const Amber = ({ children }) => (
  <div role="status" style={{ ...note, fontSize: 'var(--n-fs-meta)', marginTop: 6, color: 'var(--amber)' }}>{children}</div>
);

export function MarketplaceAdminPanel() {
  /* User tier: GET /skills carries no guard dependency (skills.py:28). */
  const { d, e, loading, reload } = useApi('/skills');
  const map = (d && (d as any).skills) || null;
  const names: string[] = map ? Object.keys(map) : [];

  const [pubName, setPubName] = useState('');
  const [pubBusy, setPubBusy] = useState(false);
  const [pub, setPub] = useState(null);          // {ok:true, p} | {ok:false, msg, status}

  const [b64, setB64] = useState('');
  const [fileName, setFileName] = useState('');
  const [bytes, setBytes] = useState(0);
  const [zipBusy, setZipBusy] = useState(false);
  const [look, setLook] = useState(null);        // the preview, {error}, or null while it is read
  const chosen = useRef(0);
  const [zip, setZip] = useState(null);          // {ok, raw} | {ok:false, msg, status}
  const [before, setBefore] = useState(null);    // Set<string> captured just before the POST

  const [armed, setArmed] = useState(null);      // manifest name of the row being confirmed
  const [unName, setUnName] = useState('');
  const [purge, setPurge] = useState(false);
  const [unBusy, setUnBusy] = useState(false);
  const [un, setUn] = useState(null);            // {res} | {msg, status}

  /* ── publish ─────────────────────────────────────────────────────────── */
  const publish = () => {
    if (pubBusy || !pubName.trim()) return;
    setPubBusy(true); setPub(null);
    actA(PUBLISH_PATH, { name: pubName },
      (r) => { setPub({ ok: true, p: (r && (r as any).published) || null, raw: r }); setPubBusy(false); },
      (err) => { setPub({ ok: false, msg: why(err), status: err && err.status }); setPubBusy(false); });
  };

  /* ── install-zip ─────────────────────────────────────────────────────── */
  const onFile = (ev) => {
    const f = ev && ev.target && ev.target.files && ev.target.files[0];
    const mine = ++chosen.current;
    setZip(null); setBefore(null); setLook(null);
    if (!f) { setB64(''); setFileName(''); setBytes(0); return; }
    const reader = new FileReader();
    reader.onload = () => {
      const res = String(reader.result || '');
      /* Strip "data:application/zip;base64," — b64decode(validate=False) silently
         discards the alphabet-foreign characters and then dies on the padding, so an
         unstripped prefix reads as a 500, not as a clean rejection. */
      const data = res.slice(res.indexOf(',') + 1);
      setB64(data);
      setFileName(f.name || 'package.zip');
      setBytes(Number(f.size) || 0);
      actA(ZIP_PREVIEW_PATH, { zip_base64: data },
        (r) => { if (mine === chosen.current) setLook(r || { error: 'no answer' }); },
        (err) => { if (mine === chosen.current) setLook({ error: why(err) }); });
    };
    reader.readAsDataURL(f);
  };
  const install = () => {
    if (zipBusy || !b64) return;
    setZipBusy(true); setZip(null);
    setBefore(new Set(names));
    actA(INSTALL_ZIP_PATH, { zip_base64: b64 },
      (r) => { setZip({ ok: !!(r && (r as any).ok === true), raw: r }); setZipBusy(false); reload(); },
      (err) => { setZip({ ok: false, msg: why(err), status: err && err.status, scan: err && err.body && err.body.scan }); setZipBusy(false); });
  };
  const appeared = (zip && (zip as any).ok && before) ? names.filter((n) => !(before as any).has(n)) : [];

  /* ── uninstall ───────────────────────────────────────────────────────── */
  const arm = (manifestName) => {
    setArmed(manifestName);
    /* The installer's own derivation (marketplace.py:585). A PREFILL, not a fact. */
    setUnName(String(manifestName || '').toLowerCase().replace(/ /g, '_'));
    setPurge(false);
    setUn(null);
  };
  /* H168 — the removal is ConfirmAction's, graded IRREVERSIBLE_OR_MONEY (the rmtree has no
     undo on this box): the owner types the folder it is about to delete. The page arms it
     from the row and closes it when the hub answers. */
  const confirmRemove = () => new Promise<boolean>((settle) => {
    if (unBusy || !unName.trim()) { settle(false); return; }
    setUnBusy(true); setUn(null);
    /* What we SENT is the only trustworthy record of the purge request — the response's
       `purged` is that same flag echoed, and the box unmounts on success. */
    const sentFolder = unName.trim();
    const sentTitle = armed;
    const sentPurge = purge;
    actA(UNINSTALL_PATH, { name: unName, purge },
      (r) => { setUn({ res: r, sentFolder, sentTitle, sentPurge }); setUnBusy(false); setArmed(null); reload(); settle(true); },
      /* Stay armed on a refusal — the folder name is usually what needs fixing. */
      (err) => { setUn({ msg: why(err), status: err && err.status }); setUnBusy(false); settle(false); });
  });

  const p = pub && (pub as any).ok ? (pub as any).p : null;
  const ures = un && (un as any).res ? (un as any).res : null;

  return (
    <Card title="MARKETPLACE ADMIN" live={asLive(d)} sub={names.length} onReload={reload}>
      <State e={e} loading={loading} n={names.length} />

      {/* ── 1 · PUBLISH FROM DISK ─────────────────────────────────────── */}
      <H>PUBLISH FROM DISK · <span style={IDENT}>POST {PUBLISH_PATH}</span></H>
      <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
        <input
          style={{ ...inpS, flex: 1 }}
          aria-label="skills directory name"
          placeholder="weather"
          value={pubName}
          onChange={(ev) => setPubName(ev.target.value)}
        />
        <button className="tool-btn" disabled={pubBusy || !pubName.trim()} onClick={publish}>
          {pubBusy ? 'publishing…' : 'publish'}
        </button>
      </div>
      <Note>
        keyed on the <b>skills/ FOLDER</b> name. GET /skills reports the manifest title, which differs
        (skills/weather ships “# Weather Intel”), and no route anywhere exposes folder names — so it is typed, not picked.
      </Note>
      <Note>
        every publish signs the folder, archives the registry row it replaces, and resets review_status to
        <b> pending</b> — an already-approved skill must be re-approved before it can be installed again.
      </Note>
      {pub && (pub as any).ok === false && <Fail msg={(pub as any).msg} status={(pub as any).status} />}
      {pub && (pub as any).ok === true && (p
        ? <Good>published {p.name ?? '—'} v{p.version ?? '—'} · {p.author ?? '—'}
            {p.description ? <span style={{ color: 'var(--ink-2)' }}> · {p.description}</span> : null}
          </Good>
        : <Amber>200 ok:true but the response carried no `published` object<Json v={(pub as any).raw} max={90} /></Amber>)}
      {pub && (pub as any).ok === false && (pub as any).status === 404 && (
        <Note>404 “skill not found” is one string for two causes — no such directory under skills/, or no SKILL.md
          inside it. The backend logs which and sends neither, so neither is claimed here.</Note>
      )}
      {pub && (pub as any).ok === false && (pub as any).status === 403 && (
        <Note>the supply-chain contract’s own machine reason (invalid_skill_name / missing_field:name /
          contract_error) is raised server-side and dropped before the response — only the sentence above arrives.</Note>
      )}

      {/* ── 2 · INSTALL PACKAGE ───────────────────────────────────────── */}
      <H>INSTALL PACKAGE (.zip) · <span style={IDENT}>POST {INSTALL_ZIP_PATH}</span></H>
      <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
        <input type="file" accept=".zip,application/zip" aria-label="skill package zip" onChange={onFile} style={{ ...note, fontSize: 'var(--n-fs-meta)' }} />
        <button className="tool-btn" disabled={zipBusy || !b64 || !look || scanBlocks((look as any).scan)} onClick={install}>
          {zipBusy ? 'installing…' : 'install package'}
        </button>
      </div>
      <Note>{b64 ? `loaded · ${fileName} · ${bytes} B` : 'pick a .zip skill package'} — the whole file is sent
        base64-encoded in one JSON body; neither this panel nor the backend enforces a size limit.</Note>
      {b64 && !look && <Amber>reading the package…</Amber>}
      {look && (look as any).error && <Amber>this package could not be read before installing: {(look as any).error}</Amber>}
      {look && !(look as any).error && !zip && <div aria-label="what this package would install">
        <Note><b>{(look as any).name}</b> · {(look as any).installed ? 'replaces the installed files' : 'not installed yet'} · {['added', 'changed', 'removed']
          .map((kind) => `${kind}: ${((look as any)[kind] || []).join(', ') || '—'}`).join(' · ')}</Note>
        <PackageScan scan={(look as any).scan} />
        <SkillAsks asks={(look as any).privileges} added={(look as any).added_privileges} changedCode={(look as any).changed_code || []} update={!!(look as any).installed} />
      </div>}
      {zip && (zip as any).ok === false && (zip as any).msg && <Fail msg={(zip as any).msg} status={(zip as any).status} />}
      {zip && <PackageScan scan={(zip as any).ok ? (zip as any).raw?.scan : (zip as any).scan} installed={!!(zip as any).ok} />}
      {zip && (zip as any).ok === true && <>
        <Good>backend returned {'{"ok": true}'} — the response carries no skill name, version or path</Good>
        {loading ? <Amber>re-reading /skills to see what appeared…</Amber>
          : e ? <Amber>cannot diff /skills — the read failed: {e}</Amber>
          : appeared.length ? <Good>new in /skills: {appeared.join(', ')}</Good>
          : <Amber>no new name in /skills — the package may have replaced an existing folder</Amber>}
      </>}
      {zip && (zip as any).ok === false && !(zip as any).msg && (
        <Amber>200 without ok:true<Json v={(zip as any).raw} max={90} /></Amber>
      )}
      <Note>
        the destination folder is derived from the “# ” heading inside the zip’s SKILL.md (lower-cased,
        spaces→underscores) and is never reported back, so no path is printed here. The extracted package has its
        owner-approval marker removed and source=marketplace written: it loads external/untrusted —
        <b> installing is not approving</b>.
      </Note>
      <Note>
        a file that is not a zip answers 500 “internal error”. Bad base64 padding, a zip-slip member, a missing
        SKILL.md, an unsafe derived folder and a signature-gate refusal all answer the SAME 400 string, so which one
        fired is not knowable from the response and is not guessed.
      </Note>

      <H>PACKAGE CHECKS · <span style={IDENT}>GET /api/skills/install-scans</span></H>
      <PackageScanHistory />

      {/* ── 3 · UNINSTALL ─────────────────────────────────────────────── */}
      <H>INSTALLED TREE · UNINSTALL · <span style={IDENT}>POST {UNINSTALL_PATH}</span></H>
      {names.map((k) => {
        const s = (map && map[k]) || {};
        return (
          <Row key={k}>
            <span style={{ ...mono, color: 'var(--accent-light)' }}>{s.name || k}</span>
            <Tag>{s.version || '—'}</Tag>
            <Btn onClick={() => arm(s.name || k)}>uninstall…</Btn>
          </Row>
        );
      })}
      {armed && (
        <div style={{ marginTop: 8, padding: 8, border: '1px solid var(--red)', borderRadius: 4 }}>
          <div style={{ ...note, fontSize: 'var(--n-fs-meta)', color: 'var(--red)' }}>confirm removal of “{armed}”</div>
          <ConfirmAction tier={RISK_TIER.IRREVERSIBLE_OR_MONEY} block armed onCancel={() => { setArmed(null); setUn(null); }}
            label={`remove ${armed}`} phrase={unName.trim()} onConfirm={confirmRemove}
            prompt={<>type the folder, <b>{unName.trim() || '…'}</b>, to delete skills/{unName.trim() || '…'}</>}
            inputLabel="type the folder to confirm the removal" placeholder="folder"
            armedLabel={unBusy ? 'removing…' : 'confirm remove'} disabled={!unName.trim()} busy={unBusy}
            extra={
              <div style={{ display: 'flex', gap: 6, alignItems: 'center', margin: '6px 0', flexWrap: 'wrap' }}>
                <input
                  style={{ ...inpS, flex: 1, minWidth: 140 }}
                  aria-label="skills/ folder"
                  value={unName}
                  onChange={(ev) => setUnName(ev.target.value)}
                />
                <label style={{ ...note, fontSize: 'var(--n-fs-meta)', display: 'flex', gap: 4, alignItems: 'center', color: 'var(--ink-2)' }}>
                  <input type="checkbox" aria-label="purge registry row matching the folder string" checked={purge} onChange={(ev) => setPurge(!!ev.target.checked)} />
                  purge · also unpublish (delete the registry row and its package blob)
                </label>
              </div>
            } />
          <Note>
            the folder above is <b>derived</b> (lower-cased, spaces→underscores) exactly the way the installer derives
            it. For a marketplace-installed package that is right; for a repo-bundled skill it can be wrong
            (“Weather Intel” → weather_intel, actual folder “weather”) and the 404 is what tells you.
          </Note>
          <Note>
            the registry is keyed by the <b>manifest title</b>, not by the folder — the backend resolves that title
            from the tree’s SKILL.md before removing anything, so the purge hits the row this skill was actually
            published under even when the two strings differ. It used to match the folder verbatim and silently
            delete nothing; the response now reports what really happened rather than echoing this checkbox.
          </Note>
          <Note>rmtree is irreversible. The registry row and its package blob live in a separate store, so the
            marketplace INSTALL control can restore the skill from there — through the moderation/signature gate.</Note>
        </div>
      )}
      {un && (un as any).msg && <Fail msg={(un as any).msg} status={(un as any).status} />}
      {ures && (ures.removed === true
        ? <Good>removed skills/{ures.uninstalled ?? '—'}</Good>
        : ures.removed === false
          ? <Amber>ok:true but removed:false — nothing was deleted from disk</Amber>
          : <Amber>the response carried no `removed` field<Json v={ures} max={90} /></Amber>)}
      {/* The registry half of the outcome. Both halves are real results now: `removed` is
          the rmtree, `purged` is an observation of the registry row before and after. */}
      {ures && ((un as any).sentPurge
        ? (ures.purged === true
            ? <Good>registry row unpublished — the published package and its blob are gone</Good>
            : <Amber>
                purge was requested and <b>no registry row was deleted</b> — the route reports
                purged:false, which it observes rather than echoes. Either nothing was published
                under this skill, or the row is filed under a different name. Registry rows are
                listed in the SKILLS MARKETPLACE panel, not here.
              </Amber>)
        : <Note>purge was not requested: the registry row and its package blob are untouched, so the marketplace
            INSTALL control can restore the skill — through the moderation/signature gate.</Note>)}

      <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 10, lineHeight: 1.5, borderTop: '1px solid var(--panel-line)', paddingTop: 6 }}>
        all three writes are <b>admin tier</b> (actA · X-Admin-Token); the installed-tree read above is GET /skills at
        user tier, and a failed read shows as “offline · …” rather than as an empty tree. Registry rows, review status
        and package rollback live in the SKILLS MARKETPLACE panel — install-zip writes no registry row, so a
        zip-installed package appears in /skills only.
      </div>
    </Card>
  );
}
