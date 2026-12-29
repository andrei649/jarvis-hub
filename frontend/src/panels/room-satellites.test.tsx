/* H534 — the owner switches room satellites on, pairs one, sees its key once, and is told what the hub's port does. */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const api = { get: vi.fn(), post: vi.fn(), put: vi.fn(), del: vi.fn() };
vi.mock('../api/client', async (original) => ({
  ...(await original<typeof import('../api/client')>()),
  apiGet: (...a: any[]) => api.get(...a), apiPost: (...a: any[]) => api.post(...a),
  apiPut: (...a: any[]) => api.put(...a), apiDelete: (...a: any[]) => api.del(...a),
}));

import { RoomSatellites } from './room-satellites';

const off = { enabled: false, listening: false, reachable: false, state: 'off', note: 'Room satellites are off.', port: 10700 };
const kitchen = { id: 'kitchen', room: 'Kitchen', address: '192.168.1.41', speaks: true, expired: false, last: null };
let status: any, rooms: any;

describe('the room satellites card', () => {
  beforeEach(() => {
    Object.values(api).forEach((one) => one.mockReset());
    [status, rooms] = [off, { state: 'off', says: 'Room satellites are off.', satellites: [] }];
    api.get.mockImplementation((path: string) => (path === '/api/voice/wyoming' ? Promise.resolve(status)
      : rooms instanceof Error ? Promise.reject(rooms) : Promise.resolve(rooms)));
  });
  afterEach(() => { vi.useRealTimers(); });

  it('switches it on by the setting, and says what the hub then says of its port', async () => {
    api.put.mockResolvedValue({ ok: true });
    render(<RoomSatellites />);
    await screen.findByText('Room satellites are off.');
    status = { ...off, enabled: true, listening: true, state: 'port_in_use' };
    rooms = { state: 'port_in_use', says: 'Another program already listens on this address and port.', satellites: [] };
    fireEvent.click(screen.getByRole('button', { name: 'switch on' }));
    expect(api.put).toHaveBeenCalledWith('/api/admin/settings/voice', { values: { wyoming_enabled: true } }, { admin: true });
    await screen.findByText('Another program already listens on this address and port.', {}, { timeout: 4000 });
    expect(screen.getByRole('button', { name: 'switch off' })).toBeTruthy();
    expect(screen.getByText('Another program listens on this port of the hub’s computer.')).toBeTruthy();
  });

  it('pairs a satellite, shows its key until the owner has it, and unpairs it', async () => {
    api.post.mockResolvedValue({ id: 'kitchen', key: 'k'.repeat(43) });
    api.del.mockResolvedValue({ ok: true });
    render(<RoomSatellites />);
    fireEvent.change(await screen.findByLabelText('satellite name'), { target: { value: 'Kitchen ' } });
    fireEvent.change(screen.getByLabelText('satellite room'), { target: { value: 'Kitchen' } });
    fireEvent.change(screen.getByLabelText('satellite address'), { target: { value: '192.168.1.41' } });
    rooms = { ...rooms, satellites: [{ ...kitchen, last: { at: 1_800_000_000, said: 'text_only_room' } }] };
    fireEvent.click(screen.getByRole('button', { name: 'pair a satellite' }));
    const key = within(await screen.findByRole('group', { name: 'key of the satellite' }));
    expect(api.post).toHaveBeenCalledWith('/api/voice/rooms', { id: 'kitchen', room: 'Kitchen', address: '192.168.1.41', speaks: true }, { admin: true });
    expect(key.getByText('k'.repeat(43))).toBeTruthy();
    expect(key.getByText(/room_satellite\.py --hub .* --name kitchen/)).toBeTruthy();
    fireEvent.click(key.getByRole('button', { name: 'I have it' }));
    expect(screen.queryByText('k'.repeat(43))).toBeNull();
    await screen.findByText(/^answered in writing · /);
    fireEvent.click(screen.getByRole('button', { name: 'unpair kitchen' }));
    await waitFor(() => expect(api.del).toHaveBeenCalledWith('/api/voice/rooms/kitchen', { admin: true }));
  });

  it('shows a guest neither the satellites nor a form', async () => {
    rooms = new Error('GET /api/voice/rooms -> 401');
    render(<RoomSatellites />);
    await screen.findByText(/The satellites are shown to the owner/);
    expect(screen.queryByRole('button', { name: 'pair a satellite' })).toBeNull();
  });

  it('passes on why the hub refused', async () => {
    api.post.mockRejectedValue({ body: { error: 'Name the room, in 64 letters at most.' } });
    render(<RoomSatellites />);
    for (const label of ['satellite name', 'satellite room', 'satellite address']) {
      fireEvent.change(await screen.findByLabelText(label), { target: { value: 'x' } });
    }
    fireEvent.click(screen.getByRole('button', { name: 'pair a satellite' }));
    expect((await screen.findByRole('alert')).textContent).toBe('Name the room, in 64 letters at most.');
  });
});
