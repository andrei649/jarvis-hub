/* HOST READINESS — what this machine can honestly offer the computer operator, and
   exactly what stands in the way (GET /api/host/probe, user-guarded, observe-only).

   The probe is the evidence behind every "Nerva can drive this box" claim. It never
   prompts, never installs, never escalates: it reads what is already true and reports
   it. This panel renders that verbatim.

   Honesty contract:
   · Permissions are TRI-STATE. `true`/`false` are established facts; `null` means the
     probe could not establish it without prompting or without an absent dependency.
     `null` renders as "unknown" in grey — never as a red "no" and never as a green
     "yes", because a guess here would be a claim about the owner's machine.
   · Every refusal is drawn from the backend's closed vocabulary and is shown with the
     backend's own hint text, unedited. The panel adds no advice of its own.
   · `ok` means "nothing in the vocabulary is blocking", not "the operator is enabled":
     the desktop flags are shown separately, so a green readiness chip next to an unset
     flag reads as what it is — capable but switched off.
   · A probe that could not run answers `probed:false` with `reason:"probe_failed"` and
     no facts. That renders as its own state, never as a host with zero capabilities.

   It also carries the S1 operator benchmark (GET /api/operator/benchmark), because
   "what can this box do" and "what did we measure it doing" belong on one card. Two
   rules there, both about a benchmark's usual dishonesty: the backend's headline is
   rendered verbatim (it always says the word "hermetic", and this panel never
   composes a rate of its own), and a result measured against a different set of
   questions renders as STALE rather than as a current score. Never-run renders as
   never-run, not as a zero.

   HOST IDENTITY (H283) is the same probe's `identity` object: what kind of machine
   the hub runs on — container, WSL, Termux, supervisor, the hub process's own terminal —
   in the backend's closed words, the machine id only as the backend's hash prefix, and
   the one line the model is told, verbatim (or that it is told nothing). An identity
   that could not be detected renders its reason, never as a bare host.

   SETUP PATH (H044) is the same probe's `setup`: the steps from installation to a working
   operator, in the backend's order and words. "Look at the screen once" asks the hub to try
   it (one look, one picture, nothing kept) and shows the answer per check; "effective" is
   never inferred from the steps. The settings page of the system is only named: a page in a
   browser does not open windows on the hub's computer.

   NOTE: never spell a route path in this comment unless the panel calls it —
   tests/test_hud_v2_parity.py:_has_caller matches comment text as a caller. */
import React, { useState } from 'react';
import { apiGet, apiPost } from '../api/client';
import { useApi, mono, asLive, Card, State, Row, Tag } from '../panel-kit';
import { LABEL } from '../theme/type';

const PROBE_PATH = '/api/host/probe';
const BENCH_PATH = '/api/operator/benchmark';
const BENCH_PACK_PATH = '/api/operator/benchmark/pack';

const ACCESS_PATH = '/api/host/desktop-access';

const EM = '—';

const Head = ({ k }: { k: any }) => (
  <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 10, marginBottom: 2 }}>{k}</div>
);

const Note = ({ c, children }: { c?: any; children?: any }) => (
  <div style={{ fontSize: 'var(--n-fs-meta)', lineHeight: 1.5, color: c || 'var(--ink-2)', padding: '3px 0 5px' }}>{children}</div>
);

/* A tri-state fact. `null`/`undefined` is "unknown", which is neither pass nor fail. */
const TriTag = ({ v }: { v: any }) => {
  if (v === true) return <Tag c="var(--green)">yes</Tag>;
  if (v === false) return <Tag c="var(--red)">no</Tag>;
  return <Tag c="var(--ink-2)">unknown</Tag>;
};

const PLATFORM_LABEL: Record<string, string> = {
  windows: 'Windows',
  macos: 'macOS',
  'linux-x11': 'Linux · X11',
  'linux-wayland': 'Linux · Wayland',
  headless: 'headless (no graphical session)',
};

