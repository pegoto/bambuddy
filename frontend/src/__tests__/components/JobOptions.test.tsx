/** Backup spools (#4095), skip from the start (#3670), capabilities (#1306), queue demand (#1497), H.264 view (#2706). */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import type { BackupPlan, PrinterStatus } from '../../api/client';
import { BackupSpools } from '../../components/PrintModal/BackupSpools';
import { SkipObjectsPicker } from '../../components/PrintModal/SkipObjectsPicker';
import { CapabilityPicker } from '../../components/CapabilityTags';
import { knownCapabilities } from '../../utils/capabilities';
import { QueueFilamentDemand } from '../../components/QueueFilamentDemand';
import { LiveVideo } from '../../components/LiveVideo';
import { codecOf, useLiveVideo } from '../../hooks/useLiveVideo';

const tray = (id: number, type: string, color: string) => ({ id, tray_type: type, tray_color: color, tray_info_idx: 'GFL99', remain: 50 });
const status = {
  ams: [{ id: 0, tray: [tray(0, 'PLA', 'FF0000FF'), tray(1, 'PLA', '00FF00FF'), tray(2, 'PETG', '0000FFFF'), tray(3, 'PLA', 'FFFFFFFF')] }],
  ams_filament_backup: false,
} as unknown as PrinterStatus;

describe('BackupSpools', () => {
  it('offers only spare spools of the same material and builds the plan', async () => {
    const changes: (BackupPlan | null)[] = [];
    const { rerender } = render(<BackupSpools plan={null} onChange={(p) => changes.push(p)} status={status} usedTrays={[0]} />);
    expect(screen.getByText(/backup is off/i)).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByRole('combobox'), 'slots');
    expect(changes.at(-1)).toEqual({ mode: 'slots', slots: {} });

    rerender(<BackupSpools plan={{ mode: 'slots', slots: {} }} onChange={(p) => changes.push(p)} status={status} usedTrays={[0]} />);
    const spares = screen.getAllByRole('button');
    expect(spares).toHaveLength(2); // not the PETG, not the main spool
    await userEvent.click(spares[0]);
    expect(changes.at(-1)).toEqual({ mode: 'slots', slots: { 0: [1] } });
  });

  it('does not offer picking slots without one known printer', () => {
    render(<BackupSpools plan={null} onChange={() => {}} usedTrays={[]} />);
    expect(screen.getAllByRole('option').map((o) => (o as HTMLOptionElement).value)).toEqual(['printer', 'material', 'pause']);
  });
});

describe('SkipObjectsPicker', () => {
  const objects = (n: number) =>
    server.use(
      http.get('/api/v1/library/files/7/plate-objects/1', () =>
        HttpResponse.json({ objects: Array.from({ length: n }, (_, i) => ({ id: 100 + i, name: `Part ${i}` })), has_top: false, has_pick: false }),
      ),
    );

  it('adds objects but never the last one', async () => {
    objects(2);
    const onChange = vi.fn();
    const props = { source: { kind: 'library' as const, id: 7 }, plateId: 1, onChange };
    const { rerender } = render(<SkipObjectsPicker {...props} skipped={[]} />);
    await userEvent.click(await screen.findByRole('button', { name: /skip objects/i }));
    await userEvent.click(await screen.findByRole('checkbox', { name: 'Part 1' }));
    expect(onChange).toHaveBeenLastCalledWith([101]);
    onChange.mockClear();
    rerender(<SkipObjectsPicker {...props} skipped={[101]} />);
    await userEvent.click(screen.getByRole('checkbox', { name: 'Part 0' }));
    expect(onChange).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('checkbox', { name: 'Part 1' }));
    expect(onChange).toHaveBeenLastCalledWith([]);
  });

  it('is not shown for a plate with one object', async () => {
    objects(1);
    render(<SkipObjectsPicker source={{ kind: 'library', id: 7 }} plateId={1} skipped={[]} onChange={() => {}} />);
    await waitFor(() => expect(screen.queryByText(/skip objects/i)).not.toBeInTheDocument());
  });
});

describe('capabilities', () => {
  it('lists each tag once and keeps one no printer has any more', async () => {
    const known = knownCapabilities([{ capabilities: ['Enclosure', 'Ruby'] }, { capabilities: ['enclosure'] }, { capabilities: null }]);
    expect(known).toEqual(['Enclosure', 'Ruby']);
    const onChange = vi.fn();
    render(<CapabilityPicker known={known} value={['Gone']} onChange={onChange} />);
    expect(screen.getByRole('button', { name: 'Gone' })).toHaveAttribute('aria-pressed', 'true');
    await userEvent.click(screen.getByRole('button', { name: 'Ruby' }));
    expect(onChange).toHaveBeenCalledWith(['Gone', 'Ruby']);
  });
});

describe('QueueFilamentDemand', () => {
  const line = { type: 'PLA', color: '#FF0000', name: 'Bambu PLA Basic', tray_info_idx: 'GFA00', jobs: 2, needed_grams: 1240, have_grams: 100, spools: 1, match: 'color', short_grams: 1140 };

  it('says what runs short', async () => {
    server.use(http.get('/api/v1/queue/filament-demand', () => HttpResponse.json([line])));
    render(<QueueFilamentDemand />);
    expect(await screen.findByText('1 running short')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button'));
    expect(screen.getByText('Bambu PLA Basic')).toBeInTheDocument();
    expect(screen.getByText('1.24 kg')).toBeInTheDocument();
    expect(screen.getByText('≈ 100 g')).toBeInTheDocument();
    expect(screen.getByText('1.14 kg')).toBeInTheDocument();
  });
});

describe('LiveVideo', () => {
  beforeEach(() => {
    vi.stubGlobal('MediaSource', class { static isTypeSupported = () => true; });
    vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('reads the codec from the init segment', () => {
    expect(codecOf(new Uint8Array([9, 0x61, 0x76, 0x63, 0x43, 1, 0x64, 0, 0x29]))).toBe('avc1.640029');
    expect(codecOf(new Uint8Array([0x61, 0x76, 0x63, 0x43, 1, 0x64]))).toBeNull();
  });

  it('gives a camera without H.264 up at once, for every view of it', async () => {
    let asked = 0;
    server.use(http.get('/api/v1/printers/5/camera/h264', () => { asked += 1; return new HttpResponse(null, { status: 404 }); }));
    const View = () => {
      const { useVideo, fallBack } = useLiveVideo(5, true);
      return useVideo ? <LiveVideo url="/api/v1/printers/5/camera/h264" label="cam" onFrame={() => {}} onFallback={fallBack} /> : <p>mjpeg</p>;
    };
    const first = render(<View />);
    expect(await screen.findByText('mjpeg')).toBeInTheDocument();
    expect(asked).toBe(1);
    first.unmount();
    render(<View />);
    expect(screen.getByText('mjpeg')).toBeInTheDocument();
  });
});
