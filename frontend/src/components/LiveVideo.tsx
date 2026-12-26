import { useEffect, useRef, type CSSProperties, type MouseEvent, type Ref } from 'react';
import { codecOf, mediaSourceClass } from '../hooks/useLiveVideo';

function joined(chunks: Uint8Array[]): Uint8Array<ArrayBuffer> {
  const all = new Uint8Array(chunks.reduce((sum, c) => sum + c.length, 0));
  let at = 0;
  for (const chunk of chunks) {
    all.set(chunk, at);
    at += chunk.length;
  }
  return all;
}

// Further behind live than this: jump. The server sends a fragment every 0.2 s.
const MAX_BEHIND_S = 1.5;
const TARGET_BEHIND_S = 0.4;
const KEEP_BEHIND_S = 10;
const MAX_HEADER_BYTES = 256 * 1024;
const FIRST_FRAME_MS = 15_000;
const RETRY_MS = 1_000;
const MAX_FAILURES = 3;

/** This camera or browser will not do H.264 however often it is asked. */
class NotPlayable extends Error {}

/** Plays one response until it ends. Rejects when it cannot be played. */
async function play(video: HTMLVideoElement, url: string, signal: AbortSignal): Promise<void> {
  const Source = mediaSourceClass();
  if (!Source) throw new NotPlayable('no MediaSource');
  const response = await fetch(url, { signal, cache: 'no-store' });
  if (response.status === 404) throw new NotPlayable('no H.264 stream');
  if (!response.ok || !response.body) throw new Error(`HTTP ${response.status}`);
  const reader = response.body.getReader();
  let objectUrl: string | null = null;
  try {
    const head: Uint8Array[] = [];
    let codec: string | null = null;
    while (!codec) {
      const { done, value } = await reader.read();
      if (done) throw new Error('ended before the first frame');
      head.push(value);
      const bytes = joined(head);
      codec = codecOf(bytes);
      if (!codec && bytes.length > MAX_HEADER_BYTES) throw new NotPlayable('not an H.264 stream');
    }
    const type = `video/mp4; codecs="${codec}"`;
    if (!Source.isTypeSupported(type)) throw new NotPlayable(`${type} is not supported`);

    const source = new Source();
    objectUrl = URL.createObjectURL(source);
    const opened = new Promise<void>((resolve) => source.addEventListener('sourceopen', () => resolve(), { once: true }));
    video.src = objectUrl;
    await opened;
    if (signal.aborted) return;
    const buffer = source.addSourceBuffer(type);
    // Each camera session has a clock of its own: play them one after another.
    buffer.mode = 'sequence';
    const settled = () =>
      new Promise<void>((resolve, reject) => {
        const finish = () => {
          buffer.removeEventListener('updateend', finish);
          buffer.removeEventListener('error', finish);
          if (video.error) reject(new Error(video.error.message));
          else resolve();
        };
        buffer.addEventListener('updateend', finish);
        buffer.addEventListener('error', finish);
      });

    let pending = joined(head);
    for (;;) {
      if (source.readyState !== 'open') throw new Error('the player closed the stream');
      const appended = settled();
      buffer.appendBuffer(pending);
      await appended;
      const ranges = buffer.buffered;
      if (ranges.length > 0) {
        const end = ranges.end(ranges.length - 1);
        if (end - video.currentTime > MAX_BEHIND_S || video.currentTime < ranges.start(0)) {
          video.currentTime = Math.max(ranges.start(ranges.length - 1), end - TARGET_BEHIND_S);
        }
        if (video.currentTime - ranges.start(0) > 2 * KEEP_BEHIND_S) {
          const removed = settled();
          buffer.remove(ranges.start(0), video.currentTime - KEEP_BEHIND_S);
          await removed;
        }
      }
      // Autoplay of a muted video; refused or interrupted, the next append asks again.
      if (video.paused) void video.play()?.catch(() => {});
      const { done, value } = await reader.read();
      if (done) return;
      pending = joined([value]);
    }
  } finally {
    void reader.cancel().catch(() => {});
    if (objectUrl) URL.revokeObjectURL(objectUrl);
  }
}

interface LiveVideoProps {
  /** The /camera/h264 URL, with its token. A new one is used at the next connect. */
  url: string;
  label: string;
  className?: string;
  style?: CSSProperties;
  videoRef?: Ref<HTMLVideoElement>;
  /** A picture shows, for the first time or again after a reconnect. */
  onFrame: () => void;
  /** This camera cannot be shown this way: use the MJPEG stream. */
  onFallback: () => void;
  onMouseDown?: (event: MouseEvent) => void;
}

/**
 * The printer camera's own H.264 (#2706): full frame rate at a fraction of the
 * MJPEG stream's data. Reconnects by itself, with the last picture kept up.
 */
export function LiveVideo({ url, label, className, style, videoRef, onFrame, onFallback, onMouseDown }: LiveVideoProps) {
  const ownRef = useRef<HTMLVideoElement | null>(null);
  const latest = useRef({ url, onFrame, onFallback });
  useEffect(() => {
    latest.current = { url, onFrame, onFallback };
  });

  useEffect(() => {
    const video = ownRef.current;
    if (!video) return;
    const abort = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    video.muted = true;
    // Required by ManagedMediaSource.
    video.disableRemotePlayback = true;

    const run = async () => {
      let failures = 0;
      while (!abort.signal.aborted) {
        const session = new AbortController();
        const end = () => session.abort();
        abort.signal.addEventListener('abort', end);
        let shown = false;
        const onData = () => {
          shown = true;
          failures = 0;
          clearTimeout(timer);
          latest.current.onFrame();
        };
        video.addEventListener('loadeddata', onData, { once: true });
        timer = setTimeout(end, FIRST_FRAME_MS);
        try {
          await play(video, latest.current.url, session.signal);
        } catch (error) {
          if (!abort.signal.aborted) console.info('[camera] H.264 view:', (error as Error).message);
          if (error instanceof NotPlayable) failures = MAX_FAILURES;
        }
        clearTimeout(timer);
        session.abort();
        video.removeEventListener('loadeddata', onData);
        abort.signal.removeEventListener('abort', end);
        if (abort.signal.aborted) return;
        if (!shown) failures += 1;
        if (failures >= MAX_FAILURES) {
          latest.current.onFallback();
          return;
        }
        await new Promise((resolve) => setTimeout(resolve, RETRY_MS));
      }
    };
    // Not in this pass: StrictMode mounts twice, and the first would open a stream.
    const start = setTimeout(() => void run(), 0);
    return () => {
      clearTimeout(start);
      clearTimeout(timer);
      abort.abort();
      video.removeAttribute('src');
      video.load?.();
    };
  }, []);

  return (
    <video
      ref={(element) => {
        ownRef.current = element;
        if (typeof videoRef === 'function') videoRef(element);
        else if (videoRef) videoRef.current = element;
      }}
      aria-label={label}
      data-testid="live-video"
      className={className}
      style={style}
      muted
      autoPlay
      playsInline
      onMouseDown={onMouseDown}
    />
  );
}
