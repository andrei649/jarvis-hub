/* H610 — every plugin in one list, whoever made it: whether it is on, which addresses it may ask, where its
   data goes, and what an update added that waits for you. A shipped plugin and a UI plugin are switched here;
   an extension is agreed to, stopped and removed in the card below. */
import React, { useEffect, useRef, useState } from 'react';
import { apiPatch, apiPost, apiPut } from '../api/client';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { inTwo, useRomanian } from '../page-lang';
import { Card, Row, SaidLine, State, Tag, arr, inpS, mono, note, refusalReason, useApi, type Said } from '../panel-kit';

export const PERMISSIONS_PATH = '/api/plugins/permissions';

type Added = { kind: string; value: string };
export type PluginRow = {
  kind: string; id: string; name: string; version: string; from: string; state: string; why: string; network: string;
  hosts: string[]; configured_hosts: string[]; data: string; agents: string[] | null; may: { id: string; text: string; on: boolean }[];
  waits: Added[]; all_waits: boolean; digest: string;
};
type T = (en: string, ro: string) => string;

const wrap = { overflowWrap: 'anywhere' } as const;
const said = (error: any): string => (typeof error?.body?.detail === 'string' && error.body.detail)
  || (typeof error?.body?.error === 'string' && error.body.error) || refusalReason(error, 'no answer from the hub');

const kindOf = (kind: string, t: T) => ({ shipped: t('comes with Nerva', 'vine cu Nerva'), extension: t('extension', 'extensie'),
  ui: t('UI plugin', 'plugin de interfață') } as Record<string, string>)[kind] || kind;
const networkOf = (network: string, t: T) => ({ none: t('no network', 'fără rețea'), lan: t('your own network', 'rețeaua dumneavoastră'),
  restricted: t('only these addresses', 'doar aceste adrese'), full: t('any address on the internet', 'orice adresă de pe internet') } as Record<string, string>)[network] || network;
const dataOf = (data: string, t: T) => ({ local_only: t('data stays on this machine', 'datele rămân pe acest calculator'),
  processed: t('results leave this machine', 'rezultatele pleacă de pe acest calculator'),
  transmitted: t('your data is sent to that service', 'datele dumneavoastră sunt trimise acelui serviciu') } as Record<string, string>)[data] || data;

function stateOf(row: PluginRow, t: T): string {
  const words = ({ on: t('on', 'pornit'), off: t('off', 'oprit'), review: t('waits for your review', 'așteaptă verificarea dumneavoastră'),
    restart: t('on after a restart', 'pornit după o repornire'), safe_mode: t('off in safe mode', 'oprit în modul sigur'),
    failed: t('did not start', 'nu a pornit') } as Record<string, string>)[row.state] || row.state;
  const why = ({ shipped_off: t('Nerva ships it switched off', 'Nerva îl livrează oprit'), revoked: t('revoked', 'revocat'),
    not_activated: t('you agreed; not activated', 'ați fost de acord; neactivat'), not_agreed: t('you have not agreed', 'nu ați fost de acord'),
    descriptor_not_kept: t('its descriptor is not kept', 'descriptorul lui nu este păstrat'), safe_mode: '',
    chosen_for_videos: t('you chose it for videos under Integrations', 'l-ați ales pentru videoclipuri la Integrări') } as Record<string, string>)[row.why] ?? row.why;
  return why ? `${words}: ${why}` : words;
}

export function addedWords(item: Added, t: T): string {
  if (item.kind === 'network') return networkOf(item.value, t);
  if (item.kind === 'data') return dataOf(item.value, t);
  if (item.kind === 'host') return `${t('the address', 'adresa')} ${item.value}`;
  if (item.kind === 'agent') return item.value === 'all' ? t('use by every agent', 'folosire de către orice agent') : `${t('use by', 'folosire de către')} ${item.value}`;
  if (item.kind === 'model') return t('to ask the local model', 'să întrebe modelul local');
  if (item.kind === 'answers') return item.value === 'counts' ? t('to be told when an answer starts and ends', 'să afle când începe și se termină un răspuns')
    : t('to read the answers in the chats', 'să citească răspunsurile din conversații');
  if (item.kind === 'plugin') return t('it is new in this version', 'este nou în această versiune');
  return item.value;
}

