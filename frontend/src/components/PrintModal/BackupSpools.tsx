import { useTranslation } from 'react-i18next';
import type { BackupPlan, PrinterStatus } from '../../api/client';
import { buildLoadedFilaments, type LoadedFilament } from '../../hooks/useFilamentMapping';

interface BackupSpoolsProps {
  plan: BackupPlan | null;
  onChange: (plan: BackupPlan | null) => void;
  /** One known printer: its slots can be picked. Undefined for "any" or several. */
  status?: PrinterStatus;
  /** The trays the job prints from on that printer. */
  usedTrays: number[];
}

const baseType = (type: string | undefined) => (type ?? '').trim().toUpperCase();

/** Which spool takes over when one runs out, for this job only (#4095). */
export function BackupSpools({ plan, onChange, status, usedTrays }: BackupSpoolsProps) {
  const { t } = useTranslation();
  const loaded = status ? buildLoadedFilaments(status) : [];
  const used = [...new Set(usedTrays)].filter((tray) => tray >= 0);
  const mains = used
    .map((tray) => loaded.find((f) => f.globalTrayId === tray))
    .filter((f): f is LoadedFilament => !!f && !f.isExternal);
  const switched = status?.fila_switch?.installed === true;
  const candidates = (main: LoadedFilament) =>
    loaded.filter(
      (f) =>
        !f.isExternal &&
        !used.includes(f.globalTrayId) &&
        baseType(f.type) === baseType(main.type) &&
        (switched || f.extruderId === main.extruderId),
    );
  const picked = plan?.mode === 'slots' ? plan.slots ?? {} : {};
  const canPickSlots = mains.some((main) => candidates(main).length > 0);
  const mode = plan?.mode ?? 'printer';

  // What the printer does without a choice here, as it reports it.
  const groups = (status?.filament_backup_groups ?? [])
    .map((group) => group.map((tray) => loaded.find((f) => f.globalTrayId === tray)?.label).filter(Boolean))
    .filter((labels) => labels.length > 1);

  const toggle = (main: number, tray: number) => {
    const next: Record<string, number[]> = {};
    for (const [key, trays] of Object.entries(picked)) next[key] = trays.filter((other) => other !== tray);
    if (!picked[main]?.includes(tray)) next[main] = [...(next[main] ?? []), tray];
    onChange({ mode: 'slots', slots: Object.fromEntries(Object.entries(next).filter(([, trays]) => trays.length > 0)) });
  };

  return (
    <div className="space-y-1.5">
      <label htmlFor="print-modal-backup" className="block text-xs text-bambu-gray">
        {t('printModal.backup.label')}
      </label>
      <select
        id="print-modal-backup"
        value={mode}
        onChange={(event) => {
          const value = event.target.value;
          onChange(value === 'printer' ? null : value === 'slots' ? { mode: 'slots', slots: {} } : { mode: value as 'pause' | 'material' });
        }}
        className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:border-bambu-green focus:outline-none"
      >
        <option value="printer">{t('printModal.backup.printer')}</option>
        <option value="material">{t('printModal.backup.material')}</option>
        {(canPickSlots || mode === 'slots') && <option value="slots">{t('printModal.backup.slots')}</option>}
        <option value="pause">{t('printModal.backup.pause')}</option>
      </select>

      {mode === 'printer' && status && (
        <p className="text-xs text-bambu-gray">
          {status.ams_filament_backup === false
            ? t('printModal.backup.off')
            : groups.length > 0
              ? t('printModal.backup.groups', { groups: groups.map((labels) => labels.join(' + ')).join(', ') })
              : status.ams_filament_backup
                ? t('printModal.backup.exactOnly')
                : ''}
        </p>
      )}
      {(mode === 'material' || mode === 'slots') && (
        <p className="text-xs text-bambu-gray">{t('printModal.backup.borrowHint')}</p>
      )}
      {mode === 'slots' &&
        mains.map((main) => (
          <div key={main.globalTrayId} className="flex flex-wrap items-center gap-1.5 text-xs">
            <span className="text-white">{t('printModal.backup.after', { slot: main.label, type: main.type })}</span>
            {candidates(main).map((spare) => {
              const on = picked[main.globalTrayId]?.includes(spare.globalTrayId) ?? false;
              return (
                <button
                  key={spare.globalTrayId}
                  type="button"
                  aria-pressed={on}
                  onClick={() => toggle(main.globalTrayId, spare.globalTrayId)}
                  className={`flex items-center gap-1 px-2 py-1 rounded border ${
                    on ? 'border-bambu-green text-white bg-bambu-green/20' : 'border-bambu-dark-tertiary text-bambu-gray hover:text-white'
                  }`}
                >
                  <span className="w-3 h-3 rounded-full border border-white/30" style={{ backgroundColor: spare.color }} />
                  {spare.label}
                </button>
              );
            })}
            {candidates(main).length === 0 && <span className="text-bambu-gray">{t('printModal.backup.none')}</span>}
          </div>
        ))}
    </div>
  );
}
