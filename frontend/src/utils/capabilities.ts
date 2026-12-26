import type { Printer } from '../api/client';

export const sameTag = (a: string, b: string) => a.toLowerCase() === b.toLowerCase();

/** Every tag used on any of the printers, once. */
export function knownCapabilities(printers: Pick<Printer, 'capabilities'>[] | undefined): string[] {
  const known: string[] = [];
  for (const tag of (printers ?? []).flatMap((printer) => printer.capabilities ?? [])) {
    if (!known.some((other) => sameTag(other, tag))) known.push(tag);
  }
  return known.sort((a, b) => a.localeCompare(b));
}