function One({ row, t, children }: { row: PluginRow; t: T; children?: React.ReactNode }) {
  const hosts = [...row.hosts, ...row.configured_hosts.map((host) => `${host} (${t('from your settings', 'din setările dumneavoastră')})`)];
  const own = row.network === 'restricted' && !hosts.length && !row.waits.length;
  return <section aria-label={`${kindOf(row.kind, t)} ${row.id}`} style={{ ...note, borderTop: '1px solid var(--panel-line)', padding: '6px 0' }}>
    <Row><strong>{row.name}</strong>{row.name !== row.id && <span style={mono}>{row.id}</span>}<Tag>{kindOf(row.kind, t)}</Tag><Tag>{stateOf(row, t)}</Tag>{children}</Row>
    <div style={wrap}>{own ? t('only addresses that you set up yourself', 'doar adresele pe care le-ați configurat dumneavoastră') : networkOf(row.network, t)}{hosts.length > 0 && <>: <span style={mono}>{hosts.join(', ')}</span></>}; {dataOf(row.data, t)}{row.agents
      && <>; {t('used by', 'folosit de')} {!row.agents.length ? t('no agent', 'niciun agent') : row.agents.includes('all') ? t('every agent', 'orice agent') : row.agents.join(', ')}</>}</div>
    {row.may.map((item) => <div key={item.id} style={wrap}>{item.on ? t('may', 'poate') : t('may not', 'nu poate')}: {item.text}</div>)}
    {row.waits.length > 0 && <div role="note" style={wrap}><strong>{row.all_waits ? t('It asks for more than you agreed to, so nothing of it runs', 'Cere mai mult decât ați acceptat, deci nimic din el nu rulează')
      : t('It asks for more than you agreed to. It goes on with the above', 'Cere mai mult decât ați acceptat. Continuă cu cele de mai sus')}:</strong>
      <ul style={{ margin: '2px 0', paddingLeft: 18 }}>{row.waits.map((item) => <li key={`${item.kind} ${item.value}`}>{addedWords(item, t)}</li>)}</ul></div>}
  </section>;
}

