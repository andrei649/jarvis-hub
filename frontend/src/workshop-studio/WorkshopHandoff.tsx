import React, { useEffect, useState } from 'react';
import { apiGetBlob, apiPost } from '../api/client';
import { WorkshopPublicationOwner } from './WorkshopPublication';
import './WorkshopHandoff.css';
import { defineStrings } from '../frame/strings';

type Preview = { title: string; sha256: string; bytes: number; card_count: number; version_count: number;
  source_manifest: { source_id: string; sha256: string }[]; source_labels: string[];
  cards: { title: string; kind: string; versions: number; latest_excerpt: string }[]; origin_verified: false };
type ExportPreview = { snapshot_id: string; preview: Preview };
type PickerWindow = Window & { showSaveFilePicker?: (options: { suggestedName: string;
  types: { description: string; accept: Record<string, string[]> }[] }) => Promise<{
    createWritable: () => Promise<{ write: (blob: Blob) => Promise<void>; close: () => Promise<void> }> }> };

const copy = defineStrings({
  en: { title: 'Portable board copy', preview: 'Preview copy', save: 'Choose destination and save',
    noBoard: 'Select a board to export. You can import a copy here.', importFile: 'Choose a portable file',
    inspect: 'Inspect file', import: 'Import as a new board', sources: 'Sources', cards: 'Cards', versions: 'Versions',
    unverified: 'File integrity can be checked. The file does not prove who created its content or model history.',
    copies: 'Downloaded copies remain with their holder and cannot be revoked here.',
    office: 'Office originals and edited binaries saved in this browser are not in this board copy. Open Office files and download each original and edited copy separately.',
    fallback: 'Your browser saved the file to its configured download destination.',
    saved: 'Portable copy saved.', imported: 'Copy imported as a new board.',
    error: 'Could not complete the portable copy. Check the file and try again.',
    tooLarge: 'The file exceeds the 2 MB limit.',
  },
  ro: { title: 'Copie portabilă a planșei', preview: 'Previzualizează copia', save: 'Alege destinația și salvează',
    noBoard: 'Selectează o planșă pentru export. Poți importa o copie aici.', importFile: 'Alege un fișier portabil',
    inspect: 'Verifică fișierul', import: 'Importă ca planșă nouă', sources: 'Surse', cards: 'Carduri', versions: 'Versiuni',
    unverified: 'Integritatea fișierului poate fi verificată. Fișierul nu dovedește cine a creat conținutul sau istoricul modelului.',
    copies: 'Copiile descărcate rămân la deținător și nu pot fi revocate aici.',
    office: 'Originalele Office și fișierele editate salvate în acest browser nu sunt incluse în copia planșei. Deschide Fișiere Office și descarcă separat originalul și copia editată.',
    fallback: 'Browserul a salvat fișierul în destinația configurată pentru descărcări.',
    saved: 'Copia portabilă a fost salvată.', imported: 'Copia a fost importată ca planșă nouă.',
    error: 'Copia portabilă nu a putut fi procesată. Verifică fișierul și încearcă din nou.',
    tooLarge: 'Fișierul depășește limita de 2 MB.',
  },
});

