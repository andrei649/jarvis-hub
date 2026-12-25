import React, { useEffect, useId, useState } from 'react';
import { apiPost } from '../api/client';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { decisionsHref, openDecisionsCard } from '../docket/links';

type Item = { id: string; label: string; depends_on: string[]; tier: string | null };
type Situation = { id: string; kind: string; count: number; facts: number[] };
type Review = { ok: true; id: string; review: string; tiers_available: boolean; items: Item[];
  situations: Situation[]; search_copies: { id: string; store: string }[]; unread_places: string[]; unmarked_copies: number };

function validReview(value: any, id: string): value is Review {
  return value?.ok === true && value.id === id && /^[0-9a-f]{64}$/.test(value.review)
    && typeof value.tiers_available === 'boolean' && Array.isArray(value.items)
    && value.items.length > 0 && value.items.some((item: any) => item?.id === id)
    && new Set(value.items.map((item: any) => item?.id)).size === value.items.length
    && value.items.every((item: any) => typeof item?.id === 'string' && item.id.length > 0
      && typeof item.label === 'string' && Array.isArray(item.depends_on)
      && item.depends_on.every((dep: any) => typeof dep === 'string')
      && (item.tier === null || typeof item.tier === 'string'))
    && Array.isArray(value.situations) && value.situations.every((row: any) => typeof row?.id === 'string'
      && typeof row.kind === 'string' && Number.isInteger(row.count) && Array.isArray(row.facts))
    && Array.isArray(value.search_copies) && value.search_copies.every((row: any) => typeof row?.id === 'string')
    && Array.isArray(value.unread_places) && value.unread_places.every((place: any) => typeof place === 'string')
    && Number.isInteger(value.unmarked_copies);
}

export function useRomanian(): boolean {
  const [ro, setRo] = useState(() => document.documentElement.lang === 'ro');
  useEffect(() => {
    const sync = () => setRo(document.documentElement.lang === 'ro');
    const observer = new MutationObserver(sync);
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['lang'] });
    return () => observer.disconnect();
  }, []);
  return ro;
}

type Scope = { tracking: string[]; living: string[]; situations: string[]; facts: number[]; copies: string[]; later: string[] };

export function memoryApprovalScope(task: any): Scope | null {
  if (task?.kind !== 'memory.forget') return null;
  const { ids, tier_ids: living, situation_ids: situations, fact_ids: facts, copy_ids: copies, unread_places: later, preview } = task.payload || {};
  const same = (value: any, shown: any, kind: string) => Array.isArray(value)
    && value.every((id: any) => typeof id === kind && id !== '') && new Set(value).size === value.length
    && JSON.stringify(value) === JSON.stringify(shown);
  if (!same(ids, preview?.tracking_ids, 'string') || !ids.length || !same(living, preview.living_tier_ids, 'string')
    || !same(situations, preview.situation_ids, 'string') || !same(facts, preview.timeline_fact_ids, 'number')
    || !same(copies, preview.search_copy_ids, 'string') || !same(later, preview.deleted_when_they_answer, 'string')
    || ![...living, ...situations].every((id: string) => ids.includes(id))) return null;
  return { tracking: ids, living, situations, facts, copies, later };
}

/** One kind of record that goes with the tracking IDs; nothing when there is none. */
function AlsoRemoved({ title, rows }: { title: string; rows: (string | number)[] }) {
  return rows.length === 0 ? null : <><strong>{title} ({rows.length})</strong>
    <ul>{rows.map((row) => <li key={row}>{row}</li>)}</ul></>;
}

export function MemoryApprovalScope({ task }: { task: any }) {
  const ro = useRomanian();
  const scope = memoryApprovalScope(task);
  return <div role="region" aria-label={ro ? 'Domeniul ștergerii memoriei' : 'Reviewed memory removal scope'}
    style={{ margin: '6px 0 10px 12px', maxWidth: '100%', overflowWrap: 'anywhere' }}>
    {!scope ? <p role="alert">{ro ? 'Domeniul ștergerii nu este disponibil sau nu corespunde cererii. Nu aproba.'
      : 'Removal scope is unavailable or does not match the request. Do not approve.'}</p> : <>
      <p>{ro ? 'Aprobarea va șterge definitiv ID-urile de urmărire de mai jos și ID-urile cu corespondent în nivelurile de memorie, după o nouă verificare.'
        : 'Approval permanently removes these tracking IDs and matching living tier IDs after a fresh recheck.'}</p>
      <p>{ro ? 'Conversațiile originale și rezumatele lor, faptele salvate, graful de memorie, copiile de siguranță și vault-ul rămân.'
        : 'Original chats and their summaries, saved facts, the memory graph, backups and vault remain.'}</p>
      <strong>{ro ? 'ID-uri de urmărire' : 'Tracking IDs'} ({scope.tracking.length})</strong>
      <ul>{scope.tracking.map((id) => <li key={id}>{id}</li>)}</ul>
      <strong>{ro ? 'ID-uri din nivelurile de memorie' : 'Living tier IDs'} ({scope.living.length})</strong>
      {scope.living.length ? <ul>{scope.living.map((id) => <li key={id}>{id}</li>)}</ul>
        : <p>{ro ? 'Niciun corespondent.' : 'No matches.'}</p>}
      <AlsoRemoved title={ro ? 'Situații observate' : 'Situations noticed'} rows={scope.situations} />
      <AlsoRemoved title={ro ? 'Fapte din cronologie' : 'Timeline facts'} rows={scope.facts} />
      <AlsoRemoved title={ro ? 'Copii în memoria de căutare' : 'Copies in search memory'} rows={scope.copies} />
      <AlsoRemoved title={ro ? 'Nu răspund acum; își șterg copiile când răspund' : 'Not answering now; their copies are deleted when they answer'} rows={scope.later} />
    </>}
  </div>;
}

