/* H535 — the owner adds a screen, reads its code once, sees what the page says of itself, and unpairs it. */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const apiGet = vi.fn();
const apiPost = vi.fn();
const apiDelete = vi.fn();
vi.mock('../api/client', async (original) => ({
  ...(await original<typeof import('../api/client')>()),
  apiGet: (...a: any[]) => apiGet(...a), apiPost: (...a: any[]) => apiPost(...a), apiDelete: (...a: any[]) => apiDelete(...a),
}));

import { MediaScreens } from './media-screens';

const tablet = { id: 'kitchen', name: 'Kitchen tablet', room: 'kitchen', paired: false, connected: false, state: 'unreachable' };
const list = (...screens: object[]) => ({ enabled: true, screens });

describe('the screens card', () => {
  beforeEach(() => { apiGet.mockReset(); apiPost.mockReset(); apiDelete.mockReset(); });

  it('gives the address and a code, and puts the code away once the screen is there', async () => {
    apiGet.mockResolvedValue(list());
    apiPost.mockResolvedValue({ id: 'kitchen', name: 'Kitchen tablet', code: 'ABCD-2345', seconds: 600 });
    render(<MediaScreens />);
    await screen.findByText(`${window.location.origin}/screen`);
    fireEvent.change(screen.getByLabelText('screen name'), { target: { value: ' Kitchen tablet ' } });
    fireEvent.change(screen.getByLabelText('screen room'), { target: { value: 'kitchen' } });
    apiGet.mockResolvedValue(list(tablet));
    fireEvent.click(screen.getByRole('button', { name: 'add a screen' }));
    await screen.findByText('ABCD-2345');
    expect(apiPost).toHaveBeenCalledWith('/api/media/screens', { name: 'Kitchen tablet', room: 'kitchen' }, { admin: true });
    expect(screen.getByText('It works once, for 10 minutes.')).toBeTruthy();
    await screen.findByText('not paired');
    apiGet.mockResolvedValue(list({ ...tablet, paired: true, connected: true, state: 'idle' }));
    fireEvent.click(screen.getByRole('button', { name: 'Reload' }));
    await screen.findByText('nothing playing');
    expect(screen.queryByText('ABCD-2345')).toBeNull();
  });

  it('never calls a screen connected that is not, and unpairs', async () => {
    apiGet.mockResolvedValue(list({ ...tablet, paired: true }, { ...tablet, id: 'tv', name: 'TV', paired: true, connected: true, state: 'unreachable' }));
    apiDelete.mockRejectedValue({ body: { error: 'this screen is not paired' } });
    render(<MediaScreens />);
    await screen.findByText('page not open');
    expect(screen.getByText('does not answer')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'unpair TV' }));
    await waitFor(() => expect(apiDelete).toHaveBeenCalledWith('/api/media/screens/tv', { admin: true }));
    expect(within(await screen.findByRole('alert')).getByText('this screen is not paired')).toBeTruthy();
  });

  it('says what to set while the driver is off, and offers nothing', async () => {
    apiGet.mockResolvedValue({ enabled: false, hint: 'Screens are off in this Nerva.' });
    render(<MediaScreens />);
    await screen.findByText('Screens are off in this Nerva.');
    expect(screen.queryByRole('button', { name: 'add a screen' })).toBeNull();
  });
});