export function WorkshopHandoff({ boardId, lang, onImported }: {
  boardId?: string | null; lang: string; onImported: (boardId: string) => void;
}) {
  const s = lang === 'ro' ? copy.ro : copy.en;
  const [exported, setExported] = useState<ExportPreview | null>(null);
  const [fileBody, setFileBody] = useState<unknown>(null);
  const [inspected, setInspected] = useState<Preview | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  useEffect(() => { setExported(null); }, [boardId]);

  const preview = async () => {
    if (!boardId || busy) return;
    setBusy(true); setError(''); setMessage(''); setExported(null);
    try {
      const response = await apiPost<ExportPreview>(`/api/workshop/boards/${encodeURIComponent(boardId)}/handoff/preview`, {}, { admin: true });
      setExported(response);
    } catch { setError(s.error); } finally { setBusy(false); }
  };

  const save = async () => {
    if (!exported || busy) return;
    setBusy(true); setError(''); setMessage('');
    try {
      const blob = await apiGetBlob(`/api/workshop/handoff/download/${encodeURIComponent(exported.snapshot_id)}`, { admin: true });
      const name = `workshop-${exported.preview.sha256.slice(0, 12)}.json`;
      const picker = (window as PickerWindow).showSaveFilePicker;
      if (picker) {
        const handle = await picker({ suggestedName: name,
          types: [{ description: 'Workshop JSON', accept: { 'application/json': ['.json'] } }] });
        const writer = await handle.createWritable();
        await writer.write(blob); await writer.close();
        setMessage(s.saved);
      } else {
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a'); link.href = url; link.download = name;
        document.body.appendChild(link); link.click(); link.remove();
        window.setTimeout(() => URL.revokeObjectURL(url), 1000);
        setMessage(s.fallback);
      }
    } catch (reason) {
      if ((reason as DOMException)?.name !== 'AbortError') setError(s.error);
    } finally { setBusy(false); }
  };

  const choose = async (file?: File) => {
    setFileBody(null); setInspected(null); setError(''); setMessage('');
    if (!file) return;
    if (file.size > 2_000_000) { setError(s.tooLarge); return; }
    try { setFileBody(JSON.parse(await file.text())); }
    catch { setError(s.error); }
  };

  const inspect = async () => {
    if (!fileBody || busy) return;
    setBusy(true); setError(''); setInspected(null);
    try {
      const response = await apiPost<{ preview: Preview }>('/api/workshop/handoff/inspect', fileBody, { admin: true });
      setInspected(response.preview);
    } catch { setError(s.error); } finally { setBusy(false); }
  };

  const importCopy = async () => {
    if (!fileBody || !inspected || busy) return;
    setBusy(true); setError(''); setMessage('');
    try {
      const response = await apiPost<{ board: { id: string } }>(
        `/api/workshop/handoff/import?expected_sha256=${inspected.sha256}`, fileBody, { admin: true });
      setMessage(s.imported); setInspected(null); setFileBody(null);
      onImported(response.board.id);
    } catch { setError(s.error); } finally { setBusy(false); }
  };

  const details = (value: Preview) => <div className="n-ws-handoff__details">
    <p><strong>{value.title}</strong> · {s.cards}: {value.card_count} · {s.versions}: {value.version_count} · {s.sources}: {value.source_manifest.length}</p>
    <p>SHA-256: <code>{value.sha256}</code> · {value.bytes.toLocaleString()} B</p>
    <ul>{value.source_labels.map((label, index) => <li key={index}>{label} · <code>{value.source_manifest[index]?.sha256}</code></li>)}</ul>
    <ul>{value.cards.map((card, index) => <li key={index}><strong>{card.title}</strong> · {card.kind} · {card.versions} {s.versions}
      <pre>{card.latest_excerpt}</pre></li>)}</ul>
  </div>;

  return <section className="n-ws-handoff" aria-label={s.title}>
    <h3>{s.title}</h3>
    <p>{s.unverified}</p><p>{s.copies}</p><p>{s.office}</p>
    {boardId ? <div>
      <button type="button" className="n-btn" disabled={busy} onClick={() => void preview()}>{s.preview}</button>
      {exported && <div>{details(exported.preview)}<button type="button" className="n-btn n-btn--primary" disabled={busy}
        onClick={() => void save()}>{s.save}</button></div>}
      <WorkshopPublicationOwner boardId={boardId} frozen={exported} lang={lang} />
    </div> : <p>{s.noBoard}</p>}
    <div className="n-ws-handoff__import">
      <label>{s.importFile}{' '}<input type="file" accept=".json,application/json" onChange={(event) => void choose(event.target.files?.[0])} /></label>
      <button type="button" className="n-btn" disabled={busy || !fileBody} onClick={() => void inspect()}>{s.inspect}</button>
      {inspected && <div>{details(inspected)}<button type="button" className="n-btn n-btn--primary" disabled={busy}
        onClick={() => void importCopy()}>{s.import}</button></div>}
    </div>
    {error && <p role="alert">{error}</p>}{message && <p role="status">{message}</p>}
  </section>;
}
