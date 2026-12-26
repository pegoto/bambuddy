"""Printer capabilities (#1306), objects skipped from the start (#3670), backup spools (#4095)."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer import Printer
from backend.app.services import backup_spools, start_skips
from backend.app.services.bambu_mqtt import BambuMQTTClient
from backend.app.services.print_scheduler import PrintScheduler
from backend.app.services.printer_capabilities import clean_tags, missing_tags
from backend.tests.unit.test_scheduler_build_plates_1306 import _add_item, _item, _run, ctx  # noqa: F401

# --- capabilities -----------------------------------------------------------


def test_tags_are_trimmed_and_compared_without_case():
    assert clean_tags([" Hardened  nozzle ", "hardened nozzle", "", "Enclosure"]) == ["Hardened nozzle", "Enclosure"]
    assert missing_tags(["ENCLOSURE"], ["Enclosure", "Plate swap"]) == ["Plate swap"]
    with pytest.raises(ValueError):
        clean_tags(["x" * 41])


async def _set(ctx, model, row_id, **values):  # noqa: F811
    async with ctx.session_maker() as db:
        row = await db.get(model, row_id)
        for key, value in values.items():
            setattr(row, key, value)
        await db.commit()


async def test_any_model_job_goes_to_the_printer_that_has_it(ctx):  # noqa: F811
    await _set(ctx, Printer, 2, capabilities=["Enclosure"])
    item_id = await _add_item(ctx)
    await _set(ctx, PrintQueueItem, item_id, required_capabilities=["enclosure"])
    await _run(ctx, PrintScheduler())
    assert (await _item(ctx, item_id)).printer_id == 2


async def test_any_model_job_waits_and_says_what_is_missing(ctx):  # noqa: F811
    item_id = await _add_item(ctx)
    await _set(ctx, PrintQueueItem, item_id, required_capabilities=["Enclosure"])
    await _run(ctx, PrintScheduler())
    item = await _item(ctx, item_id)
    assert item.printer_id is None
    assert item.waiting_reason == "No X1C has: Enclosure"


async def test_pinned_job_waits_and_leaves_the_printer_free(ctx):  # noqa: F811
    held = await _add_item(ctx, printer_id=1)
    other = await _add_item(ctx, printer_id=1, position=2)
    await _set(ctx, PrintQueueItem, held, required_capabilities=["Enclosure"])
    launched = await _run(ctx, PrintScheduler())
    assert (await _item(ctx, held)).waiting_reason == "X1C-01 doesn`t have: Enclosure".replace("`", chr(39))
    assert str(other) in str(launched.call_args)
    assert (await _item(ctx, other)).waiting_reason is None


# --- skipped objects --------------------------------------------------------


@pytest.fixture
def client():
    c = BambuMQTTClient(ip_address="10.0.0.9", serial_number="SN-START", access_code="x", model="H3C")
    c._client = MagicMock()
    c.state.connected = True
    c.state.state = "IDLE"
    return c


def _published(c):
    return json.loads(c._client.publish.call_args.args[1])["print"]


def test_start_command_carries_the_objects_only_when_asked(client):
    assert client.start_print("a.gcode.3mf", skip_objects=[7, 9])
    assert _published(client)["skip_objects"] == [7, 9]
    client.state.state = "IDLE"
    assert client.start_print("a.gcode.3mf")
    assert "skip_objects" not in _published(client)


@pytest.fixture
def fast_watch(monkeypatch):
    monkeypatch.setattr(start_skips, "POLL_SECONDS", 0)
    monkeypatch.setattr(start_skips, "RESEND_SECONDS", 0)


async def test_watch_sends_nothing_when_the_start_command_was_enough(client, fast_watch):
    client.state.state, client.state.skipped_objects = "RUNNING", [7, 9]
    with (
        patch.object(start_skips.printer_manager, "get_client", return_value=client),
        patch.object(start_skips, "_still_printing", AsyncMock(return_value=True)),
    ):
        assert await start_skips.watch(1, 1, [7, 9])
    client._client.publish.assert_not_called()


async def test_watch_skips_what_the_printer_did_not_list(client, fast_watch):
    client.state.state, client.state.skipped_objects, client.state.layer_num = "RUNNING", [7], 1

    def answer(*_a, **_k):
        client._process_message({"print": {"command": "push_status", "s_obj": [7, 9]}})

    client._client.publish.side_effect = answer
    # The printer lists it after the command, as skip_objects records the wait.
    with (
        patch.object(start_skips.printer_manager, "get_client", return_value=client),
        patch.object(start_skips, "_still_printing", AsyncMock(return_value=True)),
        patch.object(client, "confirmed_skipped_objects", side_effect=[{7}, {7, 9}]),
    ):
        assert await start_skips.watch(1, 1, [7, 9])
    sent = _published(client)
    assert (sent["command"], sent["obj_list"]) == ("skip_objects", [9])


async def test_watch_gives_up_and_stops_with_the_print(client, fast_watch):
    client.state.state, client.state.layer_num = "RUNNING", 2
    with (
        patch.object(start_skips.printer_manager, "get_client", return_value=client),
        patch.object(start_skips, "_still_printing", AsyncMock(return_value=True)),
    ):
        assert not await start_skips.watch(1, 1, [9])
        assert client._client.publish.call_count == start_skips.MAX_SENDS
    with (
        patch.object(start_skips.printer_manager, "get_client", return_value=client),
        patch.object(start_skips, "_still_printing", AsyncMock(return_value=False)),
    ):
        assert not await start_skips.watch(2, 1, [9])


# --- backup spools ----------------------------------------------------------


def _tray(idx="GFL99", type_="PLA", color="FF0000FF", **more):
    return {
        "tray_info_idx": idx,
        "tray_type": type_,
        "tray_sub_brands": "",
        "tray_color": color,
        "nozzle_temp_min": "190",
        "nozzle_temp_max": "230",
        **more,
    }


def test_plan_validation():
    assert backup_spools.clean_plan(None) is None
    assert backup_spools.clean_plan({"mode": "printer"}) is None
    assert backup_spools.clean_plan({"mode": "slots", "slots": {"0": [1, 1, 2]}}) == {
        "mode": "slots",
        "slots": {"0": [1, 2]},
    }
    for bad in (
        {"mode": "nope"},
        {"mode": "slots", "slots": {"0": [0]}},
        {"mode": "slots", "slots": {"0": [2], "1": [2]}},
        {"mode": "slots", "slots": {"0": [1], "1": [2]}},
        {"mode": "slots", "slots": {"0": ["x"]}},
    ):
        with pytest.raises(ValueError):
            backup_spools.clean_plan(bad)


def test_material_mode_takes_only_spare_untagged_spools_on_the_same_nozzle():
    trays = {
        0: _tray(),
        1: _tray(color="00FF00FF"),
        2: _tray(type_="PETG"),
        3: _tray(color="0000FFFF", tray_uuid="A" * 32),
        4: _tray(color="FFFFFFFF"),
        5: _tray(),
        6: {"tray_type": ""},
        254: _tray(color="111111FF"),
    }
    sides = {0: 0, 1: 0, 2: 0, 3: 0, 4: 1, 5: 0, 6: 0, 254: 0}
    # 5 already matches, so nothing needs changing there.
    assert backup_spools.choose_backups({"mode": "material"}, trays, [0, -1], sides, {254}) == {0: [1]}


def test_slots_mode_never_lends_a_slot_the_job_prints_from():
    trays = {0: _tray(), 1: _tray(color="00FF00FF"), 2: _tray(color="0000FFFF")}
    plan = {"mode": "slots", "slots": {"0": [1, 2]}}
    assert backup_spools.choose_backups(plan, trays, [0, 1], dict.fromkeys(trays, 0), set()) == {0: [2]}


class FakePrinter:
    """Answers slot settings the way a printer does: they show up in its report."""

    def __init__(self, trays, backup=False):
        self.trays, self.deaf, self.k_filaments = trays, False, []
        self.state = SimpleNamespace(
            connected=True, state="IDLE", ams_filament_backup=backup, ams_extruder_map={}, raw_data=None
        )
        self._report()

    def _report(self):
        self.state.raw_data = {"ams": [{"id": 0, "tray": [{"id": i, **t} for i, t in self.trays.items()]}]}

    def ams_set_filament_setting(self, ams_id, slot, **values):
        if not self.deaf:
            values["cols"], values["ctype"] = values.pop("tray_colors", None), values.pop("tray_ctype", None)
            self.trays[slot] = {**self.trays[slot], **values}
            self._report()
        return True

    def extrusion_cali_sel(self, ams_id, tray_id, cali_idx, filament_id, nozzle_diameter):
        self.k_filaments.append(filament_id)
        if not self.deaf:
            self.trays[tray_id]["cali_idx"] = cali_idx
            self._report()
        return True

    def set_ams_filament_backup(self, on):
        self.state.ams_filament_backup = on
        return True


@pytest.fixture
def fake(monkeypatch):
    printer = FakePrinter({0: _tray(), 1: _tray(color="00FF00FF"), 2: _tray(color="0000FFFF")})
    manager = MagicMock()
    manager.get_client.return_value = printer
    manager.get_status.side_effect = lambda _pid: printer.state
    manager.get_model.return_value = "X1C"
    monkeypatch.setattr(backup_spools, "printer_manager", manager)
    monkeypatch.setattr("backend.app.services.printer_manager.printer_manager", manager)
    monkeypatch.setattr(backup_spools, "CONFIRM_SECONDS", 0.01)
    monkeypatch.setattr(backup_spools, "_POLL_SECONDS", 0)
    return printer


async def _lend(ctx, plan, status="printing"):  # noqa: F811
    item_id = await _add_item(ctx, printer_id=1)
    async with ctx.session_maker() as db:
        item = await db.get(PrintQueueItem, item_id)
        item.backup_plan, item.status = plan, status
        await db.commit()
        await backup_spools.prepare(db, item, [0])
    return item_id


async def _restore(ctx):  # noqa: F811
    async with ctx.session_maker() as db:
        return await backup_spools.restore_finished(db)


async def _borrow(ctx):  # noqa: F811
    async with ctx.session_maker() as db:
        return (await db.get(Printer, 1)).backup_borrow


async def test_slots_are_lent_and_given_back(ctx, fake):  # noqa: F811
    item_id = await _lend(ctx, {"mode": "slots", "slots": {"0": [1]}})
    assert fake.trays[1]["tray_color"] == "FF0000FF"
    assert fake.trays[2]["tray_color"] == "0000FFFF"
    assert fake.state.ams_filament_backup is True

    # Nothing is given back while the job prints, or before the printer reports it.
    assert await _restore(ctx) == set()
    assert fake.trays[1]["tray_color"] == "FF0000FF"

    await _set(ctx, PrintQueueItem, item_id, status="completed")
    fake.state.state = "RUNNING"
    await _restore(ctx)
    assert fake.trays[1]["tray_color"] == "FF0000FF"
    fake.state.state = "FINISH"
    assert await _restore(ctx) == set()
    assert fake.trays[1]["tray_color"] == "00FF00FF"
    assert fake.state.ams_filament_backup is False
    assert await _borrow(ctx) is None


async def test_flow_profile_and_colours_travel_with_the_settings(ctx, fake):  # noqa: F811
    fake.trays[0]["cali_idx"] = 3
    fake.trays[1].update(cali_idx=7, cols=["00FF00FF", "0000FFFF"], ctype=1)
    fake.trays[2]["cali_idx"] = -1
    fake._report()
    fake.state.kprofiles = [SimpleNamespace(slot_id=7, nozzle_diameter="0.4", filament_id="P1234567")]
    item_id = await _lend(ctx, {"mode": "material"})
    assert [fake.trays[t]["cali_idx"] for t in (0, 1, 2)] == [3, 3, 3]
    await _set(ctx, PrintQueueItem, item_id, status="completed")
    await _restore(ctx)
    assert [fake.trays[t]["cali_idx"] for t in (0, 1, 2)] == [3, 7, -1]
    assert (fake.trays[1]["cols"], fake.trays[1]["ctype"]) == (["00FF00FF", "0000FFFF"], 1)
    # The profile is named by the filament it was calibrated under.
    assert "P1234567" in fake.k_filaments


async def test_a_restore_that_does_not_land_is_kept_and_retried(ctx, fake):  # noqa: F811
    item_id = await _lend(ctx, {"mode": "material"})
    await _set(ctx, PrintQueueItem, item_id, status="failed")
    fake.deaf = True
    assert await _restore(ctx) == {1}
    fake.deaf = False
    assert await _restore(ctx) == set()
    assert [fake.trays[t]["tray_color"] for t in (1, 2)] == ["00FF00FF", "0000FFFF"]


async def test_an_offline_printer_keeps_its_loan(ctx, fake):  # noqa: F811
    item_id = await _lend(ctx, {"mode": "material"})
    await _set(ctx, PrintQueueItem, item_id, status="completed")
    fake.state.connected = False
    assert await _restore(ctx) == {1}
    assert await _borrow(ctx)


async def test_a_slot_changed_or_emptied_since_is_left_alone(ctx, fake):  # noqa: F811
    item_id = await _lend(ctx, {"mode": "material"})
    await _set(ctx, PrintQueueItem, item_id, status="completed")
    fake.trays[1] = _tray(type_="PETG", color="ABCDEFFF")
    fake.trays[2] = {"tray_type": "", "tray_color": ""}
    fake._report()
    assert await _restore(ctx) == set()
    assert fake.trays[1]["tray_color"] == "ABCDEFFF"
    assert fake.trays[2]["tray_type"] == ""


async def test_pause_mode_turns_backup_off_for_the_print_only(ctx, fake):  # noqa: F811
    fake.state.ams_filament_backup = True
    item_id = await _lend(ctx, {"mode": "pause"})
    assert fake.state.ams_filament_backup is False
    await _set(ctx, PrintQueueItem, item_id, status="completed")
    await _restore(ctx)
    assert fake.state.ams_filament_backup is True


async def test_a_job_being_sent_keeps_its_loan(ctx, fake):  # noqa: F811
    from datetime import datetime

    item_id = await _lend(ctx, {"mode": "material"}, status="pending")
    await _set(ctx, PrintQueueItem, item_id, dispatching_at=datetime(2026, 1, 1))
    await _restore(ctx)
    assert await _borrow(ctx)
    await _set(ctx, PrintQueueItem, item_id, dispatching_at=None)
    await _restore(ctx)
    assert await _borrow(ctx) is None


async def test_no_job_goes_out_while_a_loan_is_open(ctx):  # noqa: F811
    item_id = await _add_item(ctx, printer_id=1)
    scheduler = PrintScheduler()
    scheduler._backup_restore_pending = {1}
    launched = await _run(ctx, scheduler)
    assert str(item_id) not in str(launched.call_args)


def test_printer_reported_backup_groups(client):
    client.state.raw_data = {"ams": [{"id": "0", "tray": []}, {"id": "128", "tray": []}]}
    client._parse_backup_groups([{"id": 0, "filam_bak": [6]}, {"id": 1, "filam_bak": [(1 << 16) | 8, 1]}])
    assert client.state.filament_backup_groups == [[1, 2], [3, 128]]
    client._parse_backup_groups([{"id": 0, "filam_bak": []}])
    assert client.state.filament_backup_groups == []
    client._parse_backup_groups([{"id": 0}])
    assert client.state.filament_backup_groups == []