/* Permission keys the probe always reports, in a fixed order so the card does not
   reshuffle between reloads. Anything the backend adds later still renders, below. */
const PERMISSION_ORDER = [
  'accessibility_trusted',
  'screen_capture',
  'atspi_available',
  'portal_remote_desktop_version',
  'xdg_session_type',
  'process_elevated',
  'uinput_writable',
  'vlm_proven_local',
];

const isPlain = (v: any) => typeof v === 'string' || typeof v === 'number';

const WSL_LABEL: Record<string, string> = { wsl1: 'WSL 1', wsl2: 'WSL 2', wsl: 'WSL' };

/* The probe's `identity` (H283), in the backend's own closed words. */
function HostIdentity({ ident }: { ident: any }) {
  if (!ident || typeof ident !== 'object') return null;
  if (ident.detected === false) {
    return (
      <>
        <Head k="HOST IDENTITY" />
        <Row>
          <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>identity</span>
          <span style={{ marginLeft: 'auto' }}>
            <Tag c="var(--red)">{String(ident.reason || 'identity_failed')}</Tag>
          </span>
        </Row>
      </>
    );
  }
  const terminal = [ident.terminal || 'none', ident.multiplexer && ident.multiplexer !== 'none' ? ident.multiplexer : '']
    .filter(Boolean).join(' · ');
  const supervisor = String(ident.supervisor || 'none');
  return (
    <>
      <Head k="HOST IDENTITY" />
      <Row>
        <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>container</span>
        <span style={{ marginLeft: 'auto' }}>
          {ident.container ? <Tag>{String(ident.container)}</Tag> : <Tag c="var(--ink-2)">none detected</Tag>}
        </span>
      </Row>
      <Row>
        <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>WSL</span>
        <span style={{ marginLeft: 'auto' }}>
          {ident.wsl
            ? <Tag>{WSL_LABEL[ident.wsl] || String(ident.wsl)}{ident.wsl_distro ? ` · ${ident.wsl_distro}` : ''}</Tag>
            : <Tag c="var(--ink-2)">no</Tag>}
        </span>
      </Row>
      <Row>
        <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>Termux</span>
        <span style={{ marginLeft: 'auto' }}>
          <Tag c={ident.termux ? undefined : 'var(--ink-2)'}>{ident.termux ? 'yes' : 'no'}</Tag>
        </span>
      </Row>
      <Row>
        <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>supervisor</span>
        <span style={{ marginLeft: 'auto', display: 'flex', gap: 5 }}>
          <Tag c={supervisor === 'none' ? 'var(--ink-2)' : undefined}>{supervisor}</Tag>
          {ident.journal && <Tag c="var(--green)">journal</Tag>}
          {ident.watchdog_s ? <Tag c="var(--green)">watchdog {String(ident.watchdog_s)}s</Tag> : null}
        </span>
      </Row>
      <Row>
        <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>terminal (hub process)</span>
        <span style={{ marginLeft: 'auto' }}>
          <Tag c="var(--ink-2)">{terminal}</Tag>
        </span>
      </Row>
      <Row>
        <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>machine id</span>
        <span style={{ ...mono, marginLeft: 'auto', fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
          {ident.machine_id ? `${String(ident.machine_id).slice(0, 16)} · ${String(ident.machine_id_source || '')}` : EM}
        </span>
      </Row>
      {/* The backend's sentence, verbatim: exactly what every agent's prompt carries. */}
      {ident.prompt_line ? (
        <Note>The model is told (detected by Nerva, not the operator): <i>{String(ident.prompt_line)}</i></Note>
      ) : (
        <Note>Nothing worth saying was detected, so the model is told nothing about this host.</Note>
      )}
    </>
  );
}

const STEP_TAG: Record<string, [string, string]> = {
  ready: ['ready', 'var(--green)'],
  blocked: ['missing', 'var(--red)'],
  unknown: ['unknown', 'var(--ink-2)'],
  not_applicable: ['not needed', 'var(--ink-2)'],
};
const ACCESS_TAG: Record<string, [string, string]> = {
  effective: ['works', 'var(--green)'],
  refused: ['does not work', 'var(--red)'],
  unknown: ['unknown', 'var(--ink-2)'],
};

function Outcome({ title, tag, detail, hint, children }: { title: any; tag?: [string, string]; detail?: any; hint?: any; children?: any }) {
  const [word, colour] = tag || ['unknown', 'var(--ink-2)'];
  return (
    <div style={{ padding: '3px 0 5px' }}>
      <Row>
        <span style={{ fontSize: 'var(--n-fs-meta)' }}>{title}</span>
        <span style={{ marginLeft: 'auto' }}><Tag c={colour}>{word}</Tag></span>
      </Row>
      {detail ? <Note>{String(detail)}</Note> : null}
      {hint ? <Note>{String(hint)}</Note> : null}
      {children}
    </div>
  );
}

/* The path to a working operator, and the proof that it works (H044). */
function DesktopSetup({ setup }: { setup: any }) {
  const [access, setAccess] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  if (!setup || !Array.isArray(setup.steps)) return null;
  const look = () => {
    setBusy(true);
    setAccess(null);
    apiPost(ACCESS_PATH, {})
      .then((answer: any) => setAccess(answer || { reason: 'no_answer' }))
      .catch((e: any) => setAccess({ reason: String((e && e.message) || e) }))
      .finally(() => setBusy(false));
  };
  const checks = access && Array.isArray(access.checks) ? access.checks : [];
  return (
    <>
      <Head k="SETUP PATH" />
      {setup.steps.map((s: any) => (
        <Outcome key={s.key} title={s.title} tag={STEP_TAG[s.state]} detail={s.detail} hint={s.hint}>
          {s.opener && s.state !== 'ready' ? <Note>On the hub's computer: {String(s.opener)}</Note> : null}
          {(s.commands || []).map((c: string) => (
            <div key={c} style={{ ...mono, fontSize: 'var(--n-fs-meta)', overflowWrap: 'anywhere' }}>{c}</div>
          ))}
        </Outcome>
      ))}
      <Row>
        <button className="tool-btn" disabled={busy} onClick={look}>
          {busy ? 'looking…' : 'Look at the screen once'}
        </button>
      </Row>
      <Note>Reads the names of the controls in sight and takes one picture, to see that it works. Nothing of it is kept or sent.</Note>
      <div role="status">
        {checks.map((c: any) => (
          <Outcome key={c.key} title={c.title} tag={ACCESS_TAG[c.state]} detail={c.detail || c.reason} hint={c.hint} />
        ))}
        {access && !checks.length ? <Note>The check did not run: {String(access.reason || 'no answer')}</Note> : null}
      </div>
    </>
  );
}

export function HostReadinessPanel() {
  const { d, e, loading, reload } = useApi(PROBE_PATH);
  const bench = useApi(BENCH_PATH);
  const [pack, setPack] = useState(null);
  const raw: any = d;
  const probed = !!(raw && raw.probed);
  const deps: Record<string, any> = (raw && raw.deps) || {};
  const binaries: Record<string, any> = (raw && raw.binaries) || {};
  const flags: Record<string, any> = (raw && raw.flags) || {};
  const permissions: Record<string, any> = (raw && raw.permissions) || {};
  const refusals: string[] = Array.isArray(raw && raw.refusals) ? raw.refusals : [];
  const warnings: string[] = Array.isArray(raw && raw.warnings) ? raw.warnings : [];
  const hints: Record<string, string> = (raw && raw.hints) || {};
  const ready = !!(raw && raw.ok);
  const platform = String((raw && raw.platform) || '');
  const anyFlagOn = Object.values(flags).some(Boolean);

  const permKeys = [
    ...PERMISSION_ORDER.filter((k) => k in permissions),
    ...Object.keys(permissions).filter((k) => !PERMISSION_ORDER.includes(k)),
  ];

  return (
    <Card
      title="HOST READINESS"
      live={asLive(d)}
      sub={probed ? PLATFORM_LABEL[platform] || platform || null : null}
      onReload={reload}
    >
      <State e={e} loading={loading} n={d ? 1 : 0} />
      {raw && !probed && (
        <>
          <Row>
            <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>probe</span>
            <span style={{ marginLeft: 'auto' }}>
              <Tag c="var(--red)">{String(raw.reason || 'probe_failed')}</Tag>
            </span>
          </Row>
          <Note c="var(--ink-2)">
            The probe did not run on this host, so nothing is known about it. This is not
            the same as a host with no capabilities: no facts were collected at all.
          </Note>
        </>
      )}
      {raw && probed && (
        <>
          <Row>
            <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>operator</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
              <Tag c={ready ? 'var(--green)' : 'var(--amber)'}>
                {ready ? 'nothing blocking' : `${refusals.length} blocker(s)`}
              </Tag>
              <Tag c={anyFlagOn ? 'var(--green)' : 'var(--ink-2)'}>
                {anyFlagOn ? 'a host rail is armed' : 'all host rails off'}
              </Tag>
            </span>
          </Row>
          {ready && !anyFlagOn && (
            <Note c="var(--ink-2)">
              Capable but switched off: the probe found nothing that blocks the
              operator here, and no host rail is armed. Readiness is not enablement.
            </Note>
          )}

          {refusals.length > 0 && <Head k="BLOCKING" />}
          {refusals.map((r) => (
            <div key={r} style={{ padding: '3px 0 5px' }}>
              <Row>
                <span style={{ ...mono, color: 'var(--red)' }}>{r}</span>
              </Row>
              {hints[r] && <Note c="var(--ink-2)">{hints[r]}</Note>}
            </div>
          ))}

          <DesktopSetup setup={raw.setup} />

          {warnings.length > 0 && <Head k="WARNINGS" />}
          {warnings.map((w, i) => (
            <Note key={i} c="var(--amber)">{w}</Note>
          ))}

          <HostIdentity ident={raw.identity} />

          {permKeys.length > 0 && <Head k="PERMISSIONS" />}
          {permKeys.map((k) => (
            <Row key={k}>
              <span style={mono}>{k}</span>
              <span style={{ marginLeft: 'auto' }}>
                {isPlain(permissions[k]) && permissions[k] !== ''
                  ? <Tag>{String(permissions[k])}</Tag>
                  : <TriTag v={permissions[k]} />}
              </span>
            </Row>
          ))}

          {Object.keys(deps).length > 0 && <Head k="LIBRARIES" />}
          {Object.keys(deps).length > 0 && (
            <Row>
              <span style={{ display: 'flex', gap: 5, flexWrap: 'wrap' }}>
                {Object.keys(deps).map((k) => (
                  <Tag key={k} c={deps[k] ? 'var(--green)' : 'var(--ink-2)'}>{k}</Tag>
                ))}
              </span>
            </Row>
          )}

          {Object.keys(binaries).length > 0 && <Head k="TOOLS" />}
          {Object.keys(binaries).length > 0 && (
            <Row>
              <span style={{ display: 'flex', gap: 5, flexWrap: 'wrap' }}>
                {Object.keys(binaries).map((k) => (
                  <Tag key={k} c={binaries[k] ? 'var(--green)' : 'var(--ink-2)'}>{k}</Tag>
                ))}
              </span>
            </Row>
          )}

          {Object.keys(flags).length > 0 && <Head k="HOST RAILS" />}
          {Object.keys(flags).map((k) => (
            <Row key={k}>
              <span style={{ ...mono, fontSize: 'var(--n-fs-meta)' }}>{k}</span>
              <span style={{ marginLeft: 'auto' }}>
                <Tag c={flags[k] ? 'var(--green)' : 'var(--ink-2)'}>{flags[k] ? 'on' : 'off'}</Tag>
              </span>
            </Row>
          ))}

          <Row>
            <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>fingerprint</span>
            <span style={{ ...mono, marginLeft: 'auto', fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
              {String((raw && raw.fingerprint) || EM).slice(0, 16)}
            </span>
          </Row>
          <Note>
            Observe-only: this probe never prompts for a permission, installs a library or
            escalates. An <b>unknown</b> permission means it could not be established
            without doing one of those things, so Nerva declines to guess.
          </Note>
        </>
      )}

      <Head k="OPERATOR BENCHMARK (S1)" />
      {bench.d && !bench.d.recorded && (
        <>
          <Row>
            <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>never run</span>
            <span style={{ marginLeft: 'auto' }}>
              <Tag c="var(--ink-2)">{bench.d.tasks ?? EM} task(s)</Tag>
            </span>
          </Row>
          {/* Not a zero score: nobody has measured, which is a different claim. */}
          <Note c="var(--ink-2)">
            {String(bench.d.reason || '')} — run <span style={mono}>{String(bench.d.how || '')}</span>.
          </Note>
        </>
      )}
      {bench.d && bench.d.recorded && (
        <>
          <Row>
            <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>result</span>
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
              <Tag c={bench.d.governance_clean ? 'var(--green)' : 'var(--red)'}>
                {bench.d.governance_clean ? 'governance clean' : 'governance breach'}
              </Tag>
              {bench.d.stale && <Tag c="var(--amber)">stale</Tag>}
            </span>
          </Row>
          {/* The backend's sentence, verbatim. It always says "hermetic"; this panel
              never composes a rate of its own from the counts. */}
          <Note c={bench.d.governance_clean ? 'var(--ink-2)' : 'var(--red)'}>
            {String(bench.d.headline || '')}
          </Note>
          {bench.d.stale && (
            <Note c="var(--amber)">
              This result was measured against a different set of questions, so it is not a
              score for the current pack. Re-run the benchmark.
            </Note>
          )}
          {Object.keys(bench.d.by_surface || {}).sort().map((surface) => (
            <Row key={surface}>
              <span style={{ ...mono, fontSize: 'var(--n-fs-meta)' }}>{surface}</span>
              <span style={{ marginLeft: 'auto', display: 'flex', gap: 5 }}>
                <Tag c="var(--green)">{bench.d.by_surface[surface].passed} passed</Tag>
                {bench.d.by_surface[surface].failed > 0 && (
                  <Tag c="var(--red)">{bench.d.by_surface[surface].failed} failed</Tag>
                )}
                {bench.d.by_surface[surface].skipped > 0 && (
                  <Tag c="var(--ink-2)">{bench.d.by_surface[surface].skipped} skipped</Tag>
                )}
              </span>
            </Row>
          ))}
        </>
      )}
      <Row>
        <button
          className="tool-btn" title="show the benchmark questions and their live twins"
          onClick={() => {
            if (pack) { setPack(null); return; }
            apiGet(BENCH_PACK_PATH).then(setPack).catch(() => setPack(null));
          }}
        >{pack ? 'hide questions' : 'questions'}</button>
      </Row>
      {pack && (pack.tasks || []).map((task: any) => (
        <Row key={task.id}>
          <span style={{ ...mono, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{task.surface}</span>
          <span style={{ fontSize: 'var(--n-fs-meta)' }}>{task.describe}</span>
          {task.negative_control && (
            <span style={{ marginLeft: 'auto' }}>
              {/* Labelled so its expected failure never reads as a defect. */}
              <Tag c="var(--ink-2)">negative control</Tag>
            </span>
          )}
        </Row>
      ))}
    </Card>
  );
}

export default HostReadinessPanel;
