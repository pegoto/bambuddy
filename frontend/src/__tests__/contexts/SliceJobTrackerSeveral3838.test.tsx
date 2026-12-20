/**
 * Slice for several printers (#3838): the tracker groups the sliced files as
 * versions once every job of the run is done, and offers the group to queue.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import { type ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ToastProvider } from '../../contexts/ToastContext';
import { SliceJobTrackerProvider, useSliceJobTracker } from '../../contexts/SliceJobTrackerContext';
import { api } from '../../api/client';

vi.mock('../../api/client', () => ({
  api: {
    getSliceJob: vi.fn(),
    createVariantGroup: vi.fn(),
  },
}));

const mockApi = api as unknown as {
  getSliceJob: ReturnType<typeof vi.fn>;
  createVariantGroup: ReturnType<typeof vi.fn>;
};

vi.mock('../../contexts/AuthContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../contexts/AuthContext')>();
  return { ...actual, useAuth: () => ({ hasPermission: () => true }) };
});

vi.mock('../../components/PrintModal', () => ({
  PrintModal: (props: { libraryFileId?: number; archiveName: string; variantFiles?: { id: number }[] }) => (
    <div data-testid="print-modal">
      file={props.libraryFileId}|variants={(props.variantFiles ?? []).map((v) => v.id).join(',')}|{props.archiveName}
    </div>
  ),
}));

function Wrapper({ children }: { children: ReactNode }) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return (
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <SliceJobTrackerProvider>{children}</SliceJobTrackerProvider>
      </ToastProvider>
    </QueryClientProvider>
  );
}

function Run({ ids }: { ids: number[] }) {
  const { trackJob, groupWhenDone } = useSliceJobTracker();
  return (
    <button
      onClick={() => {
        groupWhenDone(ids, 'Part.3mf');
        for (const id of ids) trackJob(id, 'libraryFile', `Part.3mf #${id}`);
      }}
    >
      run
    </button>
  );
}

const job = (id: number, status: string, result?: Record<string, unknown>, error_detail?: string) => ({
  job_id: id,
  status,
  kind: 'library_file',
  source_id: 1,
  source_name: 'Part.3mf',
  created_at: '',
  started_at: '',
  completed_at: '',
  progress: null,
  result,
  error_detail,
});

const done = (id: number, fileId: number) =>
  job(id, 'completed', {
    library_file_id: fileId,
    name: `Part ${id}.gcode.3mf`,
    print_time_seconds: 60,
    filament_used_g: 1,
    filament_used_mm: 1,
    used_embedded_settings: false,
  });

async function flush() {
  for (let i = 0; i < 4; i++) {
    await act(async () => {
      vi.advanceTimersByTime(1500);
    });
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
  }
}

describe('SliceJobTrackerProvider — slice for several printers (#3838)', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.clearAllMocks();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it('groups the files once every job is done, in run order, and queues the group', async () => {
    // Job 2 finishes first: the group still lists job 1's file first.
    let polls = 0;
    mockApi.getSliceJob.mockImplementation(async (id: number) => {
      polls += 1;
      if (id === 2) return done(2, 22);
      return polls > 3 ? done(1, 11) : job(1, 'running');
    });
    mockApi.createVariantGroup.mockResolvedValue({
      id: 5,
      name: 'Part (H3C).gcode.3mf',
      members: [
        { library_file_id: 11, filename: 'Part (H3C).gcode.3mf', target_model: 'H3C', position: 0, clears_plate: false },
        { library_file_id: 22, filename: 'Part (H2D).gcode.3mf', target_model: 'H2D', position: 1, clears_plate: false },
      ],
    });

    render(<Wrapper><Run ids={[1, 2]} /></Wrapper>);
    act(() => screen.getByText('run').click());
    await flush();

    expect(mockApi.createVariantGroup).toHaveBeenCalledTimes(1);
    expect(mockApi.createVariantGroup).toHaveBeenCalledWith([{ library_file_id: 11 }, { library_file_id: 22 }]);
    expect(screen.getByText(/grouped as versions/)).toBeDefined();
    expect(screen.getByText(/H3C \+ H2D/)).toBeDefined();

    // Only the group's toast offers "Add to queue", not each member's.
    const buttons = screen.getAllByRole('button', { name: 'Add to queue' });
    expect(buttons).toHaveLength(1);
    act(() => buttons[0].click());
    expect(screen.getByTestId('print-modal').textContent).toBe('file=11|variants=11,22|Part (H3C).gcode.3mf +1 more');
  });

  it('does not group when only one slice succeeded', async () => {
    mockApi.getSliceJob.mockImplementation(async (id: number) =>
      id === 1 ? done(1, 11) : job(2, 'failed', undefined, 'objects over the bed boundary'),
    );
    render(<Wrapper><Run ids={[1, 2]} /></Wrapper>);
    act(() => screen.getByText('run').click());
    await flush();

    expect(mockApi.createVariantGroup).not.toHaveBeenCalled();
    expect(screen.getByText(/Only one printer sliced/)).toBeDefined();
  });

  it('says so when grouping is refused', async () => {
    mockApi.getSliceJob.mockImplementation(async (id: number) => done(id, id * 11));
    mockApi.createVariantGroup.mockRejectedValue(new Error('both are sliced for H2D'));
    render(<Wrapper><Run ids={[1, 2]} /></Wrapper>);
    act(() => screen.getByText('run').click());
    await flush();

    expect(screen.getByText(/grouping as versions failed: both are sliced for H2D/)).toBeDefined();
  });

  it('leaves a lone slice alone', async () => {
    mockApi.getSliceJob.mockImplementation(async (id: number) => done(id, 11));
    render(<Wrapper><Run ids={[1]} /></Wrapper>);
    act(() => screen.getByText('run').click());
    await flush();

    expect(mockApi.createVariantGroup).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Add to queue' })).toBeDefined();
  });
});
