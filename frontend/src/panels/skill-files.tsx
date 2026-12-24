/* H147 — a skill's files as text, and what the scan of a source's skill found.
   Everything here was written by someone else, so it is only ever rendered as text. */
import React from 'react';
import { Row, Tag, arr, mono, note as noteS } from '../panel-kit';
import { LABEL } from '../theme/type';
import { PackageScan } from './package-scan';

const META: React.CSSProperties = { ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' };
export const CODE_BOX: React.CSSProperties = { ...mono, fontSize: 'var(--n-fs-meta)', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere',
  margin: '4px 0 0', padding: 6, maxHeight: 320, overflow: 'auto', background: 'var(--surface)',
  border: '1px solid var(--panel-line)', borderRadius: 4 };

/** Why a file's text is not (all) shown, or ''. */
export function fileState(f: any): string {
  if (f.symlink) return 'a link · not read';
  if (f.unreadable) return 'could not be read';
  if (f.binary) return 'not text';
  return f.truncated ? 'cut short here' : '';
}

export function SkillFiles({ files, more = 0 }: { files: any[]; more?: number }) {
  return <>
    {files.map((f) => (
      <details key={f.path} data-testid="skill-file" open={f.path === 'SKILL.md'} style={{ marginTop: 6 }}>
        <summary style={{ cursor: 'pointer', fontSize: 'var(--n-fs-meta)' }}>
          <span style={mono}>{String(f.path)}</span>
          {f.size != null && <span style={META}> · {Number(f.size).toLocaleString()} bytes</span>}
          {fileState(f) && <span style={{ ...META, color: 'var(--amber)' }}> · {fileState(f)}</span>}
        </summary>
        {typeof f.text === 'string' && <pre tabIndex={0} aria-label={`text of ${f.path}`} style={CODE_BOX}>{f.text}</pre>}
      </details>
    ))}
    {more > 0 && <div style={{ ...META, color: 'var(--amber)' }}>{more} more file(s) are not listed here</div>}
  </>;
}

/** What `code_guidance` found, one line a pattern. */
export function CodeWarnings({ rows }: { rows: any[] }) {
  return <>{rows.map((w, i) => (
    <div key={i} style={{ ...META, color: 'var(--amber)' }}>
      <span style={mono}>{String(w.path || 'SKILL.md')}{w.line ? `:${w.line}` : ''}</span> · {String(w.message || w.rule)}
    </div>
  ))}</>;
}

export function SourcePreview({ view }: { view: any }) {
  const scan = view.scan || {};
  const access = view.access || {};
  const findings = Number(scan.findings) || 0;
  const needs: [string, any[]][] = [
    ['environment variables it needs', arr(access, 'required_env')],
    ['files it needs', arr(access, 'required_credential_files')],
    ['variables it mentions but does not declare', arr(access, 'undeclared_env_mentions')],
    ['systems it is for', arr(access, 'platforms')],
  ];
  return (
    <section data-testid="source-preview" aria-label={`preview of ${view.skill}`}
      style={{ padding: '6px 0 8px 10px', borderLeft: '2px solid var(--panel-line)', marginBottom: 6 }}>
      <Row>
        <Tag c={!scan.complete ? 'var(--amber)' : findings ? 'var(--red)' : 'var(--green)'}>
          {findings ? `${findings} finding(s)` : scan.complete ? 'scanned · nothing found' : 'not scanned whole'}
        </Tag>
        {view.installed && <Tag>a skill of this name is installed</Tag>}
        {view.carries_code && <Tag c="var(--amber)">{view.code_copied ? 'carries code' : 'carries code (not copied)'}</Tag>}
        {view.license && <Tag>{String(view.license)}</Tag>}
      </Row>
      {view.description && <div style={META}>{String(view.description)}</div>}
      <div style={META}>
        from <span style={mono}>{String(view.repository)}/{String(view.folder)}</span> at{' '}
        <span style={mono}>{String(view.commit)}</span>
      </div>
      {!view.installable && <div style={{ ...META, color: 'var(--amber)' }}>not installable: {String(view.reason || 'its source refuses it')}</div>}
      {view.code_copied && <>
        <PackageScan scan={view.package_check} />
        {([['Nerva can run these, only in its closed container and only after your approval', 'runs_in_container'],
          ['Nerva never runs these', 'never_run']] as const).filter(([, key]) => arr(view, key).length)
          .map(([label, key]) => <div key={key} style={META}>{label}: <span style={mono}>{arr(view, key).join(', ')}</span></div>)}
      </>}
      <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>SECURITY SCAN</div>
      {arr(scan, 'injection').map((r: any) => (
        <div key={`i-${r.path}`} style={{ ...META, color: 'var(--red)' }}>
          <span style={mono}>{String(r.path)}</span> · reads like an instruction to the model: {arr(r, 'flags').join(', ')}
        </div>
      ))}
      <CodeWarnings rows={arr(scan, 'code')} />
      {arr(scan, 'problems').map((p: any, i: number) => (
        <div key={`p-${i}`} style={{ ...META, color: 'var(--red)' }}>SKILL.md{p.field ? ` · ${p.field}` : ''} · {String(p.message || p.problem || p.code)}</div>
      ))}
      {arr(scan, 'not_scanned').length > 0 && (
        <div style={{ ...META, color: 'var(--amber)' }}>not scanned whole: <span style={mono}>{arr(scan, 'not_scanned').join(', ')}</span></div>
      )}
      <div style={META}>
        Every text file is read for: text that looks like an instruction to the model; dangerous commands, in prose
        too; risky code in Python, JavaScript, TypeScript, Go and HTML. What needs other rules is named above.
      </div>
      <div style={META}>
        {findings ? 'Read what it found before you install. ' : ''}A clean scan is not a promise: a skill from outside
        still waits for your review after it is installed.
      </div>
      {needs.filter(([, names]) => names.length).map(([label, names]) => (
        <div key={label} style={META}>{label}: <span style={mono}>{names.join(', ')}</span></div>
      ))}
      <SkillFiles files={arr(view, 'files')} more={Number(view.more_files) || 0} />
    </section>
  );
}
