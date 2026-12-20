import { describe, it, expect } from 'vitest';
import type { PresetSource, UnifiedPreset, UnifiedPresetsResponse } from '../../api/client';
import {
  extraModelChoices,
  extraTargetReady,
  presetBaseName,
  resolveExtraTarget,
} from '../../utils/sliceSeveralPrinters';
import { buildCompatibilityIndex } from '../../utils/slicerPrinterMatch';

const MODELS = {
  'Bambu Lab H2D': 'H2D',
  'Bambu Lab H3C': 'H3C',
  'Bambu Lab A1 mini': 'A1 Mini',
  'Bambu Lab A1M': 'A1 Mini',
};
const idx = buildCompatibilityIndex(MODELS, {});

const p = (name: string, extra: Partial<UnifiedPreset> = {}, source: PresetSource = 'standard'): UnifiedPreset => ({
  id: `${source}-${name}`,
  name,
  source,
  ...extra,
});
const empty = () => ({ printer: [], process: [], filament: [] }) as UnifiedPresetsResponse['standard'];
function listing(standard: Partial<UnifiedPresetsResponse['standard']>, cloud: Partial<UnifiedPresetsResponse['cloud']> = {}) {
  return {
    local: empty(),
    orca_cloud: empty(),
    cloud: { ...empty(), ...cloud },
    standard: { ...empty(), ...standard },
    cloud_status: 'ok',
    orca_cloud_status: 'ok',
  } as unknown as UnifiedPresetsResponse;
}

const by = listing(
  {
    printer: ['Bambu Lab H3C 0.4 nozzle', 'Bambu Lab H2D 0.4 nozzle', 'Bambu Lab H2D 0.6 nozzle', 'Bambu Lab A1 mini 0.4 nozzle'].map((n) => p(n)),
    process: [
      '0.16mm Standard @BBL H3C',
      '0.20mm Standard @BBL H3C',
      '0.16mm Standard @BBL H2D',
      '0.20mm Standard @BBL H2D',
      '0.20mm Standard @BBL A1M',
    ].map((n) => p(n)),
    filament: [
      p('Bambu PETG HF @BBL H3C', { filament_type: 'PETG' }),
      p('Bambu PETG HF @BBL H2D 0.4 nozzle', { filament_type: 'PETG' }),
      p('Bambu PETG HF @BBL H2D 0.6 nozzle', { filament_type: 'PETG' }),
      p('Bambu PETG HF @BBL A1M', { filament_type: 'PETG' }),
      p('Bambu PLA Silk @BBL H3C', { filament_type: 'PLA' }),
      p('Bambu PLA Basic @BBL H2D', { filament_type: 'PLA' }),
      p('Odd Blend @BBL H3C'),
    ],
  },
  { filament: [p('Elegoo Rapid PLA', {}, 'cloud')] },
);
const ref = (slot: 'process' | 'filament', name: string, source: PresetSource = 'standard') => {
  const hit = by[source][slot].find((x) => x.name === name);
  if (!hit) throw new Error(name);
  return { source: hit.source, id: hit.id };
};
const resolve = (model: string, process: string, filaments: { name: string; source?: PresetSource }[], slots?: { type: string; color: string }[]) =>
  resolveExtraTarget({
    by,
    model,
    mainPrinterName: 'Bambu Lab H3C 0.4 nozzle',
    mainProcess: ref('process', process),
    mainFilaments: filaments.map((f) => ref('filament', f.name, f.source)),
    slots: slots ?? filaments.map(() => ({ type: '', color: '' })),
    printerModels: MODELS,
    compatIndex: idx,
  });

describe('slice for several printers (#3838)', () => {
  it('strips the printer tag', () => {
    expect(presetBaseName('0.20mm Standard @BBL H3C')).toBe('0.20mm Standard');
    expect(presetBaseName('Bambu PETG HF @BBL H2D 0.4 nozzle')).toBe('Bambu PETG HF');
    expect(presetBaseName('Elegoo Rapid PLA')).toBe('Elegoo Rapid PLA');
  });

  it('offers each other model the user has, once', () => {
    expect(extraModelChoices(['H2D', 'H3C', 'A1 Mini', 'H2D', null], 'H3C')).toEqual(['H2D', 'A1 Mini']);
    expect(extraModelChoices(['H3C'], 'H3C')).toEqual([]);
  });

  it("carries each pick to the other model's variant", () => {
    const t = resolve('H2D', '0.20mm Standard @BBL H3C', [{ name: 'Bambu PETG HF @BBL H3C' }]);
    expect(t.printerName).toBe('Bambu Lab H2D 0.4 nozzle');
    expect(t.processName).toBe('0.20mm Standard @BBL H2D');
    expect(t.processFallback).toBe(false);
    // The H2D's 0.4 variant, not the 0.6 one.
    expect(t.filamentNames).toEqual(['Bambu PETG HF @BBL H2D 0.4 nozzle']);
    expect(t.filamentFallbacks).toEqual([]);
    expect(extraTargetReady(t)).toBe(true);
  });

  it('resolves the A1 mini through its short code', () => {
    const t = resolve('A1 Mini', '0.20mm Standard @BBL H3C', [{ name: 'Bambu PETG HF @BBL H3C' }]);
    expect(t.printerName).toBe('Bambu Lab A1 mini 0.4 nozzle');
    expect(t.processName).toBe('0.20mm Standard @BBL A1M');
    expect(t.filamentNames).toEqual(['Bambu PETG HF @BBL A1M']);
  });

  it('falls back to the auto-pick and says so when the model has no such preset', () => {
    const t = resolve('A1 Mini', '0.16mm Standard @BBL H3C', [{ name: 'Bambu PETG HF @BBL H3C' }]);
    expect(t.processName).toBe('0.20mm Standard @BBL A1M');
    expect(t.processFallback).toBe(true);
    const silk = resolve('H2D', '0.20mm Standard @BBL H3C', [{ name: 'Bambu PLA Silk @BBL H3C' }], [{ type: 'PLA', color: '' }]);
    expect(silk.filamentNames).toEqual(['Bambu PLA Basic @BBL H2D']);
    expect(silk.filamentFallbacks).toEqual([0]);
  });

  it('keeps a preset that names no printer', () => {
    const t = resolve('H2D', '0.20mm Standard @BBL H3C', [{ name: 'Elegoo Rapid PLA', source: 'cloud' }]);
    expect(t.filamentNames).toEqual(['Elegoo Rapid PLA']);
    expect(t.filamentFallbacks).toEqual([]);
  });

  it('leaves a filament unresolved rather than guess without a material', () => {
    const t = resolve('A1 Mini', '0.20mm Standard @BBL H3C', [{ name: 'Odd Blend @BBL H3C' }]);
    expect(t.filaments).toEqual([null]);
    expect(extraTargetReady(t)).toBe(false);
  });

  it('is not ready without a printer profile at that nozzle size', () => {
    const t = resolveExtraTarget({
      by,
      model: 'A1 Mini',
      mainPrinterName: 'Bambu Lab H3C 0.6 nozzle',
      mainProcess: ref('process', '0.20mm Standard @BBL H3C'),
      mainFilaments: [ref('filament', 'Bambu PETG HF @BBL H3C')],
      slots: [{ type: 'PETG', color: '' }],
      printerModels: MODELS,
      compatIndex: idx,
    });
    expect(t.printer).toBeNull();
    expect(extraTargetReady(t)).toBe(false);
  });
});
