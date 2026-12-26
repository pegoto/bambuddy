"""Which spool takes over when one runs out, picked per job (#4095).

The printer's own AMS Filament Backup only switches to a slot whose filament
settings equal those of the empty one. So for a job that names other spools as
backups, their slots are given the main slot's settings right before the print
starts, and their own settings back once it is over. What was borrowed is kept
on the printer row until every slot is restored, so a restart, a lost
connection or a cancelled job cannot leave a slot mislabelled.

A plan (``PrintQueueItem.backup_plan``) is one of

* ``{"mode": "pause"}``: backup off for this print; it pauses at the runout
* ``{"mode": "material"}``: any loaded spool of the same material may take over
* ``{"mode": "slots", "slots": {"<main tray>": [<backup trays>]}}``

with global tray ids. No plan leaves everything as the printer has it.

A Bambu spool with an RFID tag keeps its own settings (the printer reads them
off the tag), so it is only ever a backup when it already matches.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable, Mapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer import Printer
from backend.app.services.filament_deficit import _extruder_side_for_ams, _live_trays, _tray_keys
from backend.app.services.printer_manager import printer_manager
from backend.app.services.slot_nozzle import resolve_slot_nozzle
from backend.app.services.spool_tag_matcher import is_valid_tag
from backend.app.utils.filament_types import canonical_filament_type
from backend.app.utils.tray_ids import TrayLayout

logger = logging.getLogger(__name__)

MODES = ("pause", "material", "slots")
_FIELDS = (
    "tray_info_idx",
    "tray_type",
    "tray_sub_brands",
    "tray_color",
    "cols",
    "ctype",
    "nozzle_temp_min",
    "nozzle_temp_max",
    "cali_idx",
)
_ACTIVE_STATES = ("PREPARE", "SLICING", "RUNNING", "PAUSE")
CONFIRM_SECONDS = 12.0
_POLL_SECONDS = 0.5


def clean_plan(plan: Mapping[str, Any] | None) -> dict | None:
    """A stored plan from a request; None for "as the printer is set". ValueError when malformed."""
    if not plan:
        return None
    mode = plan.get("mode")
    if mode in (None, "printer"):
        return None
    if mode not in MODES:
        raise ValueError(f"Unknown backup mode: {mode}")
    if mode != "slots":
        return {"mode": mode}
    slots = plan.get("slots")
    if not isinstance(slots, Mapping):
        raise ValueError("Backup slots are missing")
    out: dict[str, list[int]] = {}
    used: set[int] = set()
    for main, backups in slots.items():
        try:
            main_id, ids = int(main), [int(b) for b in backups]
        except (TypeError, ValueError):
            raise ValueError("Backup slots must be tray numbers") from None
        ids = list(dict.fromkeys(ids))
        if main_id in ids or used.intersection(ids):
            raise ValueError("A slot can back up only one other slot")
        used.update(ids)
        if ids:
            out[str(main_id)] = ids
    if used.intersection(int(m) for m in out):
        raise ValueError("A slot the job prints from cannot be a backup")
    return {"mode": "slots", "slots": out} if out else None


def _settings_of(tray: Mapping) -> dict:
    return {field: tray.get(field) for field in _FIELDS}


def _same_settings(a: Mapping, b: Mapping) -> bool:
    def norm(t: Mapping) -> tuple:
        return (
            str(t.get("tray_info_idx") or "").strip(),
            str(t.get("tray_type") or "").strip().upper(),
            str(t.get("tray_color") or "").strip().upper()[:6],
        )

    return norm(a) == norm(b)


def _tagged(tray: Mapping) -> bool:
    return is_valid_tag(str(tray.get("tag_uid") or ""), str(tray.get("tray_uuid") or ""))


def choose_backups(
    plan: Mapping, trays: Mapping[int, dict], used: Iterable[int], side_of: Mapping[int, int], external: set[int]
) -> dict[int, list[int]]:
    """Main tray -> the backup trays whose settings must change, for the trays loaded now."""
    used = [t for t in dict.fromkeys(used) if t in trays and t not in external]
    taken: set[int] = set(used)
    out: dict[int, list[int]] = {}
    for main in used:
        main_tray = trays[main]
        if not main_tray.get("tray_type") or not main_tray.get("tray_info_idx"):
            continue
        if plan.get("mode") == "slots":
            wanted = [int(t) for t in plan.get("slots", {}).get(str(main), [])]
        else:
            wanted = sorted(trays)
        material = canonical_filament_type(main_tray.get("tray_type"))
        for tray_id in wanted:
            tray = trays.get(tray_id)
            if (
                tray is None
                or tray_id in taken
                or tray_id in external
                # Two nozzles do not share spools.
                or side_of.get(tray_id) != side_of.get(main)
                or canonical_filament_type(tray.get("tray_type")) != material
                or not tray.get("tray_type")
            ):
                continue
            taken.add(tray_id)
            if _same_settings(tray, main_tray) or _tagged(tray):
                continue
            out.setdefault(main, []).append(tray_id)
    return out


def _snapshot(printer_id: int) -> tuple[dict[int, dict], TrayLayout, dict[int, int], set[int]]:
    from backend.app.utils.printer_models import is_dual_nozzle_model

    state = printer_manager.get_status(printer_id)
    trays = _live_trays(printer_id)
    layout = TrayLayout.from_state(state)
    model = printer_manager.get_model(printer_id)
    dual = bool(model and is_dual_nozzle_model(model))
    ams_map = dict(getattr(state, "ams_extruder_map", None) or {})
    if getattr(getattr(state, "fila_switch", None), "installed", False):
        dual = False  # the track switch brings every AMS to either nozzle
    sides = {t: _extruder_side_for_ams(layout.slot_key(t)[0], ams_map, dual) for t in trays}
    return trays, layout, sides, {t for t in trays if layout.is_external(t)}


def _send(printer_id: int, client, layout: TrayLayout, tray_id: int, values: Mapping) -> bool:
    ams_id, slot = layout.slot_key(tray_id)

    def temp(value: object) -> int:
        try:
            return int(float(str(value)))
        except (TypeError, ValueError):
            return 0

    colors, ctype = values.get("cols"), values.get("ctype")
    sent = client.ams_set_filament_setting(
        ams_id,
        slot,
        tray_info_idx=str(values.get("tray_info_idx") or ""),
        tray_type=str(values.get("tray_type") or ""),
        tray_sub_brands=str(values.get("tray_sub_brands") or ""),
        tray_color=str(values.get("tray_color") or "FFFFFFFF"),
        nozzle_temp_min=temp(values.get("nozzle_temp_min")),
        nozzle_temp_max=temp(values.get("nozzle_temp_max")),
        tray_colors=[str(c) for c in colors] if isinstance(colors, list) and colors else None,
        tray_ctype=temp(ctype) if ctype is not None else None,
    )
    # The flow (K) profile is not part of the setting: a slot keeps the one of
    # its former filament unless it is selected too.
    cali_idx = values.get("cali_idx")
    if sent and cali_idx is not None:
        nozzle = resolve_slot_nozzle(client.state, ams_id, slot, printer_manager.get_model(printer_id)).diameter
        client.extrusion_cali_sel(
            ams_id=ams_id,
            tray_id=slot,
            cali_idx=temp(cali_idx),
            filament_id=_k_filament(client.state, temp(cali_idx), nozzle) or str(values.get("tray_info_idx") or ""),
            nozzle_diameter=nozzle,
        )
    return sent


def _k_filament(state, cali_idx: int, nozzle: str) -> str | None:
    """The filament a K profile is filed under, which its selection must name."""
    for profile in getattr(state, "kprofiles", None) or []:
        if profile.slot_id == cali_idx and profile.nozzle_diameter == nozzle and cali_idx >= 0:
            return profile.filament_id or None
    return None


async def _confirmed(printer_id: int, expected: Mapping[int, Mapping]) -> set[int]:
    """The trays the printer reports with the settings sent, waiting a little for them."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + CONFIRM_SECONDS
    while True:
        trays = _live_trays(printer_id)
        done = {t for t, values in expected.items() if t in trays and _same_settings(trays[t], values)}
        if len(done) == len(expected) or loop.time() >= deadline:
            return done
        await asyncio.sleep(_POLL_SECONDS)


