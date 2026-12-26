"""Filament the queue still needs, next to what the inventory holds (#1497).

A plain sum, not a forecast: grams per filament over the pending jobs and the
ones printing (their usage is only booked when they end), against the grams
left on active spools. It does not look at which printer a spool sits in.
"""

from __future__ import annotations

import asyncio
import json
from collections import OrderedDict
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.core.config import settings
from backend.app.models.print_queue import PrintQueueItem, PrintQueueVariant
from backend.app.services.filament_requirements import extract_filament_requirements
from backend.app.services.inventory_stock import StockEntry, inventory_stock, stock_in
from backend.app.services.spool_identity import forced_variant
from backend.app.utils.filament_names import BUILTIN_FILAMENT_NAMES
from backend.app.utils.filament_types import canonical_filament_type

_CACHE_SIZE = 256
_requirements_cache: OrderedDict[tuple, list[dict]] = OrderedDict()


@dataclass
class DemandLine:
    type: str
    color: str  # "#RRGGBB"
    name: str  # The make's name when it is known, else the type
    tray_info_idx: str
    jobs: int
    needed_grams: float
    # None: the inventory never held this filament, or Spoolman keeps it.
    have_grams: float | None
    spools: int | None
    # "exact" = this very filament; "color" = same type and colour of another make.
    match: str | None
    short_grams: float

    def to_dict(self) -> dict:
        return asdict(self)


def _color(value: object) -> str:
    text = str(value or "").lstrip("#").upper()[:6]
    return f"#{text}" if len(text) == 6 else ""


def _requirements(path: Path, plate_id: int | None) -> list[dict]:
    """The plate's filaments, re-read only when the file changed."""
    try:
        stat = path.stat()
    except OSError:
        return []
    key = (str(path), stat.st_mtime_ns, stat.st_size, plate_id)
    if key in _requirements_cache:
        _requirements_cache.move_to_end(key)
        return _requirements_cache[key]
    found = extract_filament_requirements(path, plate_id)
    _requirements_cache[key] = found
    while len(_requirements_cache) > _CACHE_SIZE:
        _requirements_cache.popitem(last=False)
    return found


def sum_demand(jobs: Iterable[Iterable[Mapping]], stock: list[StockEntry] | None) -> list[DemandLine]:
    """One line per filament; ``jobs`` holds each job's slots. Short ones first."""
    grouped: dict[tuple[str, str, str], list] = {}
    for slots in jobs:
        seen: set[tuple[str, str, str]] = set()
        for slot in slots:
            grams = float(slot.get("used_grams") or 0)
            type_ = str(slot.get("type") or "").strip().upper()
            if grams <= 0 or not type_:
                continue
            idx = forced_variant(slot.get("tray_info_idx"))
            key = (canonical_filament_type(type_), _color(slot.get("color")), idx)
            entry = grouped.setdefault(key, [type_, 0, 0.0])
            entry[2] += grams
            if key not in seen:
                entry[1] += 1
                seen.add(key)

    lines: list[DemandLine] = []
    for (_canon, color, idx), (type_, count, grams) in grouped.items():
        found, match = None, None
        if stock is not None:
            # A slot sliced with a generic profile names no make, so its type
            # and colour are all there is to match.
            found = stock_in(stock, type_, color, idx)
            match = "exact" if found else None
            if found is None and idx:
                found = stock_in(stock, type_, color, "")
                match = "color" if found else None
        have = found[1] if found else (0.0 if stock is not None else None)
        lines.append(
            DemandLine(
                type=type_,
                color=color,
                name=BUILTIN_FILAMENT_NAMES.get(idx) or type_,
                tray_info_idx=idx,
                jobs=count,
                needed_grams=round(grams, 1),
                have_grams=None if have is None else round(have, 1),
                spools=found[0] if found else (0 if stock is not None else None),
                match=match,
                short_grams=0.0 if have is None else round(max(0.0, grams - have), 1),
            )
        )
    lines.sort(key=lambda line: (-line.short_grams, -line.needed_grams, line.type, line.color))
    return lines


def _job_slots(item: PrintQueueItem) -> list[dict]:
    """What one job uses, with the filaments picked for it in place of the file's."""
    source: PrintQueueItem | PrintQueueVariant = item.variants[0] if item.variants else item
    archive = getattr(source, "archive", None)
    stored = archive.file_path if archive else source.library_file.file_path if source.library_file else None
    if not stored:
        return []
    path = Path(stored)
    if not path.is_absolute():
        path = settings.base_dir / path  # SEC-PATH-OK: stored by Bambuddy when the file was added, not user input
    slots = _requirements(path, source.plate_id)
    if not slots:
        return []
    try:
        overrides = json.loads(source.filament_overrides or "[]")
    except ValueError:
        overrides = []
    picked = {o.get("slot_id"): o for o in overrides if isinstance(o, dict)} if isinstance(overrides, list) else {}
    out = []
    for slot in slots:
        override = picked.get(slot.get("slot_id"))
        if override:
            slot = {
                **slot,
                "type": override.get("type") or slot.get("type"),
                "color": override.get("color") or slot.get("color"),
                "tray_info_idx": override.get("tray_info_idx") or "",
            }
        out.append(slot)
    return out


async def queue_demand(db: AsyncSession, items: list[PrintQueueItem]) -> list[DemandLine]:
    slots = await asyncio.to_thread(lambda: [_job_slots(item) for item in items])
    # Several lines may draw on the same spools when one names a make and
    # another does not; each line is judged on its own.
    stock = await inventory_stock(db, include_archived=True, collapse_idx=False)
    return sum_demand(slots, stock)


def demand_query():
    return (
        select(PrintQueueItem)
        .where(PrintQueueItem.status.in_(("pending", "printing")))
        .options(
            selectinload(PrintQueueItem.archive),
            selectinload(PrintQueueItem.library_file),
            selectinload(PrintQueueItem.variants).selectinload(PrintQueueVariant.library_file),
        )
        .order_by(PrintQueueItem.position)
    )
