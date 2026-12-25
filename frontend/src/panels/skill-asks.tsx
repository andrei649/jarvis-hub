/* H647 — what a skill package may do or needs, said in words before it is installed or approved.
   The hub reads it (GET …/install-preview and GET /api/skills/pending/{name} carry `privileges`):
   the code and the programs from the files, the rest from what the package says of itself. For an
   update the page starts with what the installed copy did not ask for. */
import React from 'react';
import { mono, note as noteS } from '../panel-kit';
import { useRomanian } from './memory-removal';

type Kind = 'code' | 'programs' | 'secrets' | 'refused_secrets' | 'credential_files' | 'packages' | 'apps' | 'tools' | 'agents' | 'commands';
export type Asks = Partial<Record<Kind, string[]>> & { more?: Partial<Record<Kind, number>> };

const WORDS: [Kind, string, string][] = [
  ['code', 'Has its own code. Nerva runs it inside itself after you approve the skill', 'Are cod propriu. Nerva îl rulează în interiorul său după ce aprobați skill-ul'],
  ['programs', 'Holds programs a model can run with its tools', 'Conține programe pe care un model le poate rula cu uneltele lui'],
  ['secrets', 'Asks you for these values, and its own code receives them', 'Vă cere aceste valori, iar codul lui le primește'],
  ['refused_secrets', 'Asks for these names, which Nerva never gives to a skill', 'Cere aceste nume, pe care Nerva nu le dă niciodată unui skill'],
  ['credential_files', 'Needs these credential files, which you put in its own folder', 'Are nevoie de aceste fișiere cu acreditări, pe care le puneți în dosarul lui'],
  ['packages', 'Expects these packages', 'Se așteaptă la aceste pachete'],
  ['apps', 'Expects these programs on this computer', 'Se așteaptă la aceste programe pe calculator'],
  ['tools', 'Expects these tools', 'Se așteaptă la aceste unelte'],
  ['agents', 'Offered to', 'Oferit agenților'],
  ['commands', 'Answers a message that starts with', 'Răspunde la un mesaj care începe cu'],
];
const listed = (asks?: Asks | null) => WORDS.filter(([kind]) => Array.isArray(asks?.[kind]) && asks![kind]!.length > 0);

export function SkillAsks({ asks, added, changedCode = [], update = false }: {
  asks?: Asks | null; added?: Asks | null; changedCode?: string[]; update?: boolean;
}) {
  const ro = useRomanian();
  const t = (en: string, romanian: string) => ro ? romanian : en;
  const lines = (from: Asks) => <ul style={{ margin: '2px 0', paddingLeft: 16 }}>
    {listed(from).map(([kind, en, romanian]) => <li key={kind}>{t(en, romanian)}: <span style={mono}>
      {kind === 'agents' && from.agents!.includes('*') ? t('every agent', 'toți agenții') : from[kind]!.join(', ')}</span>
      {Number(from.more?.[kind]) > 0 && ` ${t('and', 'și încă')} ${from.more![kind]}${t(' more', '')}`}</li>)}
  </ul>;
  const box = { ...noteS, margin: '6px 0', overflowWrap: 'anywhere' as const };
  if (!asks) {
    return <div data-testid="skill-asks" style={{ ...box, color: 'var(--amber)' }}>
      {t('What this skill may do or needs could not be read.', 'Nu s-a putut citi ce poate face sau ce cere acest skill.')}</div>;
  }
  const more = !!added && listed(added).length > 0;
  return <div data-testid="skill-asks" style={box}>
    {update && more && <div data-testid="skill-asks-new" style={{ color: 'var(--amber)' }}>
      <b>{t('New in this version', 'Nou în această versiune')}</b>{lines(added!)}</div>}
    {update && !more && <div>{t('This version asks for nothing the installed one did not.', 'Această versiune nu cere nimic în plus față de cea instalată.')}</div>}
    {update && changedCode.length > 0 && <div style={{ color: 'var(--amber)' }}>
      {t('Its code changes', 'Codul lui se schimbă')}: <span style={mono}>{changedCode.join(', ')}</span></div>}
    <details open={!update}>
      <summary style={{ cursor: 'pointer' }}>{t('What it may do or needs', 'Ce poate face sau ce cere')}</summary>
      {lines(asks)}
      <div>{t('The code and the programs are read from its files. The rest is what the package says of itself.',
        'Codul și programele sunt citite din fișierele lui. Restul este ce spune pachetul despre sine.')}</div>
    </details>
  </div>;
}
