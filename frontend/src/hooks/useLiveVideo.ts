import { useState } from 'react';

/** Safari on iPhone only has the managed variant. */
type MediaSourceClass = typeof MediaSource;
export function mediaSourceClass(): MediaSourceClass | null {
  const w = globalThis as unknown as { ManagedMediaSource?: MediaSourceClass; MediaSource?: MediaSourceClass };
  return w.MediaSource ?? w.ManagedMediaSource ?? null;
}

// Printers whose camera could not be shown as H.264, until when: every view
// of them goes straight to the MJPEG stream meanwhile.
const FALLBACK_MS = 10 * 60_000;
const fallbackUntil = new Map<number, number>();

export function resetLiveVideoFallbacks() {
  fallbackUntil.clear();
}

/**
 * Whether to show a printer's live view with <LiveVideo> (#2706), and how to
 * give that up for the MJPEG <img>.
 */
export function useLiveVideo(printerId: number, wanted: boolean) {
  const [, rerender] = useState(0);
  const blocked = (fallbackUntil.get(printerId) ?? 0) > Date.now();
  return {
    useVideo: wanted && !blocked && mediaSourceClass() !== null && typeof ReadableStream !== 'undefined',
    fallBack: () => {
      fallbackUntil.set(printerId, Date.now() + FALLBACK_MS);
      rerender((n) => n + 1);
    },
  };
}

/** The codec string of an MP4 init segment, from its avcC box; null until it has arrived. */
export function codecOf(bytes: Uint8Array): string | null {
  for (let i = 0; i + 8 <= bytes.length; i++) {
    if (bytes[i] === 0x61 && bytes[i + 1] === 0x76 && bytes[i + 2] === 0x63 && bytes[i + 3] === 0x43) {
      const hex = [...bytes.subarray(i + 5, i + 8)].map((b) => b.toString(16).padStart(2, '0')).join('');
      return `avc1.${hex}`;
    }
  }
  return null;
}
