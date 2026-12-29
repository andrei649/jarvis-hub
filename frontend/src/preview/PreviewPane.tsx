/* The preview beside the conversation: a button in the page's head, and the pane it opens. It shows the page the hub's
   browser has open, or a file that Settings → Files sent here. At narrow widths the pane lies over the page. What it shows is remembered for the tab (preview/remembered.ts). */
import React, { useEffect, useRef, useState } from 'react';
import { usePolled } from '../signals/poll';
import { FilePreview } from './FilePreview';
import { PagePreview } from './PagePreview';
import { parsePreview, PREVIEW_PATH, type PreviewAnswer } from './pages';
import { remember, remembered } from './remembered';
import './preview.css';

export const OPEN_MS = 3_000;
/** While the pane is closed the button only has to say that a page is open. */
export const CLOSED_MS = 15_000;

export function usePreviewPane(demo: boolean) {
  const [open, setOpen] = useState(() => remembered().open);
  // A hub without a browser, or a visitor who is not the owner, is asked once and then left alone.
  const [quiet, setQuiet] = useState(false);
  const reading = usePolled<PreviewAnswer>(PREVIEW_PATH, {
    admin: true, demo, enabled: open || !quiet, intervalMs: open ? OPEN_MS : CLOSED_MS, parse: parsePreview });
  const idle = reading.state === 'refused' || (reading.state === 'live' && !reading.value?.available && !reading.value?.pages.length);
  useEffect(() => { if (idle) setQuiet(true); }, [idle]);
  const turn = (next: boolean) => { setOpen(next); remember({ open: next }); };
  const live = reading.value?.pages.some((page) => page.open) === true;
  return { open, turn, reading, live, demo };
}
export type PreviewState = ReturnType<typeof usePreviewPane>;

export function PreviewButton({ preview, buttonRef }: { preview: PreviewState; buttonRef: React.Ref<HTMLButtonElement> }) {
  return (
    <button ref={buttonRef} type="button" className="n-btn n-btn--sm" aria-expanded={preview.open} aria-controls="n-preview"
      data-anchor={preview.open ? undefined : 'preview'} onClick={() => preview.turn(!preview.open)}>
      {preview.live && !preview.open ? 'Preview · a page is open' : 'Preview'}
    </button>
  );
}

export function PreviewPane({ preview, lang, onClose }: { preview: PreviewState; lang: string; onClose: () => void }) {
  const title = useRef<HTMLHeadingElement>(null);
  const [file, setFile] = useState(() => (preview.demo ? null : remembered().file));
  const putAway = () => { setFile(null); remember({ file: null }); title.current?.focus({ preventScroll: true }); };
  useEffect(() => { title.current?.focus({ preventScroll: true }); }, []);
  return (
    <aside id="n-preview" className="n-preview" aria-labelledby="n-preview-title" data-anchor="preview"
      onKeyDown={(event) => { if (event.key === 'Escape' && !event.defaultPrevented) { event.preventDefault(); onClose(); } }}>
      <div className="n-preview__bar">
        <h2 id="n-preview-title" ref={title} tabIndex={-1}>Preview</h2>
        <button type="button" className="n-btn n-btn--sm n-btn--quiet" onClick={onClose}>Hide the preview</button>
      </div>
      {preview.demo ? <p className="n-preview__note">The demo has no browser to look at.</p>
        : file ? (
          <div className="n-preview__page">
            <div className="n-preview__row">
              <span>A file from {file.label || 'an approved folder'}</span>
              <button type="button" className="n-btn n-btn--sm" onClick={putAway}>{preview.live ? 'Show the open page instead' : 'Put the file away'}</button>
            </div>
            <FilePreview target={file} />
          </div>
        ) : <PagePreview reading={preview.reading} lang={lang} />}
    </aside>
  );
}
