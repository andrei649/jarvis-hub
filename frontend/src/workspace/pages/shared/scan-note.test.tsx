/* A document read by OCR, and every citation from it, says so wherever a person meets it. */
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { Citation, WorkspaceDocument } from '../../api/types';
import { makeUser, mockFetch, shellRoutes, signedIn, type RouteHandler } from '../../test/mockApi';
import { renderApp } from '../../test/render';

const NOW = Date.now() / 1000;
const NOTE = 'Read from a scan. Check figures against the page.';

function doc(over: Partial<WorkspaceDocument>): WorkspaceDocument {
  return {
    id: 5, title: 'Scanned contract', filename: 'scan.pdf', mime: 'application/pdf', size_bytes: 1000, department_id: 1,
    visibility: 'department', status: 'ready', error: null, page_count: 2, chunk_count: 2, uploader: null, created_at: NOW,
    can_delete: false, can_reindex: false, can_publish: false, ocr: true, ...over,
  };
}

const SCAN: Citation = { n: 1, document_id: 5, title: 'Scanned contract', chunk_id: 31, page: 2, excerpt: 'Late fee: 0.15% a day.', ocr: true, can_open: true };
const TYPED: Citation = { n: 2, document_id: 6, title: 'Handbook', chunk_id: 32, page: null, excerpt: 'Leave: 21 days.', ocr: false, can_open: true };
const TEXT = 'The late fee is 0.15% a day [1]. Leave is 21 days [2].';

function boot(path: string, routes: Record<string, RouteHandler>) {
  mockFetch({
    'GET /api/workspace/session': signedIn(makeUser({ role: 'member', locale: 'en' })),
    ...shellRoutes(),
    'GET /api/workspace/conversations': { conversations: [] },
    'GET /api/workspace/approvals/eligible': { count: 1, smtp_configured: true },
    ...routes,
  });
  renderApp(path);
}

/** Open the citation's drawer through its chip, then hand it over and close it. */
async function source(n: number, title: RegExp): Promise<HTMLElement> {
  fireEvent.click((await screen.findAllByRole('button', { name: title }, { timeout: 5000 }))[0]);
  return screen.findByRole('dialog', { name: `Source [${n}]` });
}

async function expectBothSources() {
  let drawer = await source(1, /^Source 1: Scanned contract/);
  expect(within(drawer).getByText(NOTE)).toBeTruthy();
  fireEvent.click(within(drawer).getAllByRole('button', { name: 'Close' })[0]);
  drawer = await source(2, /^Source 2: Handbook/);
  expect(within(drawer).queryByText(NOTE)).toBeNull();
  fireEvent.click(within(drawer).getAllByRole('button', { name: 'Close' })[0]);
  // The list of sources says it without opening anything.
  const items = within(screen.getByText('Sources').closest('.ws-sources') as HTMLElement).getAllByRole('listitem');
  expect(items.map((item) => item.textContent?.includes(NOTE))).toEqual([true, false]);
}

async function emailText(): Promise<string> {
  fireEvent.click(screen.getByRole('button', { name: 'Send by email' }));
  const dialog = await screen.findByRole('dialog', { name: 'Send by email' });
  return (within(dialog).getByLabelText(/^Message/) as HTMLTextAreaElement).value;
}

describe('Text that came from a scan', () => {
  it('is marked in the document list and in the document drawer', async () => {
    const documents = [doc({}), doc({ id: 6, title: 'Handbook', ocr: false })];
    boot('/workspace/documents', {
      'GET /api/workspace/documents': { documents },
      'GET /api/workspace/documents/5': { ...documents[0], preview: 'Late fee: 0.15% a day.' },
      'GET /api/workspace/documents/6': { ...documents[1], preview: 'Leave: 21 days.' },
    });
    const open = await screen.findByRole('button', { name: 'Scanned contract' }, { timeout: 5000 });
    expect(within(open.closest('tr') as HTMLElement).getByText(NOTE)).toBeTruthy();
    expect(within(screen.getByRole('button', { name: 'Handbook' }).closest('tr') as HTMLElement).queryByText(NOTE)).toBeNull();

    fireEvent.click(open);
    let drawer = await screen.findByRole('dialog', { name: 'Scanned contract' });
    expect(await within(drawer).findByText(NOTE)).toBeTruthy();
    fireEvent.click(within(drawer).getAllByRole('button', { name: 'Close' })[0]);
    fireEvent.click(screen.getByRole('button', { name: 'Handbook' }));
    drawer = await screen.findByRole('dialog', { name: 'Handbook' });
    expect(await within(drawer).findByText('Leave: 21 days.')).toBeTruthy();
    expect(within(drawer).queryByText(NOTE)).toBeNull();
  });

  it('is marked on every citation of an answer, in its copy and in the email made from it', async () => {
    boot('/workspace/assistant/7', {
      'GET /api/workspace/conversations/7': {
        conversation: { id: 7, title: 'Fees', department_id: 1, updated_at: NOW },
        messages: [{
          id: 12, role: 'assistant', content: TEXT, citations: [SCAN, TYPED], status: 'complete', error_code: null, model: 'qwen',
          locality: 'local', latency_ms: 900, feedback: null, created_at: NOW,
        }],
      },
    });
    await expectBothSources();
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal('navigator', Object.assign(Object.create(navigator), { clipboard: { writeText } }));
    fireEvent.click(screen.getByRole('button', { name: 'Copy the answer' }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(`${TEXT}\n\n[1] Scanned contract, page 2. ${NOTE}`));
    vi.unstubAllGlobals();
    expect(await emailText()).toBe(`${TEXT}\n\n**Sources**\n\n1. Scanned contract, page 2. ${NOTE}\n2. Handbook`);
  });

  it('is marked on every citation of a report, on its printed page and in the email made from it', async () => {
    boot('/workspace/report-runs/40', {
      'GET /api/workspace/report-runs/40': {
        id: 40, report_id: 3, status: 'succeeded', trigger: 'manual', triggered_by: 1, model: 'qwen', route: 'local', locality: 'local',
        error_code: null, error: null, shared_company: false, delivered_to: [], started_at: NOW - 60, finished_at: NOW - 5, created_at: NOW - 61,
        content_md: TEXT, citations: [SCAN, TYPED], can_share: false, can_email: true, report: { id: 3, name: 'Fees', department_id: 1 },
      },
    });
    await expectBothSources();
    const line = `[1] Scanned contract, page 2. ${NOTE}`;
    // The list of sources is not printed, so the printed page names the scanned ones itself.
    expect(screen.getByText(line).closest('.ws-print-only')).toBeTruthy();
    expect(await emailText()).toBe(`${TEXT}\n\n${line}`);
  });
});
