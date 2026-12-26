"""API of capabilities (#1306), start skips (#3670), backup plans (#4095), filament demand (#1497)."""

import zipfile

import pytest

from backend.app.models.library import LibraryFile
from backend.app.models.spool import Spool

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


@pytest.fixture
async def job_file(db_session, tmp_path):
    path = tmp_path / "parts.gcode.3mf"
    plates = "".join(
        f"""<plate><metadata key="index" value="{i}"/>
        <object identify_id="{i}1" name="A" skipped="false"/><object identify_id="{i}2" name="B" skipped="false"/>
        <filament id="1" type="PLA" color="#FF0000" used_g="120" tray_info_idx="GFA00"/></plate>"""
        for i in (1, 2)
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("Metadata/slice_info.config", f"<config>{plates}</config>")
        for i in (1, 2):
            zf.writestr(f"Metadata/plate_{i}.gcode", "; sliced\n")
    row = LibraryFile(
        filename=path.name,
        file_path=str(path),
        file_size=1,
        file_type="gcode.3mf",
        file_metadata={"sliced_for_model": "X1C"},
    )
    db_session.add(row)
    await db_session.commit()
    await db_session.refresh(row)
    return row


async def _queue(client, job_file, printer, **more):
    return await client.post(
        "/api/v1/queue/", json={"library_file_id": job_file.id, "printer_id": printer.id, "plate_id": 1, **more}
    )


async def test_options_round_trip_and_follow_edits(async_client, job_file, printer_factory):
    first, second = await printer_factory(model="X1C"), await printer_factory(model="X1C")
    plan = {"mode": "slots", "slots": {"0": [1]}}
    made = await _queue(
        async_client, job_file, first, skip_objects=[11], backup_plan=plan, required_capabilities=[" Enclosure "]
    )
    assert made.status_code == 200, made.text
    job = made.json()
    assert (job["skip_objects"], job["backup_plan"], job["required_capabilities"]) == ([11], plan, ["Enclosure"])

    url = "/api/v1/queue/" + str(job["id"])
    moved = (await async_client.patch(url, json={"plate_id": 2})).json()
    assert moved["skip_objects"] is None  # those ids were plate 1's
    assert moved["backup_plan"] == plan
    moved = (await async_client.patch(url, json={"printer_id": second.id})).json()
    assert moved["backup_plan"] is None
    assert moved["required_capabilities"] == ["Enclosure"]
    assert (await async_client.patch(url, json={"skip_objects": [22]})).json()["skip_objects"] == [22]


@pytest.mark.parametrize(
    "bad",
    [
        {"skip_objects": [99]},
        {"skip_objects": [11, 12]},
        {"skip_objects": [21]},
        {"backup_plan": {"mode": "slots", "slots": {"0": [0]}}},
        {"backup_plan": {"mode": "x"}},
        {"required_capabilities": ["x" * 41]},
    ],
)
async def test_bad_options_are_refused(async_client, job_file, printer_factory, bad):
    assert (await _queue(async_client, job_file, await printer_factory(model="X1C"), **bad)).status_code == 400


async def test_capabilities_are_saved_on_the_printer(async_client, printer_factory):
    printer = await printer_factory()
    saved = await async_client.put(
        f"/api/v1/printers/{printer.id}/capabilities", json={"capabilities": ["A", "a", "B"]}
    )
    assert saved.json()["capabilities"] == ["A", "B"]
    listed = (await async_client.get("/api/v1/printers/")).json()
    assert [p["capabilities"] for p in listed if p["id"] == printer.id] == [["A", "B"]]
    cleared = await async_client.put(f"/api/v1/printers/{printer.id}/capabilities", json={"capabilities": []})
    assert cleared.json()["capabilities"] is None
    assert (await async_client.put("/api/v1/printers/9999/capabilities", json={"capabilities": []})).status_code == 404


async def test_filament_demand(async_client, db_session, job_file, printer_factory):
    printer = await printer_factory(model="X1C")
    url = "/api/v1/queue/filament-demand"
    assert (await async_client.get(url)).json() == []
    for _ in range(2):
        assert (await _queue(async_client, job_file, printer)).status_code == 200
    [line] = (await async_client.get(url)).json()
    assert (line["needed_grams"], line["jobs"], line["have_grams"], line["short_grams"]) == (240, 2, 0, 240)
    assert line["match"] is None

    db_session.add(Spool(material="PLA", rgba="FF0000FF", label_weight=1000, weight_used=900, slicer_filament="GFA01"))
    await db_session.commit()
    [line] = (await async_client.get(url)).json()
    assert (line["match"], line["have_grams"], line["short_grams"]) == ("color", 100, 140)

    db_session.add(Spool(material="PLA", rgba="FF0000FF", label_weight=1000, weight_used=0, slicer_filament="GFA00"))
    await db_session.commit()
    [line] = (await async_client.get(url)).json()
    assert (line["match"], line["have_grams"], line["short_grams"], line["spools"]) == ("exact", 1000, 0, 1)


async def test_plate_objects_and_pictures(async_client, job_file):
    base = f"/api/v1/library/files/{job_file.id}"
    with zipfile.ZipFile(job_file.file_path, "a") as zf:
        zf.writestr("Metadata/pick_1.png", b"PICK")
        zf.writestr("Metadata/plate_1.png", b"PLATE")
    body = (await async_client.get(f"{base}/plate-objects/1")).json()
    assert body == {
        "objects": [{"id": 11, "name": "A"}, {"id": 12, "name": "B"}],
        "has_top": False,
        "has_pick": True,
    }
    assert (await async_client.get(f"{base}/plate-thumbnail/1")).content == b"PLATE"
    assert (await async_client.get(f"{base}/plate-thumbnail/1?view=pick")).content == b"PICK"
    assert (await async_client.get(f"{base}/plate-thumbnail/1?view=top")).status_code == 404
    assert (await async_client.get(f"{base}/plate-thumbnail/1?view=../x")).status_code == 422


async def test_h264_is_refused_where_there_is_none(async_client, printer_factory):
    a1 = await printer_factory(model="A1 Mini")
    assert (await async_client.get(f"/api/v1/printers/{a1.id}/camera/h264")).status_code == 404
    h2d = await printer_factory(model="H2D", external_camera_enabled=False)
    await async_client.put("/api/v1/settings/", json={"camera_h264": False})
    assert (await async_client.get(f"/api/v1/printers/{h2d.id}/camera/h264")).status_code == 404
