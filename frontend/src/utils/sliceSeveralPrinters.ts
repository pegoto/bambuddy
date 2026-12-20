// Slice for several printers at once (#3838).
//
// The Slice dialog picks one printer, one process and one filament per slot.
// To slice the same file for another printer model, each of those picks is
// carried over to that model's own variant: "0.20mm Standard @BBL H3C" becomes
// "0.20mm Standard @BBL H2D", "Bambu PETG HF @BBL H3C" becomes
// "Bambu PETG HF @BBL H2D 0.4 nozzle". The variant is found by the preset's
// name before its "@" tag plus the dialog's own compatibility check, so a
// preset of the user's own that carries a compatible_printers list is matched
// the same way as Bambu's. When no variant exists, the dialog's normal
// auto-pick for that printer is used and the row says so.

import type { PresetRef, UnifiedPreset, UnifiedPresetsResponse } from '../api/client';
import { findPreset, pickFilamentForSlot, pickProcessDefault, SLICE_MODAL_TIER_ORDER } from './slicePresetPicker';
import { presetCompatibility, type PrinterCompatibilityIndex } from './slicerPrinterMatch';
import { profileNozzleDiameter } from './sliceNozzleFlow';
import { sameModel } from './sliceLoadedSpools';

/** A preset's name without its printer tag: "0.20mm Standard @BBL H3C" -> "0.20mm Standard". */
export function presetBaseName(name: string): string {
  const at = name.indexOf('@');
  return (at >= 0 ? name.slice(0, at) : name).trim();
}

export interface ExtraTarget {
  /** Short model name, as the printers report it ("H2D", "A1 Mini"). */
  model: string;
  printer: PresetRef | null;
  printerName: string | null;
  process: PresetRef | null;
  processName: string | null;
  /** True when the process is not the same preset as the main one, for this printer. */
  processFallback: boolean;
  filaments: (PresetRef | null)[];
  filamentNames: (string | null)[];
  /** Slot indexes whose filament is not the same preset as the main one. */
  filamentFallbacks: number[];
}

/** The printer models to offer next to the main one: each model the user has a printer of, once. */
export function extraModelChoices(
  printerModelsOwned: (string | null | undefined)[],
  mainModel: string | null,
): string[] {
  const out: string[] = [];
  for (const m of printerModelsOwned) {
    if (!m) continue;
    if (mainModel && sameModel(m, mainModel)) continue;
    if (out.some((o) => sameModel(o, m))) continue;
    out.push(m);
  }
  return out;
}

function firstByTier(
  by: UnifiedPresetsResponse,
  slot: 'printer' | 'process' | 'filament',
  test: (p: UnifiedPreset) => boolean,
): UnifiedPreset | null {
  for (const tier of SLICE_MODAL_TIER_ORDER) {
    const hit = by[tier][slot].find(test);
    if (hit) return hit;
  }
  return null;
}

/**
 * The target model's printer preset at the main printer's nozzle size:
 * "Bambu Lab <long name> <size> nozzle", in tier order.
 */
export function printerPresetForModel(
  by: UnifiedPresetsResponse,
  model: string,
  mainPrinterName: string | null,
  printerModels: Record<string, string>,
): UnifiedPreset | null {
  const size = profileNozzleDiameter(mainPrinterName) ?? '0.4';
  const longNames = Object.entries(printerModels)
    .filter(([, short]) => sameModel(short, model))
    .map(([long]) => long);
  for (const long of longNames) {
    const wanted = `${long} ${size} nozzle`.toLowerCase();
    const hit = firstByTier(by, 'printer', (p) => p.name.toLowerCase() === wanted);
    if (hit) return hit;
  }
  return null;
}

function refOf(p: UnifiedPreset | null): PresetRef | null {
  return p ? { source: p.source, id: p.id } : null;
}

/** Resolve the main slice's picks for one more printer model. */
export function resolveExtraTarget(args: {
  by: UnifiedPresetsResponse;
  model: string;
  mainPrinterName: string | null;
  mainProcess: PresetRef | null;
  mainFilaments: (PresetRef | null)[];
  slots: { type: string; color: string }[];
  printerModels: Record<string, string>;
  compatIndex: PrinterCompatibilityIndex;
}): ExtraTarget {
  const { by, model, mainPrinterName, mainProcess, mainFilaments, slots, printerModels, compatIndex } = args;
  const printer = printerPresetForModel(by, model, mainPrinterName, printerModels);
  const printerName = printer?.name ?? null;
  const empty: ExtraTarget = {
    model,
    printer: null,
    printerName: null,
    process: null,
    processName: null,
    processFallback: false,
    filaments: mainFilaments.map(() => null),
    filamentNames: mainFilaments.map(() => null),
    filamentFallbacks: [],
  };
  if (!printer) return empty;

  const variantOf = (slot: 'process' | 'filament', ref: PresetRef | null): UnifiedPreset | null => {
    const main = findPreset(by, ref, slot);
    if (!main) return null;
    const base = presetBaseName(main.name);
    const variant = firstByTier(
      by,
      slot,
      (p) => presetBaseName(p.name) === base && presetCompatibility(p, slot, printerName, compatIndex) === 'match',
    );
    if (variant) return variant;
    // A preset that names no printer ("Elegoo Rapid PLA" from the cloud) is
    // offered for every printer by the dialog itself, so it is kept as is.
    return presetCompatibility(main, slot, printerName, compatIndex) === 'unknown' ? main : null;
  };

  let process = variantOf('process', mainProcess);
  const processFallback = process == null;
  if (!process) {
    process = findPreset(by, pickProcessDefault(by, printerName, compatIndex), 'process');
  }

  const filamentFallbacks: number[] = [];
  const filaments = mainFilaments.map((ref, i) => {
    const variant = variantOf('filament', ref);
    if (variant) return variant;
    filamentFallbacks.push(i);
    const main = findPreset(by, ref, 'filament');
    const required = {
      type: slots[i]?.type || main?.filament_type || '',
      color: slots[i]?.color || main?.filament_colour || '',
    };
    // Without a material to go on the auto-pick is a guess; the row is then
    // left unresolved and the model can't be ticked.
    if (!required.type) return null;
    return findPreset(by, pickFilamentForSlot(by, required, printerName, compatIndex), 'filament');
  });

  return {
    model,
    printer: refOf(printer),
    printerName,
    process: refOf(process),
    processName: process?.name ?? null,
    processFallback,
    filaments: filaments.map(refOf),
    filamentNames: filaments.map((p) => p?.name ?? null),
    filamentFallbacks,
  };
}

/** Whether every preset of a target resolved, so it can be sliced. */
export function extraTargetReady(t: ExtraTarget): boolean {
  return t.printer != null && t.process != null && t.filaments.length > 0 && t.filaments.every((f) => f != null);
}
