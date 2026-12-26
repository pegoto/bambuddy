import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { AlertTriangle, ChevronDown, ChevronRight, Disc3 } from 'lucide-react';
import { api } from '../api/client';

const grams = (value: number) => (value >= 1000 ? `${(value / 1000).toFixed(2)} kg` : `${Math.round(value)} g`);

/** What the whole queue uses of each filament, next to what is in stock (#1497). */
export function QueueFilamentDemand() {
  const { t } = useTranslation();
  const [open, setOpen] = useState<boolean | null>(null);
  // Under the 'queue' key, so everything that refreshes the queue refreshes this.
  const { data } = useQuery({ queryKey: ['queue', 'filament-demand'], queryFn: api.getQueueFilamentDemand });
  const lines = data ?? [];
  if (lines.length === 0) return null;
  const short = lines.filter((line) => (line.short_grams ?? 0) > 0);
  const shown = open ?? false;

  return (
    <section className="mb-4 rounded-lg border border-bambu-dark-tertiary bg-bambu-dark-secondary" aria-label={t('queue.demand.title')}>
      <button
        type="button"
        aria-expanded={shown}
        onClick={() => setOpen(!shown)}
        className="w-full flex items-center gap-2 px-4 py-2.5 text-sm text-left"
      >
        <Disc3 className="w-4 h-4 text-bambu-gray" />
        <span className="text-white">{t('queue.demand.title')}</span>
        {short.length > 0 ? (
          <span className="flex items-center gap-1 text-xs text-yellow-700 dark:text-yellow-400">
            <AlertTriangle className="w-3.5 h-3.5" />
            {t('queue.demand.short', { count: short.length })}
          </span>
        ) : (
          <span className="text-xs text-bambu-gray">{t('queue.demand.summary', { count: lines.length })}</span>
        )}
        <span className="ml-auto text-bambu-gray">
          {shown ? <ChevronDown className="w-4 h-4" /> : <ChevronRight className="w-4 h-4" />}
        </span>
      </button>
      {shown && (
        <div className="px-4 pb-3 overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-xs text-bambu-gray">
                <th className="py-1 font-normal">{t('queue.demand.filament')}</th>
                <th className="py-1 font-normal text-right">{t('queue.demand.needed')}</th>
                <th className="py-1 font-normal text-right">{t('queue.demand.have')}</th>
                <th className="py-1 font-normal text-right">{t('queue.demand.missing')}</th>
              </tr>
            </thead>
            <tbody>
              {lines.map((line) => {
                const missing = line.short_grams ?? 0;
                return (
                  <tr key={`${line.type}|${line.color}|${line.tray_info_idx}`} className="border-t border-bambu-dark-tertiary/60">
                    <td className="py-1.5 text-white">
                      <span className="flex items-center gap-2">
                        <span
                          className="w-3.5 h-3.5 rounded-full border border-white/30 flex-shrink-0"
                          style={{ backgroundColor: line.color.slice(0, 7) }}
                        />
                        {line.name || line.type}
                        <span className="text-xs text-bambu-gray">{t('queue.demand.jobs', { count: line.jobs })}</span>
                      </span>
                    </td>
                    <td className="py-1.5 text-right text-white">{grams(line.needed_grams)}</td>
                    <td className="py-1.5 text-right text-bambu-gray" title={line.match === 'color' ? t('queue.demand.colorMatch') : undefined}>
                      {line.have_grams == null ? '?' : `${line.match === 'color' ? '≈ ' : ''}${grams(line.have_grams)}`}
                    </td>
                    <td className={`py-1.5 text-right ${missing > 0 ? 'text-yellow-700 dark:text-yellow-400' : 'text-bambu-gray'}`}>
                      {line.short_grams == null ? '' : missing > 0 ? grams(missing) : '✓'}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          <p className="mt-2 text-xs text-bambu-gray">{t('queue.demand.note')}</p>
        </div>
      )}
    </section>
  );
}
