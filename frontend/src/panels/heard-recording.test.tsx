import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const apiPostChatFile = vi.fn();
vi.mock('../api/client', async (original) => ({
  ...(await original<typeof import('../api/client')>()), apiPostChatFile: (...args: any[]) => apiPostChatFile(...args),
}));

import { HeardRecordingCard, at } from './heard-recording';

const answers = (body: unknown, status = 200) =>
  apiPostChatFile.mockResolvedValueOnce(new Response(JSON.stringify(body), { status }));
const choose = () => {
  const file = new File(['sound'], 'meeting.ogg', { type: 'audio/ogg' });
  fireEvent.change(screen.getByLabelText('Audio file'), { target: { files: [file] } });
  return file;
};
const base = { lang: 'en', duration: 8, problems: [] };

describe('the words of a recording', () => {
  beforeEach(() => apiPostChatFile.mockReset());

  it('shows who says what and when', async () => {
    answers({ ...base, text: 'Is it fixed? Yes.', engine: 'your STT command', speakers: 2,
      words: [{ start: 0.4, end: 0.6, text: 'Is' }, { start: null, end: null, text: '9' }],
      segments: [{ start: 0.4, end: 2.1, text: 'Is it fixed?', speaker: 1 }, { start: 62.5, end: 64.3, text: 'Yes.', speaker: 2 }] });
    render(<HeardRecordingCard />);
    const file = choose();
    const lines = within(await screen.findByRole('list', { name: 'What is said' })).getAllByRole('listitem');
    expect(lines.map((line) => line.textContent)).toEqual(['0:00.4–0:02.1 Speaker 1: Is it fixed?', '1:02.5–1:04.3 Speaker 2: Yes.']);
    expect(apiPostChatFile.mock.calls[0].slice(0, 2)).toEqual(['/api/voice/stt?detail=1', file]);
    screen.getByText('Is (0:00.4)');
    expect(screen.queryByText(/does not tell who speaks|no times/)).toBeNull();
  });

  it('names what the engine does not give instead of showing one speaker', async () => {
    answers({ ...base, text: 'Hello.', engine: 'faster-whisper', speakers: null, words: null, segments: null });
    render(<HeardRecordingCard />);
    choose();
    await screen.findByText('Hello.');
    screen.getByText('Heard by faster-whisper. This speech engine gives no times. This speech engine does not tell who speaks.');
    expect(screen.queryByText(/Speaker 1/)).toBeNull();
  });

  it('says that times were refused', async () => {
    answers({ ...base, text: 'Hello.', engine: 'speech server', speakers: null, words: null, segments: null, problems: ['word_times_unusable'] });
    render(<HeardRecordingCard />);
    choose();
    await screen.findByText(/The times it gave cannot be right and are not shown/);
  });

  it.each([
    [{ error: 'Not transcribed: the transcription server did not answer.' }, 502, 'alert', 'Not transcribed: the transcription server did not answer.'],
    [{ ...base, text: '[STT error: command timed out]' }, 200, 'alert', 'Not transcribed: STT error: command timed out'],
    [{ ...base, text: '[silence]' }, 200, 'status', 'Nothing is said in it.'],
  ])('says why there are no words', async (body, status, role, text) => {
    answers(body, status);
    render(<HeardRecordingCard />);
    choose();
    await waitFor(() => expect(screen.getByRole(role).textContent).toBe(text));
  });

  it('writes a time over an hour', () => {
    expect([at(0), at(59.96), at(3900)]).toEqual(['0:00.0', '1:00.0', '1:05:00.0']);
  });
});
