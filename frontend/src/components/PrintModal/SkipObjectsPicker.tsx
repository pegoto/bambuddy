import { useEffect, useMemo, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { CheckSquare, ChevronDown, ChevronRight, Loader2, Square } from 'lucide-react';
import { api } from '../../api/client';
import { pickObjectIdAt, plateClickToMaskPoint } from '../../utils/skipObjects';
import { SkipObjectsIcon } from '../SkipObjectsModal';

interface SkipObjectsPickerProps {
  source: { kind: 'archives' | 'library'; id: number };
  plateId: number;
  skipped: number[];
  onChange: (ids: number[]) => void;
}

/** Leave objects of the plate out of the print from its first layer (#3670). */
export function SkipObjectsPicker({ source, plateId, skipped, onChange }: SkipObjectsPickerProps) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(skipped.length > 0);
  const [mask, setMask] = useState<ImageData | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  const { data, isLoading } = useQuery({
    queryKey: ['plateObjects', source.kind, source.id, plateId],
    queryFn: () => api.getPlateObjects(source.kind, source.id, plateId),
    staleTime: 5 * 60_000,
  });
  const objects = useMemo(() => data?.objects ?? [], [data]);
  const pickUrl = open && data?.has_pick ? api.getPlateViewUrl(source.kind, source.id, plateId, 'pick') : null;

  useEffect(() => {
    setMask(null);
    if (!pickUrl) return;
    let cancelled = false;
    const image = new Image();
    image.onload = () => {
      if (cancelled) return;
      const canvas = document.createElement('canvas');
      canvas.width = image.naturalWidth || 512;
      canvas.height = image.naturalHeight || 512;
      const context = canvas.getContext('2d', { willReadFrequently: true });
      if (!context) return;
      context.drawImage(image, 0, 0);
      setMask(context.getImageData(0, 0, canvas.width, canvas.height));
    };
    image.src = pickUrl;
    return () => {
      cancelled = true;
    };
  }, [pickUrl]);

  // Some files carry pictures of an earlier slice, whose ids are not this
  // plate's: a tap would then pick nothing, or the wrong object.
  const pictureFits = useMemo(() => {
    if (!mask) return false;
    const ids = new Set(objects.map((object) => object.id));
    for (let at = 0; at < mask.data.length; at += 4) {
      if (mask.data[at + 3] && ids.has(mask.data[at] + (mask.data[at + 1] << 8) + (mask.data[at + 2] << 16))) return true;
    }
    return false;
  }, [mask, objects]);

  useEffect(() => {
    const canvas = canvasRef.current;
    const context = canvas?.getContext('2d');
    if (!canvas || !context || !mask) return;
    canvas.width = mask.width;
    canvas.height = mask.height;
    const overlay = context.createImageData(mask.width, mask.height);
    const out = new Set(skipped);
    for (let at = 0; at < mask.data.length; at += 4) {
      const id = mask.data[at] + (mask.data[at + 1] << 8) + (mask.data[at + 2] << 16);
      if (!out.has(id)) continue;
      const pixel = at / 4;
      const stripe = ((pixel % mask.width) + Math.floor(pixel / mask.width)) % 14 < 7;
      overlay.data.set([239, 68, 68, stripe ? 210 : 140], at);
    }
    context.putImageData(overlay, 0, 0);
  }, [mask, pictureFits, skipped]);

  // One object is the whole print: nothing to leave out.
  if (!isLoading && objects.length < 2 && skipped.length === 0) return null;

  const toggle = (id: number) => {
    if (skipped.includes(id)) onChange(skipped.filter((other) => other !== id));
    // The last one stays: a print of nothing is refused by the server too.
    else if (skipped.length + 1 < objects.length) onChange([...skipped, id]);
  };

  return (
    <div className="border border-bambu-dark-tertiary rounded-lg">
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        className="w-full flex items-center gap-2 px-3 py-2 text-sm text-bambu-gray hover:text-white"
      >
        <SkipObjectsIcon className="w-4 h-4" />
        <span>{t('printModal.skipObjects.title')}</span>
        {skipped.length > 0 && (
          <span className="text-xs text-red-400">
            {t('printModal.skipObjects.count', { count: skipped.length, total: objects.length })}
          </span>
        )}
        {isLoading && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
        <span className="ml-auto">{open ? <ChevronDown className="w-4 h-4" /> : <ChevronRight className="w-4 h-4" />}</span>
      </button>
      {open && objects.length > 0 && (
        <div className="px-3 pb-3 space-y-2">
          <p className="text-xs text-bambu-gray">{t('printModal.skipObjects.hint')}</p>
          <div className="grid gap-3 sm:grid-cols-2">
            {pictureFits && (
              <div className="relative aspect-square rounded bg-gray-900 overflow-hidden cursor-crosshair">
                {data?.has_top && (
                  <img
                    src={api.getPlateViewUrl(source.kind, source.id, plateId, 'top')}
                    alt=""
                    className="absolute inset-0 w-full h-full object-contain"
                  />
                )}
                <canvas
                  ref={canvasRef}
                  aria-label={t('printModal.skipObjects.plate')}
                  className="absolute inset-0 w-full h-full object-contain"
                  onClick={(event) => {
                    if (!mask) return;
                    const box = event.currentTarget.getBoundingClientRect();
                    const point = plateClickToMaskPoint(box, mask.width, mask.height, event.clientX, event.clientY);
                    const id = point && pickObjectIdAt(mask, point.x, point.y);
                    if (id && objects.some((object) => object.id === id)) toggle(id);
                  }}
                />
              </div>
            )}
            <div className="max-h-64 overflow-y-auto">
              {objects.map((object, index) => {
                const out = skipped.includes(object.id);
                return (
                  <button
                    key={object.id}
                    type="button"
                    role="checkbox"
                    aria-checked={out}
                    aria-label={object.name}
                    onClick={() => toggle(object.id)}
                    className="w-full flex items-center gap-2 py-1 text-left text-sm"
                  >
                    {out ? (
                      <CheckSquare className="w-4 h-4 flex-shrink-0 text-red-400" />
                    ) : (
                      <Square className="w-4 h-4 flex-shrink-0 text-bambu-gray" />
                    )}
                    <span className="w-5 flex-shrink-0 text-right text-xs text-bambu-gray">{index + 1}</span>
                    <span className={`truncate ${out ? 'text-red-400 line-through' : 'text-white'}`}>{object.name}</span>
                  </button>
                );
              })}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