async def prepare(db: AsyncSession, item: PrintQueueItem, ams_mapping: Iterable[int] | None) -> None:
    """Set the backup slots up for ``item``, about to be sent to its printer.

    Never stops the print: a slot that cannot be set stays as it was and the
    printer pauses at the runout, as it would have without a backup.
    """
    plan = item.backup_plan
    printer_id = item.printer_id
    client = printer_manager.get_client(printer_id) if printer_id is not None else None
    if not plan or client is None:
        return
    printer = await db.get(Printer, printer_id)
    if printer is None:
        return
    if printer.backup_borrow:
        logger.warning("Queue item %s: slots of an earlier print are not restored yet; no backup set", item.id)
        return

    trays, layout, sides, external = _snapshot(printer_id)
    was_on = client.state.ams_filament_backup
    want_on = plan.get("mode") != "pause"
    chosen = choose_backups(plan, trays, ams_mapping or [], sides, external) if want_on else {}
    slots = {
        str(tray_id): {"own": _settings_of(trays[tray_id]), "lent": _settings_of(trays[main])}
        for main, tray_ids in chosen.items()
        for tray_id in tray_ids
    }
    switch = was_on is not None and was_on != want_on
    if not slots and not switch:
        return

    # Stored before the first command, so whatever happens next can be undone.
    printer.backup_borrow = {"item_id": item.id, "backup_was": was_on if switch else None, "slots": slots}
    await db.commit()

    if switch:
        client.set_ams_filament_backup(want_on)
    for tray_id, change in slots.items():
        _send(printer_id, client, layout, int(tray_id), change["lent"])
    done = await _confirmed(printer_id, {int(t): change["lent"] for t, change in slots.items()})
    logger.info("Queue item %s: backup slots %s set on printer %s", item.id, sorted(done), printer_id)
    if len(done) < len(slots):
        logger.warning(
            "Queue item %s: printer %s did not take the backup settings for slots %s",
            item.id,
            printer_id,
            sorted(int(t) for t in slots if int(t) not in done),
        )