/** *stamp* moves when a card beside this one changed something. */
export function PluginPermissions({ stamp = 0 }: { stamp?: number }) {
  const t = inTwo(useRomanian());
  const { d, e, loading, reload } = useApi(PERMISSIONS_PATH, true, true);
  const [find, setFind] = useState('');
  const [busy, setBusy] = useState(false);
  const [line, setLine] = useState<Said>(null);
  const seen = useRef(stamp);
  useEffect(() => { if (seen.current !== stamp) { seen.current = stamp; reload(); } }, [stamp, reload]);
  const rows: PluginRow[] = arr(d, 'plugins'), unread: { kind: string; detail: string }[] = arr(d, 'unread'), gone: string[] = arr(d, 'gone');
  const store = (d as any)?.review_store as string | undefined;
  const waiting = rows.filter((row) => row.waits.length > 0 && row.state !== 'off');
  const wanted = find.trim().toLowerCase();
  const shown = rows.filter((row) => !wanted || [row.id, row.name, ...row.hosts, ...row.configured_hosts].some((text) => text.toLowerCase().includes(wanted)));

  const run = async (work: () => Promise<string>) => {
    if (busy) return;
    setBusy(true); setLine(null);
    try { setLine({ text: await work() }); } catch (error) { setLine({ text: `${t('Refused', 'Refuzat')}: ${said(error)}`, bad: true }); }
    setBusy(false); reload();
  };
  const turn = (row: PluginRow) => run(async () => {
    const on = row.state === 'off';
    if (row.kind === 'ui') await apiPatch(`/api/ui-plugins/${row.id}`, { enabled: on }, { admin: true });
    else {
      const done = await apiPut<{ enabled: boolean; persisted: boolean }>(`/plugins/${encodeURIComponent(row.id)}/toggle`, undefined, { admin: true });
      if (done.enabled !== on) return t(`${row.name} was switched from somewhere else at the same time; look at its state.`, `${row.name} a fost comutat în același timp din altă parte; uitați-vă la starea lui.`);
      if (!done.persisted) return t(`${row.name} is ${on ? 'on' : 'off'} until the hub restarts.`, `${row.name} este ${on ? 'pornit' : 'oprit'} până la repornirea hubului.`);
    }
    return on ? t(`${row.name} is on.`, `${row.name} este pornit.`) : t(`${row.name} is off, also after an update.`, `${row.name} este oprit, și după o actualizare.`);
  });
  const allow = (row: PluginRow) => run(async () => {
    await apiPost(`/api/plugins/permissions/${encodeURIComponent(row.id)}/review`, { digest: row.digest }, { admin: true });
    return t(`${row.name} may now do what is listed for it.`, `${row.name} poate face acum ce este trecut la el.`);
  });
  const buttons = (row: PluginRow) => <>
    {row.kind === 'shipped' && row.waits.length > 0 && row.state !== 'safe_mode' && <ConfirmAction tier={RISK_TIER.REVERSIBLE} label={t('allow it', 'permite')}
      ariaLabel={`${t('Allow what waits for', 'Permite ce așteaptă la')} ${row.name}`} disabled={busy} onConfirm={() => allow(row)} />}
    {row.kind !== 'extension' && row.state !== 'safe_mode' && row.why !== 'chosen_for_videos' && !(row.kind === 'shipped' && row.state === 'off' && row.all_waits) && <button type="button" className="tool-btn" disabled={busy}
      aria-label={`${row.state === 'off' ? t('Turn on', 'Pornește') : t('Turn off', 'Oprește')} ${row.name}`} onClick={() => void turn(row)}>
      {row.state === 'off' ? t('turn on', 'pornește') : t('turn off', 'oprește')}</button>}
    {row.kind === 'extension' && <span>{t('agree, stop or remove it below', 'acordul, oprirea și eliminarea sunt mai jos')}</span>}
  </>;

  return <Card title={t('WHAT PLUGINS MAY DO', 'CE POT FACE PLUGINURILE')} sub={t('those that come with Nerva, extensions and UI plugins', 'cele care vin cu Nerva, extensiile și pluginurile de interfață')} onReload={reload}>
    <State e={e} loading={loading && !d} n={1} />
    {store === 'unreadable' && <div role="alert" style={{ ...note, color: 'var(--amber)' }}>{t('The record of what you reviewed cannot be read, so every plugin waits for you again.', 'Evidența verificărilor dumneavoastră nu poate fi citită, deci toate pluginurile vă așteaptă din nou.')}</div>}
    {store === 'unwritable' && <div role="alert" style={{ ...note, color: 'var(--amber)' }}>{t('What the plugins may do now could not be recorded, so a later update cannot be compared with it. The log of the hub says why.', 'Ce pot face pluginurile acum nu a putut fi notat, deci o actualizare viitoare nu va putea fi comparată. Jurnalul hubului spune de ce.')}</div>}
    {waiting.length > 0 && <h3 style={{ ...note, margin: '0 0 4px' }}>{t('Waiting for you', 'Vă așteaptă')}</h3>}
    {waiting.map((row) => <One key={`${row.kind} ${row.id}`} row={row} t={t}>{buttons(row)}</One>)}
    <SaidLine said={line} />
    {rows.length > 0 && <details>
      <summary style={note}>{t(`All plugins (${rows.length}, ${rows.filter((row) => row.state === 'on').length} on)`, `Toate pluginurile (${rows.length}, ${rows.filter((row) => row.state === 'on').length} pornite)`)}</summary>
      <input aria-label={t('Find a plugin or an address', 'Caută un plugin sau o adresă')} placeholder={t('Find a plugin or an address', 'Caută un plugin sau o adresă')} value={find}
        onChange={(event) => setFind(event.target.value)} style={{ ...inpS, width: 260, maxWidth: '100%', margin: '6px 0' }} />
      {!shown.length && <div style={note}>{t('No plugin has that.', 'Niciun plugin nu are așa ceva.')}</div>}
      {shown.map((row) => <One key={`${row.kind} ${row.id}`} row={row} t={t}>{buttons(row)}</One>)}
    </details>}
    {rows.length > 0 && <div style={note}>{t('The chat over Telegram, the model providers and MCP servers are no plugins and have switches of their own.', 'Conversația prin Telegram, furnizorii de modele și serverele MCP nu sunt pluginuri și au comutatoarele lor.')}</div>}
    {unread.map((row) => <div key={row.kind} role="note" style={note}>{t('Not in this list', 'Nu sunt în această listă')}: {kindOf(row.kind, t)}. {row.detail}</div>)}
    {gone.length > 0 && <div style={{ ...note, ...wrap }}>{t('Switched off in your settings, but not in this version of Nerva any more', 'Oprite în setările dumneavoastră, dar nu mai există în această versiune Nerva')}: <span style={mono}>{gone.join(', ')}</span></div>}
  </Card>;
}
