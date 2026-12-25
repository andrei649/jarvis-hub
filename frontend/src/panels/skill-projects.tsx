/* H343 — the skills a project carries (.nerva/skills, .hermes/skills, .agents/skills). They are
   used by the sessions that work in the project once its owner trusts it. The hub decides what loads
   and says why something does not (GET /api/skill-projects…); this shows it and sends the
   owner's three decisions: trust, end the trust, approve one skill's exact files. */
import React, { useState } from 'react';
import { useApi, actA, arr, codeS, mono, note as noteS, refusalReason, Row, State, Tag } from '../panel-kit';
import { PackageScan } from './package-scan';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { LABEL } from '../theme/type';

const small = { ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', overflowWrap: 'anywhere' as const };

const TRUST = {
  trusted: ['trusted', 'var(--green)'],
  untrusted: ['not trusted', 'var(--amber)'],
  changed: ['another repository is there now', 'var(--red)'],
} as Record<string, string[]>;

/** Every file of one project skill, and the approval of exactly those files. */
function ProjectSkillReview({ root, path, onDecided }: { root: string; path: string; onDecided: () => void }) {
  const { d, e, loading } = useApi(`/api/skill-projects/skill?root=${encodeURIComponent(root)}&path=${encodeURIComponent(path)}`, true, true);
  const [said, setSaid] = useState('');
  const files = arr(d, 'files');
  const whole = files.length > 0 && !(d.more_files > 0) && files.every((f: any) => typeof f.text === 'string' && !f.truncated);
  return (
    <div data-testid={`project-skill-review-${path}`} style={{ padding: '4px 0 8px 18px' }}>
      <State e={e} loading={loading} n={d ? files.length : undefined} />
      {d && <PackageScan scan={d.scan || {}} />}
      {files.map((f: any) => <div key={f.path} style={{ marginTop: 6 }}>
        <span style={{ ...mono, color: 'var(--accent-light)' }}>{f.path}</span>{' '}
        {f.truncated && <Tag c="var(--amber)">cut short</Tag>}
        {typeof f.text === 'string' ? <pre style={{ ...codeS, whiteSpace: 'pre-wrap', maxHeight: 260, overflow: 'auto' }}>{f.text}</pre>
          : <Tag c="var(--amber)">not shown (binary, a link or unreadable)</Tag>}
      </div>)}
      {d && d.more_files > 0 && <div style={small}>{d.more_files} more file(s) not shown</div>}
      {d && !d.approved && typeof d.fingerprint === 'string' && <div style={{ marginTop: 6 }}>
        {!whole && <div style={{ ...small, color: 'var(--amber)' }}>Some of it is not shown here: read the files in the project before you approve.</div>}
        <ConfirmAction tier={RISK_TIER.REVERSIBLE} label="Approve these files" ariaLabel={`approve ${path}`}
          armedLabel="approve" prompt="its text may load and its code may run, until a file of it changes"
          disabled={d.scan?.verdict === 'dangerous' || !d.scan}
          onConfirm={() => actA('/api/skill-projects/approve', { root, path, expected_fingerprint: d.fingerprint },
            () => { setSaid('approved'); onDecided(); }, (err: any) => setSaid(`refused · ${refusalReason(err)}`))} />
      </div>}
      {said && <div role="status" style={small}>{said}</div>}
    </div>
  );
}

function ProjectDetail({ root, trust, onDecided }: { root: string; trust: string; onDecided: () => void }) {
  const { d, e, loading, reload } = useApi(`/api/skill-projects/project?root=${encodeURIComponent(root)}`, true, true);
  const [open, setOpen] = useState('');
  const rows = arr(d, 'skills');
  return (
    <div style={{ padding: '2px 0 8px 14px' }}>
      <State e={e} loading={loading} n={d ? rows.length : undefined} />
      {rows.map((s: any) => <React.Fragment key={s.path}>
        <Row>
          <div style={{ minWidth: 0, overflowWrap: 'anywhere' }}>
            <span style={mono}>{s.name}</span>{' '}
            {s.state ? <Tag c="var(--amber)">not used</Tag> : <Tag c="var(--green)">in use</Tag>}{' '}
            {s.approved && <Tag c="var(--green)">approved by you</Tag>}{' '}
            {s.verdict && s.verdict !== 'safe' && <Tag c={s.verdict === 'dangerous' ? 'var(--red)' : 'var(--amber)'}>{s.verdict}</Tag>}
            <div style={small}>{s.path}{s.reason && trust === 'trusted' ? ` · ${s.reason}` : ''}</div>
          </div>
          <button className="tool-btn" style={{ marginLeft: 'auto' }} aria-expanded={open === s.path}
            aria-label={`review ${s.path}`} onClick={() => setOpen(open === s.path ? '' : s.path)}>{open === s.path ? 'Hide' : 'Review'}</button>
        </Row>
        {open === s.path && <ProjectSkillReview root={root} path={s.path} onDecided={() => { reload(); onDecided(); }} />}
      </React.Fragment>)}
    </div>
  );
}

export function ProjectSkills() {
  const { d, e, loading, reload } = useApi('/api/skill-projects', true, true);
  const [open, setOpen] = useState('');
  const [said, setSaid] = useState<{ bad: boolean; text: string } | null>(null);
  const projects = arr(d, 'projects');
  if (!e && !loading && !projects.length) return null;
  const decide = (verb: 'trust' | 'untrust', root: string) => actA(verb === 'trust' ? '/api/skill-projects/trust' : '/api/skill-projects/untrust', { root },
    () => { setSaid({ bad: false, text: verb === 'trust' ? `trusted ${root}` : `not trusted any more: ${root}` }); setOpen(''); reload(); },
    (err: any) => setSaid({ bad: true, text: `refused · ${refusalReason(err)}` }));
  return (
    <section aria-label="Project skills" style={{ marginTop: 12 }}>
      <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>PROJECT SKILLS</div>
      {e && <p role="alert" style={small}>Project skills could not be read · {e}</p>}
      {projects.length > 0 && <p style={small}>
        A project can carry skills. The sessions that work in it use them once you trust the project; a skill whose
        files change is checked again before it loads.
      </p>}
      {projects.map((p: any) => <React.Fragment key={p.root}>
        <Row>
          <div style={{ minWidth: 0, overflowWrap: 'anywhere' }}>
            <span style={mono}>{p.root}</span>{' '}
            <Tag c={(TRUST[p.trust] || TRUST.untrusted)[1]}>{(TRUST[p.trust] || TRUST.untrusted)[0]}</Tag>
            <div style={small}>{p.exists ? `${p.skills} skill(s)` : 'the folder is gone'}</div>
          </div>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center', flexWrap: 'wrap' }}>
            {p.exists && <button className="tool-btn" aria-expanded={open === p.root} aria-label={`skills of ${p.root}`}
              onClick={() => setOpen(open === p.root ? '' : p.root)}>{open === p.root ? 'Hide' : 'Skills'}</button>}
            {p.trust !== 'trusted' && p.exists && <ConfirmAction tier={RISK_TIER.REVERSIBLE} label="Trust" ariaLabel={`trust ${p.root}`}
              armedLabel="trust" prompt="its sessions use its skills" onConfirm={() => decide('trust', p.root)} />}
            {p.trust !== 'untrusted' && <button className="tool-btn" aria-label={`stop trusting ${p.root}`}
              onClick={() => decide('untrust', p.root)}>Stop trusting</button>}
          </span>
        </Row>
        {open === p.root && <ProjectDetail root={p.root} trust={p.trust} onDecided={reload} />}
      </React.Fragment>)}
      {said && <div role="status" style={{ ...small, color: said.bad ? 'var(--amber)' : 'var(--green)' }}>{said.text}</div>}
    </section>
  );
}
