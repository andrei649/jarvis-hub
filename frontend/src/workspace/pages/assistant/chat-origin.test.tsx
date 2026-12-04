import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderApp } from '../../test/render';
import { apiError, makeUser, mockFetch, shellRoutes, signedIn, type RouteHandler } from '../../test/mockApi';
import { sseChannel } from '../../test/streams';
import { navigate } from '../../router';

const conversation = { id: 7, title: 'Private chat', department_id: 1, updated_at: 1 };
const run = { id: 40, report_id: 3, status: 'succeeded', content_md: 'Report text', origin_conversation_id: 7, report: { id: 3, name: 'Weekly report', department_id: 1 } };

function boot(path: string, routes: Record<string, RouteHandler> = {}) {
  const mock = mockFetch({
    'GET /api/workspace/session': signedIn(makeUser({ role: 'member' })),
    ...shellRoutes(),
    'GET /api/workspace/conversations': { conversations: [{ ...conversation, message_count: 0 }] },
    'GET /api/workspace/conversations/7': { conversation, messages: [] },
    'GET /api/workspace/report-runs/40': run,
    'GET /api/workspace/approvals/eligible': { count: 1, smtp_configured: true },
    ...routes,
  });
  renderApp(path);
  return mock;
}

describe('chat-origin reports', () => {
  it('creates a weekly report in this department without copying conversation content', async () => {
    const mock = boot('/workspace/assistant/7', {
      'GET /api/workspace/documents': { documents: [] },
      'POST /api/workspace/reports': { id: 3, name: 'Weekly report' },
    });
    fireEvent.click(await screen.findByRole('button', { name: 'Programează un raport din conversație' }));
    const drawer = await screen.findByRole('dialog', { name: 'Raport nou' });
    expect(drawer.textContent).toContain('Istoricul conversației nu este copiat');
    expect(drawer.querySelector('select[name="department"]')).toBeNull();
    expect((screen.getByRole('radio', { name: /Săptămânal/ }) as HTMLInputElement).checked).toBe(true);
    fireEvent.change(screen.getByLabelText('Nume'), { target: { value: 'Weekly report' } });
    fireEvent.change(screen.getByLabelText('Ce trebuie să conțină raportul'), { target: { value: 'Summarize selected documents.' } });
    fireEvent.click(screen.getByRole('button', { name: 'Creează raportul' }));
    await waitFor(() => expect(mock.find('POST', '/api/workspace/reports')).toHaveLength(1));
    const body = mock.find('POST', '/api/workspace/reports')[0].body as Record<string, unknown>;
    expect(body).toMatchObject({ department_id: 1, origin_conversation_id: 7, instructions: 'Summarize selected documents.', schedule: { kind: 'weekly' } });
  });

  it('validates the selected run and sends its id only while selected', async () => {
    const first = sseChannel();
    const second = sseChannel();
    const channels = [first, second];
    const mock = boot('/workspace/assistant/7?reportRun=40', {
      'POST /api/workspace/conversations/7/messages': () => channels.shift()!.response(),
    });
    expect(await screen.findByRole('link', { name: 'Weekly report · #40' })).toBeTruthy();
    const box = screen.getByLabelText('Întrebarea ta');
    fireEvent.change(box, { target: { value: 'Question' } });
    fireEvent.keyDown(box, { key: 'Enter' });
    await waitFor(() => expect(mock.find('POST', '/api/workspace/conversations/7/messages')).toHaveLength(1));
    expect(mock.find('POST', '/api/workspace/conversations/7/messages')[0].body).toEqual({ content: 'Question', report_run_id: 40 });
    act(() => {
      first.send('start', { user_message: { id: 11, role: 'user', content: 'Question', citations: [], status: 'complete' }, assistant_message_id: 12 });
      first.send('done', { assistant_message: { id: 12, role: 'assistant', content: 'Answer', citations: [], status: 'complete' } });
      first.close();
    });
    await screen.findByText('Answer');
    fireEvent.click(screen.getByRole('button', { name: 'Revino la întrebări obișnuite' }));
    await waitFor(() => expect(window.location.search).toBe(''));
    fireEvent.change(box, { target: { value: 'Ordinary' } });
    fireEvent.keyDown(box, { key: 'Enter' });
    await waitFor(() => expect(mock.find('POST', '/api/workspace/conversations/7/messages')).toHaveLength(2));
    expect(mock.find('POST', '/api/workspace/conversations/7/messages')[1].body).toEqual({ content: 'Ordinary' });
    act(() => second.close());
  });

  it.each([{ origin_conversation_id: null }, { id: 41 }, { content_md: '  ' }])('blocks an invalid or unavailable selection %o without sending an ordinary question', async (override) => {
    const mock = boot('/workspace/assistant/7?reportRun=40', {
      'GET /api/workspace/report-runs/40': { ...run, ...override },
      'POST /api/workspace/conversations/7/messages': apiError(500, 'unexpected'),
    });
    expect(await screen.findByText(/Rezultatul ales nu este disponibil/)).toBeTruthy();
    expect((screen.getByLabelText('Întrebarea ta') as HTMLTextAreaElement).disabled).toBe(true);
    expect(mock.find('POST', '/api/workspace/conversations/7/messages')).toHaveLength(0);
    act(() => navigate('/assistant/7?reportRun=bogus'));
    expect(await screen.findByText(/Rezultatul ales nu este disponibil/)).toBeTruthy();
    expect(mock.find('POST', '/api/workspace/conversations/7/messages')).toHaveLength(0);
  });
});