async def restore_finished(db: AsyncSession) -> set[int]:
    """Give borrowed slots their own settings back once their print is over.

    Returns the printers still waiting for that. They take no job until then:
    the next one would be matched against a borrowed colour.
    """
    printers = (await db.execute(select(Printer).where(Printer.backup_borrow.is_not(None)))).scalars().all()
    waiting: set[int] = set()
    for printer in printers:
        borrow = printer.backup_borrow or {}
        job = (
            await db.execute(
                select(PrintQueueItem.status, PrintQueueItem.dispatching_at).where(
                    PrintQueueItem.id == borrow.get("item_id")
                )
            )
        ).one_or_none()
        # Being sent, or printing (also before the printer has reported it).
        in_use = job is not None and (job.status == "printing" or job.dispatching_at is not None)
        client = printer_manager.get_client(printer.id)
        if client is None or not client.state.connected:
            waiting.add(printer.id)
            continue
        if in_use or client.state.state in _ACTIVE_STATES:
            continue
        try:
            left = await _restore(printer.id, client, borrow)
        except Exception:
            logger.exception("Restoring the backup slots of printer %s failed", printer.id)
            left = borrow
        printer.backup_borrow = left
        await db.commit()
        if left:
            waiting.add(printer.id)
    return waiting


async def _restore(printer_id: int, client, borrow: dict) -> dict | None:
    trays, layout, _sides, _external = _snapshot(printer_id)
    if not trays:
        return borrow
    expected: dict[int, dict] = {}
    for key, change in (borrow.get("slots") or {}).items():
        tray = trays.get(int(key))
        # Empty now, or set to something else since (by hand, or another spool
        # went in): what was borrowed is gone, and overwriting would be wrong.
        if tray is None or not tray.get("tray_type") or _tagged(tray) or not _same_settings(tray, change["lent"]):
            continue
        expected[int(key)] = change["own"]
        _send(printer_id, client, layout, int(key), change["own"])
    if borrow.get("backup_was") is not None:
        client.set_ams_filament_backup(borrow["backup_was"])
    if expected:
        done = await _confirmed(printer_id, expected)
        left = {str(t): borrow["slots"][str(t)] for t in expected if t not in done}
        if left:
            logger.warning("Printer %s: slots %s not restored yet, trying again", printer_id, sorted(left))
            return {**borrow, "backup_was": None, "slots": left}
    logger.info("Printer %s: backup slots restored", printer_id)
    return None


def borrowed_slots(borrow: Mapping | None, layout: TrayLayout) -> set[tuple[int, int]]:
    """(ams, slot) pairs that carry another spool's settings right now."""
    return {layout.slot_key(int(tray_id)) for tray_id in (borrow or {}).get("slots", {})}


def matching_groups(printer_id: int) -> list[list[int]]:
    """Loaded trays the printer would treat as each other's backup, by their settings."""
    trays, _layout, sides, external = _snapshot(printer_id)
    groups: dict[tuple[int, str], list[int]] = {}
    for tray_id, key in _tray_keys(trays).items():
        if tray_id not in external and not key.startswith("unmatched:"):
            groups.setdefault((sides[tray_id], key), []).append(tray_id)
    return [sorted(g) for g in groups.values() if len(g) > 1]
