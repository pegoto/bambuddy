/**
 * The nozzle hover cards show the whole filament name and serial, with the
 * filament's color as a bar on top. Both were cut off: the card had a fixed
 * width while its text grows with the printer card size.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import { screen, waitFor, fireEvent, within } from '@testing-library/react';
import { render } from '../utils';
import { PrintersPage } from '../../pages/PrintersPage';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';

const SERIAL = 'B64A01A612345678';
const NAME = 'Bambu PLA Basic';

const nozzle = (id: number, color: string, filamentId: string) => ({
  id, nozzle_type: 'HS01', nozzle_diameter: '0.4', wear: 0, stat: 0, max_temp: 350,
  serial_number: SERIAL, filament_color: color, filament_id: filamentId, filament_type: 'PLA',
});

const mount = (model: string, extra: object) => {
  server.use(
    http.get('/api/v1/printers/', () => HttpResponse.json([{
      id: 2, name: 'Workshop', ip_address: '192.168.1.13', serial_number: '32X00000000001', access_code: '12345678',
      model, enabled: true, nozzle_diameter: 0.4, nozzle_type: 'hardened_steel', location: null, auto_archive: true,
      created_at: '2024-01-01T00:00:00Z', updated_at: '2024-01-01T00:00:00Z',
    }])),
    http.get('/api/v1/queue/', () => HttpResponse.json([])),
    http.post('/api/v1/cloud/filament-info', () => HttpResponse.json({ GFA00: { name: `${NAME} @BBL X1C`, k: null } })),
    http.get('/api/v1/printers/:id/status', () => HttpResponse.json({
      connected: true, state: 'IDLE', progress: 0, layer_num: 0, total_layers: 0, remaining_time: 0, filename: null,
      wifi_signal: -50, speed_level: 2, vt_tray: [], ams: [], ...extra,
    })),
  );
  render(<PrintersPage />);
};

describe('PrintersPage - nozzle hover cards', () => {
  beforeEach(() => localStorage.clear());

  it('shows the filament name and serial uncut, under a bar in its color', async () => {
    mount('H3C', {
      temperatures: { nozzle: 25, bed: 25, chamber: 25 },
      nozzle_rack: [nozzle(16, '0A2989FF', 'GFA00'), nozzle(17, '', '')],
    });
    const chip = await waitFor(() => {
      const el = document.querySelectorAll('[data-rack-diameter]')[0];
      expect(el).toBeTruthy();
      return el;
    });
    fireEvent.mouseEnter(chip.closest('.relative')!);

    const bar = await screen.findByTestId('nozzle-filament-color');
    expect(bar).toHaveStyle({ backgroundColor: 'rgba(10, 41, 137, 1)' });
    expect(bar.textContent).not.toBe('');
    for (const text of [await screen.findByText(NAME), screen.getByText(SERIAL)]) {
      expect(text.className).not.toMatch(/truncate|max-w-/);
    }
  });

  it('draws no bar for a nozzle without a filament color', async () => {
    mount('H3C', {
      temperatures: { nozzle: 25, bed: 25, chamber: 25 },
      nozzle_rack: [nozzle(16, '00000000', '')],
    });
    const chip = await waitFor(() => {
      const el = document.querySelectorAll('[data-rack-diameter]')[0];
      expect(el).toBeTruthy();
      return el;
    });
    fireEvent.mouseEnter(chip.closest('.relative')!);
    expect(await screen.findByText(SERIAL)).toBeInTheDocument();
    expect(within(document.body).queryByTestId('nozzle-filament-color')).toBeNull();
  });
});
