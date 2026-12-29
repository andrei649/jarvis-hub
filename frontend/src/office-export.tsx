import React, { useRef, useState } from 'react';
import { apiExportOffice } from './api/client';
import { isSafeFormula } from './workshop-studio/formula';

type OfficeExport = { format: 'docx'; text: string } | { format: 'xlsx'; rows: string[][]; formulas?: boolean } | { format: 'pptx'; text: string };

/** A download button. A table with calculable formulas gets a second one that keeps them; the first writes plain text. */
export function OfficeExportButton({ data, lang }: { data: OfficeExport; lang?: string }) {
  if (data.format !== 'xlsx') return <DownloadButton data={data} lang={lang} />;
  const written = data.rows.flat().filter(cell => cell.startsWith('='));
  const kept = written.filter(cell => !isSafeFormula(cell, true)).length;
  const ro = lang === 'ro';
  return <>
    <DownloadButton data={data} lang={lang} />
    {written.length > kept && <>{' '}<DownloadButton data={{ ...data, formulas: true }} lang={lang} />
      {kept > 0 && <small>{ro ? `Rămân text în ambele fișiere: ${kept} celule cu formule neacceptate.`
        : `Stay text in both files: ${kept} ${kept === 1 ? 'cell with an unsupported formula' : 'cells with unsupported formulas'}.`}</small>}</>}
  </>;
}

function DownloadButton({ data, lang }: { data: OfficeExport; lang?: string }) {
  const [failure, setFailure] = useState<'retry' | 'content' | null>(null);
  const [busy, setBusy] = useState(false);
  const pending = useRef(false);
  const ro = lang === 'ro';
  const label = data.format === 'docx'
    ? (ro ? 'Descarcă Word' : 'Download Word')
    : data.format === 'pptx'
      ? (ro ? 'Descarcă PowerPoint' : 'Download PowerPoint')
      : data.formulas ? (ro ? 'Descarcă Excel cu formule' : 'Download Excel with formulas')
        : (ro ? 'Descarcă Excel' : 'Download Excel');
  const download = async () => {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    setFailure(null);
    try {
      const blob = await apiExportOffice(data);
      const url = URL.createObjectURL(blob);
      try {
        const link = document.createElement('a');
        link.href = url;
        link.download = data.format === 'docx' ? 'Nerva reply.docx' : data.format === 'pptx' ? 'Nerva slides.pptx' : 'Nerva table.xlsx';
        document.body.appendChild(link);
        link.click();
        link.remove();
      } finally {
        // A browser may cancel the download if its URL is revoked in the click task.
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      }
    } catch (error) {
      setFailure([413, 422].includes((error as { status?: number })?.status || 0) ? 'content' : 'retry');
    } finally {
      pending.current = false;
      setBusy(false);
    }
  };
  const errorLabel = failure === 'content' ? (ro ? 'Conținut prea mare sau neacceptat' : 'Content too large or unsupported')
    : failure === 'retry' ? `${label} — ${ro ? 'eșuat, reîncearcă' : 'failed, retry'}` : label;
  return <button type="button" className="tool-btn" disabled={busy || failure === 'content'} onClick={download}
    aria-label={errorLabel}>
    {busy ? (ro ? 'Se pregătește…' : 'Preparing…') : errorLabel}
  </button>;
}
