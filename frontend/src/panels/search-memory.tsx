import { useState } from 'react';
import { useApi } from '../panel-kit';
import { apiPost, apiPut } from '../api/client';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { useRomanian } from './memory-removal';

type Place = { name: string; place: string; kept_after_restart: boolean; service: boolean; in_use: boolean;
  address?: string; other_computer?: boolean; agreed?: string; holds?: { address: string; deletions_owed: number }[] };

const RO: Record<string, string> = {
  sqlite: 'un fișier din acest profil, pe acest computer', memory: 'memoria Nervei, goală după repornire', qdrant: 'un serviciu Qdrant',
};

/** The places search memory can be kept, and the move from one to another while the hub runs (H432, H600). */
export function SearchMemoryPlaces({ onMoved }: { onMoved: () => void }) {
  const ro = useRomanian();
  const { d, e, reload } = useApi('/api/memory/providers');
  const [asked, setAsked] = useState<Place | null>(null);
  const [gone, setGone] = useState('');           // the address of the service whose end waits to be confirmed
  const [agreed, setAgreed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState<{ ok: boolean; text: string } | null>(null);
  const places: Place[] = Array.isArray(d?.providers) ? d.providers.filter((p: any) => p && typeof p.name === 'string') : [];
  if (!e && !places.length) return null;

  const move = async (to: Place) => {
    setBusy(true); setSaid(null);
    try {
      const r = await apiPost<any>('/api/memory/provider/move', { provider: to.name, allow: to.other_computer ? to.address : '' });
      const same = r?.asked ? (ro ? `, ${r.same} din ${r.asked} căutări au dat același răspuns` : `, ${r.same} of ${r.asked} searches answered the same`) : '';
      setSaid(r?.erased
        ? { ok: true, text: ro ? `Am mutat ${r.copied} texte${same}. Copia veche este ștearsă.` : `Moved ${r.copied} texts${same}. The old copy is erased.` }
        : { ok: false, text: (ro ? `Am mutat ${r?.copied} texte, dar copia veche nu este ștearsă încă: ` : `Moved ${r?.copied} texts, but the old copy is not gone yet: `) + String(r?.still_there || '') });
      setAsked(null); setAgreed(false);
      onMoved();
    } catch (err: any) {
      setSaid({ ok: false, text: String(err?.body?.error || (ro ? 'Mutarea nu este confirmată. Reîncarcă pagina înainte să încerci din nou.' : 'The move is not confirmed. Reload the page before trying again.')) });
    } finally { setBusy(false); reload(); }
  };

  const withdraw = async (from: Place) => {
    setBusy(true); setSaid(null);
    try {
      await apiPut('/api/admin/settings/memory', { values: { provider_consent: '' } }, { admin: true });
      const stays = !from.in_use ? '' : ro ? ` Ce are deja rămâne acolo și nu se mai caută în el. Mută memoria în sqlite ca să aduci textele înapoi și să le ștergi acolo.`
        : ' What it already holds stays there and is not searched. Move search memory to sqlite to bring it back and erase it there.';
      setSaid({ ok: true, text: (ro ? `Nu se mai trimite nimic la ${from.address}.` : `Nothing more is sent to ${from.address}.`) + stays });
      onMoved();
    } catch (err: any) {
      setSaid({ ok: false, text: String(err?.body?.error || (ro ? 'Nu este confirmat. Reîncarcă pagina ca să vezi dacă acordul mai este valabil.' : 'Not confirmed. Reload the page to see whether your agreement still stands.')) });
    } finally { setBusy(false); reload(); }
  };

  const giveUp = async (address: string) => {
    setBusy(true); setSaid(null);
    try {
      await apiPost('/api/memory/provider/gone', { address }, { admin: true });
      setSaid({ ok: true, text: ro ? `Nerva nu mai așteaptă după ${address}. Ce era acolo nu a fost șters.` : `Nerva does not wait for ${address} any more. What was there was not erased.` });
      onMoved();
    } catch (err: any) {
      setSaid({ ok: false, text: String(err?.body?.error || (ro ? 'Nu este confirmat. Reîncarcă pagina înainte să încerci din nou.' : 'Not confirmed. Reload the page before trying again.')) });
    } finally { setGone(''); setBusy(false); reload(); }
  };

  return <div role="group" aria-label={ro ? 'Unde se păstrează memoria pentru căutare' : 'Where search memory is kept'}>
    {e && <p>{ro ? 'Lista locurilor nu se poate citi acum.' : 'The list of places cannot be read now.'}</p>}
    {places.map((p) => <div key={p.name} style={{ display: 'flex', gap: 8, alignItems: 'center', padding: '4px 0', flexWrap: 'wrap' }}>
      <span style={{ flex: 1, minWidth: 160, overflowWrap: 'anywhere' }}><b>{p.name}</b> · {ro ? RO[p.name] || p.place : p.place}{p.address ? ` · ${p.address}` : ''}
        {p.other_computer ? (ro ? ' · alt computer' : ' · another computer') : ''}
        {p.other_computer && p.agreed === 'environment' ? (ro ? ' · acceptat în fișierul .env al hub-ului' : " · agreed in the hub's own environment") : ''}
        {p.other_computer && p.in_use && p.agreed === '' ? (ro ? ' · fără acordul tău: nu i se trimite nimic' : ' · without your agreement: nothing is sent to it') : ''}
        {(p.holds || []).some((h) => h.deletions_owed > 0) ? (ro ? ' · mai are de șters ce ai șters tu' : ' · still has to delete what you deleted') : ''}</span>
      {p.other_computer && p.agreed === 'setting' && <button className="tool-btn" disabled={busy} onClick={() => withdraw(p)}>
        {ro ? `retrage acordul pentru ${p.address}` : `withdraw agreement for ${p.address}`}</button>}
      {p.in_use ? <span>{ro ? 'folosit acum' : 'in use'}</span>
        : p.kept_after_restart && <button className="tool-btn" disabled={busy} onClick={() => { setAsked(p); setAgreed(false); setSaid(null); }}>
          {ro ? `mută în ${p.name}` : `move to ${p.name}`}</button>}
      {(p.holds || []).filter((h) => !p.in_use || !h.address.startsWith(`${p.address}/`)).map((h) => <button key={h.address} className="tool-btn" disabled={busy} onClick={() => { setGone(h.address); setAsked(null); setSaid(null); }}>
        {ro ? `${h.address} nu mai există` : `${h.address} is gone for good`}</button>)}
    </div>)}
    {gone && <div>
      <p>{ro ? `Nerva uită serviciul ${gone} și ce mai avea de șters acolo, ca ștergerile să nu mai aștepte după el. Dacă pornește din nou, are toate textele și trebuie să le ștergi tu.`
        : `Nerva forgets ${gone} and what it still had to delete there, so that deletions stop waiting for it. If it ever starts again, it has every text it had, and you have to delete them.`}</p>
      <ConfirmAction tier={RISK_TIER.REVERSIBLE} label="gone" armed armedLabel={ro ? 'da, nu mai există' : 'yes, it is gone'}
        cancelLabel={ro ? 'renunță' : 'cancel'} disabled={busy} busy={busy} repeatConfirms={false}
        onConfirm={() => giveUp(gone)} onCancel={() => setGone('')} groupLabel={ro ? 'Confirmă că serviciul nu mai există' : 'Confirm that the service is gone'} />
    </div>}
    {asked && <div>
      <p>{ro ? 'Fiecare text este copiat, ambele locuri primesc aceleași întrebări, apoi copia veche este ștearsă. Dacă ceva nu merge înainte de asta, nu se schimbă nimic.'
        : 'Every text is copied, both places are asked the same questions, and then the old copy is erased. If something fails before that, nothing changes.'}</p>
      {asked.other_computer && <label style={{ display: 'block' }}><input type="checkbox" checked={agreed} onChange={(ev) => setAgreed(ev.target.checked)} />
        {' '}{ro ? `Sunt de acord ca textele mele să fie trimise la ${asked.address}` : `I agree that my texts are sent to ${asked.address}`}</label>}
      <ConfirmAction tier={RISK_TIER.REVERSIBLE} label="move" armed armedLabel={ro ? `mută acum în ${asked.name}` : `move now to ${asked.name}`}
        cancelLabel={ro ? 'renunță' : 'cancel'} disabled={busy || (!!asked.other_computer && !agreed)} busy={busy} repeatConfirms={false}
        onConfirm={() => move(asked)} onCancel={() => setAsked(null)} groupLabel={ro ? 'Confirmă mutarea memoriei' : 'Confirm the move of search memory'} />
    </div>}
    {said && <p role={said.ok ? 'status' : 'alert'} style={{ overflowWrap: 'anywhere', color: said.ok ? undefined : 'var(--red)' }}>{said.text}</p>}
  </div>;
}
