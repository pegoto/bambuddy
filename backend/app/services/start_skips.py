"""Objects a queued job leaves out from the start (#3670).

The ids go out with the start command itself (``skip_objects`` in
``project_file``). Not every firmware is known to act on that field, so the
print is watched until the printer lists the objects as skipped; whatever it
does not list is skipped with the ordinary mid-print command, which printers
take once they are printing. A restart picks the watch up again.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Iterable

from sqlalchemy import select

from backend.app.core import database
from backend.app.models.print_queue import PrintQueueItem
from backend.app.services.printer_manager import printer_manager

logger = logging.getLogger(__name__)

POLL_SECONDS = 5.0
# How long one skip command gets to show up in the printer's own list.
RESEND_SECONDS = 30.0
MAX_SENDS = 6
# Bed heating, levelling and a chamber soak all come before the first layer.
GIVE_UP_SECONDS = 4 * 3600.0

_watching: set[int] = set()


def clean_ids(ids: Iterable[object] | None) -> list[int]:
    """Unique object ids. Raises ValueError for anything that is not one."""
    out: list[int] = []
    for value in ids or []:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("Object ids must be whole numbers")
        if value not in out:
            out.append(value)
    return out


async def _still_printing(item_id: int) -> bool:
    async with database.async_session() as db:
        status = (
            await db.execute(select(PrintQueueItem.status).where(PrintQueueItem.id == item_id))
        ).scalar_one_or_none()
    return status == "printing"


async def watch(item_id: int, printer_id: int, object_ids: list[int]) -> bool:
    """See to it that the running print skips ``object_ids``. True once the printer lists them all."""
    if not object_ids or item_id in _watching:
        return False
    _watching.add(item_id)
    try:
        return await _watch(item_id, printer_id, set(object_ids))
    finally:
        _watching.discard(item_id)


async def _watch(item_id: int, printer_id: int, wanted: set[int]) -> bool:
    deadline = time.monotonic() + GIVE_UP_SECONDS
    last_sent = float("-inf")
    sends = 0
    while time.monotonic() < deadline:
        await asyncio.sleep(POLL_SECONDS)
        if not await _still_printing(item_id):
            return False
        client = printer_manager.get_client(printer_id)
        if client is None or not client.state.connected or client.state.state != "RUNNING":
            continue
        missing = wanted - client.confirmed_skipped_objects()
        if not missing:
            logger.info("Queue item %s: printer %s skips objects %s", item_id, printer_id, sorted(wanted))
            return True
        if (client.state.layer_num or 0) < 1 or time.monotonic() - last_sent < RESEND_SECONDS:
            continue
        if sends >= MAX_SENDS:
            logger.error(
                "Queue item %s: printer %s did not skip objects %s; they are being printed",
                item_id,
                printer_id,
                sorted(missing),
            )
            return False
        if client.skip_objects(sorted(missing)):
            sends += 1
            last_sent = time.monotonic()
    return False


async def resume_after_restart() -> None:
    """Watch the jobs that were printing with skipped objects when Bambuddy stopped."""
    from backend.app.core.tasks import spawn_background_task

    async with database.async_session() as db:
        rows = (
            await db.execute(
                select(PrintQueueItem.id, PrintQueueItem.printer_id, PrintQueueItem.skip_objects).where(
                    PrintQueueItem.status == "printing", PrintQueueItem.skip_objects.is_not(None)
                )
            )
        ).all()
    for item_id, printer_id, ids in rows:
        if printer_id is not None and ids:
            spawn_background_task(watch(item_id, printer_id, ids), name=f"start-skips-{item_id}")
