import React, { useEffect, useState } from 'react';
import { appUrl } from '../../base-path';
import { api, toApiError } from '../api/client';
import { useI18n } from '../i18n';

type Publication = { id: number; title: string; current_revision_id: number | null; sha256: string | null;
  preview: { card_count: number; version_count: number; source_manifest: { source_id: string; sha256: string }[] } | null };

export function WorkshopPublicationsPage() {
  const { locale } = useI18n();
  const [items, setItems] = useState<Publication[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const ro = locale === 'ro';

  const refresh = async () => {
    setError('');
    try {
      const response = await api.get<{ items: Publication[] }>(appUrl('/api/workspace/workshop-publications'));
      setItems(response.items);
    } catch (reason) { setError((reason as Error).message); }
  };
  useEffect(() => { void refresh(); }, []);

  const download = async (item: Publication) => {
    if (busy) return;
    setBusy(true); setError('');
    try {
      const response = await fetch(appUrl(`/api/workspace/workshop-publications/${item.id}/download`),
        { credentials: 'same-origin', cache: 'no-store' });
      if (!response.ok) throw await toApiError(response);
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = `workshop-${(item.sha256 || '').slice(0, 12)}.json`;
      document.body.appendChild(link); link.click(); link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (reason) { setError((reason as Error).message); }
    finally { setBusy(false); }
  };

  return <section>
    <h1 data-page-heading tabIndex={-1}>{ro ? 'Publicări Workshop' : 'Workshop publications'}</h1>
    <p>{ro ? 'Aici vezi doar reviziile aprobate pentru contul tău. Proprietarul poate revoca accesul viitor. Copiile descărcate rămân la deținător.' :
      'Only approved revisions granted to your account appear here. The owner can revoke future access. Downloaded copies remain with their holder.'}</p>
    <p>{ro ? 'Originalele Office și fișierele editate salvate în browserul proprietarului nu sunt incluse.' :
      'Office originals and edited binaries saved in the owner’s browser are not included.'}</p>
    <button type="button" disabled={busy} onClick={() => void refresh()}>{ro ? 'Reîncarcă' : 'Refresh'}</button>
    {items.length === 0 && <p>{ro ? 'Nicio publicare disponibilă.' : 'No publications available.'}</p>}
    <ul>{items.map((item) => <li key={item.id}>
      <strong>{item.title}</strong> · #{item.id} · <code>{item.sha256 || 'draft'}</code>
      {item.preview && <p>{item.preview.card_count} {ro ? 'carduri' : 'cards'} · {item.preview.version_count} {ro ? 'versiuni' : 'versions'} ·
        {' '}{item.preview.source_manifest.length} {ro ? 'surse' : 'sources'}</p>}
      {item.current_revision_id !== null && <button type="button" disabled={busy} onClick={() => void download(item)}>
        {ro ? 'Descarcă copia aprobată' : 'Download approved copy'}</button>}
    </li>)}</ul>
    {error && <p role="alert">{error}</p>}
  </section>;
}