export function MemoryRemovalReview({ id, onClose, onRefresh }: {
  id: string; onClose: () => void; onRefresh: () => void;
}) {
  const titleId = useId();
  const ro = useRomanian();
  const [attempt, setAttempt] = useState(0);
  const [review, setReview] = useState<Review | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [pending, setPending] = useState<number | null>(null);

  useEffect(() => {
    let active = true;
    setReview(null);
    setMessage('');
    setPending(null);
    setBusy(true);
    apiPost('/api/memory/decay/forget', { id, preview: true }, { admin: true })
      .then((r) => {
        if (!active) return;
        if (validReview(r, id)) setReview(r);
        else setMessage(ro ? 'Revizuirea nu este disponibilă. Reîncarcă și verifică din nou.' : 'Review unavailable. Refresh and review again.');
      })
      .catch((err) => {
        if (!active) return;
        setMessage(err?.status === 404 ? (ro ? `ID negăsit · ${id}` : `not found · ${id}`)
          : err?.status === 409 ? (ro ? 'Datele s-au schimbat. Reîncarcă și verifică din nou.' : 'Review changed. Refresh and review again.')
          : (ro ? 'Revizuirea nu este disponibilă. Reîncarcă și verifică din nou.' : 'Review unavailable. Refresh and review again.'));
      })
      .finally(() => { if (active) setBusy(false); });
    return () => { active = false; };
  }, [id, attempt]);

  const confirm = async () => {
    if (!review || busy) return false;
    setBusy(true);
    try {
      const result: any = await apiPost('/api/memory/decay/forget',
        { id, confirm: true, review: review.review }, { admin: true });
      setReview(null);
      const taskId = typeof result?.pending === 'string' && /^[1-9]\d*$/.test(result.pending) ? Number(result.pending) : NaN;
      if (result?.ok === true && Number.isSafeInteger(taskId)) {
        setPending(taskId);
        setMessage(ro ? 'Ștergerea a fost cerută. Nu a fost șters nimic. Sunt necesare aprobarea separată și o nouă verificare.'
          : 'Removal requested. No records have been deleted. A separate approval and recheck are required.');
      } else {
        setMessage(ro ? 'Starea cererii este incertă. Verifică mai întâi lista de aprobări.' : 'Queue outcome uncertain. Check Decision Inbox before retrying.');
      }
    } catch (err: any) {
      setReview(null);
      setMessage(err?.status === 404 ? (ro ? `ID negăsit · ${id}. Reîncarcă și verifică din nou.` : `not found · ${id}. Refresh and review again.`)
        : err?.status === 409 ? (ro ? 'Datele s-au schimbat. Reîncarcă și verifică din nou.' : 'Review changed. Refresh and review again.')
        : (ro ? 'Starea cererii este incertă. Verifică mai întâi lista de aprobări.' : 'Queue outcome uncertain. Check Decision Inbox before retrying.'));
    } finally {
      setBusy(false);
      onRefresh();
    }
    return true;
  };

  const anchors = new Map(review?.items.map((item, index) => [item.id, `${titleId}-item-${index}`]) || []);
  const dependents = review ? review.items.length - 1 : 0;

  return <div style={{ marginTop: 8 }}>
    {busy && !review && <div role="status">{ro ? 'Se încarcă revizuirea ștergerii…' : 'Loading removal review…'}</div>}
    {review && <div role="dialog" aria-labelledby={titleId} aria-modal="false"
      style={{ border: '1px solid var(--amber)', borderRadius: 4, padding: 8, background: 'var(--surface)' }}>
      <h3 id={titleId}>{ro ? 'Verifică ștergerea memoriei' : 'Review memory removal'}</h3>
      <p>{ro
        ? `1 înregistrare selectată și ${dependents} ${dependents === 1 ? 'înregistrare dependentă suplimentară' : 'înregistrări dependente suplimentare'} (${review.items.length} înregistrări de urmărire în total). După aprobare și o nouă verificare, se șterg și înregistrările cu aceleași ID-uri din nivelurile de memorie încărcate.`
        : `1 selected record and ${dependents} additional dependent record${dependents === 1 ? '' : 's'} (${review.items.length} decay tracking records total). After approval and a fresh recheck, matching same-ID records in loaded memory tiers would also be removed.`}</p>
      <p>{ro ? 'Conversațiile originale și rezumatele lor, faptele salvate, graful de memorie, copiile de siguranță și vault-ul rămân. Ștergerea aprobată nu poate fi anulată.'
        : 'Original chats and their summaries, saved facts, the memory graph, backups and vault remain. Approved removal cannot be undone.'}</p>
      {!review.tiers_available && <p>{ro ? 'Nu există un fișier de nivel încărcat. Revizuirea acoperă doar urmărirea decăderii.'
        : 'No loaded tier file exists, so this review covers decay tracking only.'}</p>}
      <ul>{review.items.map((item) => <li key={item.id} id={anchors.get(item.id)} style={{ overflowWrap: 'anywhere' }}>
        <strong>{item.id}</strong> · {item.label || (ro ? '(fără etichetă)' : '(no label)')} · {item.tier ? `${ro ? 'nivel' : 'tier'}: ${item.tier}` : (ro ? 'fără corespondent într-un nivel încărcat' : 'no loaded tier match')}
        {item.depends_on.length > 0 && <span> · {ro ? 'depinde de' : 'depends on'} {item.depends_on.map((dep, i) => <React.Fragment key={`${dep}-${i}`}>
          {i > 0 ? ', ' : ''}{anchors.has(dep) ? <a href={`#${anchors.get(dep)}`}>{dep}</a>
            : <span>{dep} ({ro ? 'păstrat' : 'kept'})</span>}
        </React.Fragment>)}</span>}
      </li>)}</ul>
      <AlsoRemoved title={ro ? 'Situații observate, cu faptele lor din cronologie' : 'Situations noticed, with their timeline facts'}
        rows={review.situations.map((row) => `${row.id} · ${row.kind} · ${ro ? 'văzută de' : 'seen'} ${row.count}× · ${ro ? 'fapte' : 'facts'}: ${row.facts.join(', ') || (ro ? 'niciunul' : 'none')}`)} />
      <AlsoRemoved title={ro ? 'Copii în memoria de căutare' : 'Copies in search memory'}
        rows={review.search_copies.map((row) => `${row.id} · ${row.store}`)} />
      {review.unread_places.length > 0 && <p role="note">{ro
        ? `Qdrant la ${review.unread_places.join(', ')}, folosit înainte, nu răspunde, deci copiile de acolo nu pot fi listate. Sunt șterse când răspunde.`
        : `Qdrant at ${review.unread_places.join(', ')}, used before, does not answer, so copies kept there cannot be listed. They are deleted when it answers.`}</p>}
      {review.unmarked_copies > 0 && <p role="note">{ro
        ? `${review.unmarked_copies} copii mai vechi din aceeași conversație nu spun din ce mesaj provin, deci rămân. Șterge conversația ca să le elimini.`
        : `${review.unmarked_copies} older search copies from the same chat do not say which message they came from, so they stay. Delete the chat to remove them.`}</p>}
      <ConfirmAction tier={RISK_TIER.IRREVERSIBLE_OR_MONEY} label="removal" armed
        phrase="REMOVE" armedLabel={ro ? 'cere ștergerea' : 'request removal'} prompt={ro ? 'Scrie REMOVE pentru a cere aprobarea ștergerii ireversibile.' : 'Type REMOVE to request approval for irreversible removal.'}
        cancelLabel={ro ? 'anulează' : 'cancel'} inputLabel={ro ? 'scrie REMOVE pentru a confirma cererea de ștergere' : 'type REMOVE to confirm removal'}
        disabled={busy} busy={busy} repeatConfirms={false} onConfirm={confirm} onCancel={onClose}
        groupLabel={ro ? 'Confirmă cererea de ștergere verificată' : 'Confirm reviewed memory removal'} />
    </div>}
    {message && <div role={pending ? 'status' : 'alert'}>{message} {pending && <>{ro ? 'Sarcină în așteptare' : 'Pending task'} <strong>{pending}</strong>. <a href={decisionsHref(pending)} onClick={(event) => { event.preventDefault(); openDecisionsCard(pending); }}>{ro ? 'Deschide lista de aprobări' : 'Open Decision Inbox'}</a>.</>}</div>}
    {message && !pending && <button className="tool-btn" type="button" disabled={busy} onClick={() => setAttempt((n) => n + 1)}>{ro ? 'verifică din nou' : 'review again'}</button>}
    {!review && <button className="tool-btn" type="button" onClick={onClose}>{ro ? 'anulează' : 'cancel'}</button>}
  </div>;
}
