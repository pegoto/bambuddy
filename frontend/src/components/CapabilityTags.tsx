import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Plus, Tag, X } from 'lucide-react';
import { api } from '../api/client';
import type { Printer } from '../api/client';
import { useAuth } from '../contexts/AuthContext';
import { useToast } from '../contexts/ToastContext';
import { knownCapabilities, sameTag as same } from '../utils/capabilities';

const MAX_TAG_LENGTH = 40;

/** What a printer can do (#1306), edited on its card. */
export function PrinterCapabilities({ printer }: { printer: Printer }) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const [adding, setAdding] = useState(false);
  const [text, setText] = useState('');
  const tags = printer.capabilities ?? [];
  const canEdit = hasPermission('printers:control');
  const suggestions = knownCapabilities(queryClient.getQueryData<Printer[]>(['printers'])).filter(
    (tag) => !tags.some((own) => same(own, tag)),
  );

  const mutation = useMutation({
    mutationFn: (next: string[]) => api.setPrinterCapabilities(printer.id, next),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['printers'] }),
    onError: (error: Error) => showToast(error.message || t('printers.capabilities.saveFailed'), 'error'),
  });

  const add = () => {
    const tag = text.trim();
    setAdding(false);
    setText('');
    if (tag && !tags.some((own) => same(own, tag))) mutation.mutate([...tags, tag]);
  };

  if (tags.length === 0 && !canEdit) return null;
  return (
    <div className="flex flex-wrap items-center gap-1 mt-1" onClick={(event) => event.stopPropagation()}>
      {tags.map((tag) => (
        <span key={tag} className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-bambu-dark-tertiary text-xs text-white">
          {tag}
          {canEdit && (
            <button
              type="button"
              disabled={mutation.isPending}
              aria-label={t('printers.capabilities.remove', { tag })}
              onClick={() => mutation.mutate(tags.filter((own) => own !== tag))}
              className="text-bambu-gray hover:text-white"
            >
              <X className="w-3 h-3" />
            </button>
          )}
        </span>
      ))}
      {canEdit &&
        (adding ? (
          <>
            <input
              autoFocus
              value={text}
              maxLength={MAX_TAG_LENGTH}
              list={`capabilities-${printer.id}`}
              aria-label={t('printers.capabilities.add')}
              placeholder={t('printers.capabilities.placeholder')}
              onChange={(event) => setText(event.target.value)}
              onBlur={add}
              onKeyDown={(event) => {
                if (event.key === 'Enter') add();
                if (event.key === 'Escape') {
                  setText('');
                  setAdding(false);
                }
              }}
              className="w-36 px-1.5 py-0.5 text-xs bg-bambu-dark border border-bambu-dark-tertiary rounded text-white focus:border-bambu-green focus:outline-none"
            />
            <datalist id={`capabilities-${printer.id}`}>
              {suggestions.map((tag) => (
                <option key={tag} value={tag} />
              ))}
            </datalist>
          </>
        ) : (
          <button
            type="button"
            disabled={mutation.isPending}
            title={t('printers.capabilities.hint')}
            onClick={() => setAdding(true)}
            className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded border border-dashed border-bambu-dark-tertiary text-xs text-bambu-gray hover:text-white"
          >
            {tags.length === 0 ? <Tag className="w-3 h-3" /> : <Plus className="w-3 h-3" />}
            {tags.length === 0 && t('printers.capabilities.add')}
          </button>
        ))}
    </div>
  );
}

/** What a job needs of its printer, from the tags in use (#1306). */
export function CapabilityPicker({
  known,
  value,
  onChange,
}: {
  known: string[];
  value: string[];
  onChange: (tags: string[]) => void;
}) {
  const { t } = useTranslation();
  // A tag no printer has any more stays listed while the job asks for it.
  const tags = [...known, ...value.filter((tag) => !known.some((other) => same(other, tag)))];
  if (tags.length === 0) return null;
  return (
    <div>
      <p className="text-xs text-bambu-gray mb-1">{t('printModal.capabilities.label')}</p>
      <div className="flex flex-wrap gap-1.5">
        {tags.map((tag) => {
          const on = value.some((other) => same(other, tag));
          return (
            <button
              key={tag}
              type="button"
              aria-pressed={on}
              onClick={() => onChange(on ? value.filter((other) => !same(other, tag)) : [...value, tag])}
              className={`px-2 py-1 rounded border text-xs ${
                on ? 'border-bambu-green text-white bg-bambu-green/20' : 'border-bambu-dark-tertiary text-bambu-gray hover:text-white'
              }`}
            >
              {tag}
            </button>
          );
        })}
      </div>
    </div>
  );
}
