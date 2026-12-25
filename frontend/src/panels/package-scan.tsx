/* H332 — what the hub's package scan said of a skill package, shown wherever a package is
   installed or reviewed. The hub decides (GET …/install-preview, POST …/install, …/install-zip
   and GET /api/skills/pending/{name} carry `scan`); this only reads the answer out. A scan
   without a known verdict is shown as unknown, never as clean. */
import React from 'react';
import { useApi, arr, mono, note as noteS, State, Row, Tag } from '../panel-kit';
import { useRomanian } from './memory-removal';
import { showDateTime } from '../clock';

export type Finding = { rule: string; category: string; severity: string; path: string; line: number; message: string; excerpt?: string };
export type Scan = { verdict?: string; decision?: string; findings?: Finding[]; more?: number };

const COLOR = { critical: 'var(--red)', dangerous: 'var(--red)', high: 'var(--amber)', caution: 'var(--amber)', safe: 'var(--green)' };

/** The installs this scan leaves open. Anything but a plain allow or queue is closed. */
export const scanBlocks = (scan?: Scan | null) => !!scan && scan.decision !== 'allow' && scan.decision !== 'queue';

export function PackageScan({ scan, installed = false }: { scan?: Scan | null; installed?: boolean }) {
  const ro = useRomanian();
  if (!scan) return null;
  const t = (en: string, romanian: string) => ro ? romanian : en;
  const findings = Array.isArray(scan.findings) ? scan.findings : [];
  const serious = findings.filter((f) => f.severity === 'critical' || f.severity === 'high');
  const shown = serious.length ? serious : findings;
  const said = scan.verdict === 'dangerous' ? t('Package check: dangerous.', 'Verificarea pachetului: periculos.')
    : scan.verdict === 'caution' ? t('Package check: read it before you use it.', 'Verificarea pachetului: citiți-l înainte de folosire.')
      : scan.verdict === 'safe' ? t('Package check: nothing serious found. This is not a guarantee.', 'Verificarea pachetului: nimic grav găsit. Nu este o garanție.')
        : t('Package check: no answer.', 'Verificarea pachetului: fără răspuns.');
  const then = scanBlocks(scan) ? t('It cannot be installed or approved.', 'Nu poate fi instalat sau aprobat.')
    : scan.decision === 'queue' ? (installed
      ? t('It is held for your review in PENDING SKILLS and does not run until you approve it.', 'Așteaptă revizuirea în PENDING SKILLS și nu rulează până nu îl aprobați.')
      : t('It will be held for your review and will not run until you approve it.', 'Va aștepta revizuirea și nu va rula până nu îl aprobați.')) : '';
  return <div data-testid="package-scan" style={{ ...noteS, margin: '4px 0', overflowWrap: 'anywhere' }}>
    <div style={{ color: COLOR[scan.verdict || ''] || 'var(--amber)' }}>{said} {then}</div>
    {shown.length > 0 && <ul style={{ margin: '2px 0', paddingLeft: 16 }}>
      {shown.slice(0, 12).map((f) => <li key={`${f.rule}-${f.path}-${f.line}`}>
        <span style={{ color: COLOR[f.severity] || 'var(--ink-2)' }}>{f.severity}</span>
        {' · '}<span style={mono}>{f.path ? `${f.path}:${f.line}` : t('the whole package', 'tot pachetul')}</span>{' · '}{f.message}
        {f.excerpt && <> · <code>{f.excerpt}</code></>}
      </li>)}
    </ul>}
    {(shown.length > 12 || Number(scan.more) > 0) && <div>{t('More findings are not shown.', 'Mai sunt constatări neafișate.')}</div>}
  </div>;
}

/** What was known when each package was installed, held or refused. */
export function PackageScanHistory() {
  const ro = useRomanian();
  const { d, e, loading } = useApi('/api/skills/install-scans?limit=20', true, true);
  const rows = arr(d, 'decisions');
  return <section aria-label={ro ? 'Verificări de pachete' : 'Package checks'}>
    <State e={e} loading={loading} n={1} />
    {!e && !loading && rows.length === 0 && <div style={noteS}>{ro ? 'Niciun pachet verificat încă.' : 'No package has been checked yet.'}</div>}
    {rows.map((row) => <Row key={row.id}>
      <div style={{ minWidth: 0, overflowWrap: 'anywhere' }}>
        <span style={{ ...mono, color: 'var(--accent-light)' }}>{row.name}</span>{' '}
        <Tag c={COLOR[row.verdict] || 'var(--amber)'}>{row.verdict}</Tag>{' '}
        <Tag>{String(row.outcome).replace(/_/g, ' ')}</Tag>
        <div style={noteS}>
          {showDateTime(row.at * 1000, ro ? 'ro' : 'en')} · {row.source} · {row.trust}
          {row.signature_check ? ` · ${row.signature_check}` : ''}{arr(row, 'rules').length > 0 ? ` · ${row.rules.join(', ')}` : ''}
        </div>
      </div>
    </Row>)}
  </section>;
}
