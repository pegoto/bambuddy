"""The objects on a sliced plate and its pictures, for skipping some from the start (#3670)."""

import zipfile
from pathlib import Path

from backend.app.services.archive import extract_printable_objects_from_archive

# How the slicer names the pictures of a plate.
_VIEWS = {"plate": "Metadata/plate_{}.png", "top": "Metadata/top_{}.png", "pick": "Metadata/pick_{}.png"}


def plate_view(file_path: Path, plate_index: int, view: str) -> bytes | None:
    """One picture of a plate; "pick" has an object's id as its colour."""
    try:
        with zipfile.ZipFile(file_path, "r") as zf:
            return zf.read(_VIEWS[view].format(plate_index))
    except (KeyError, OSError, zipfile.BadZipFile):
        return None


def plate_objects(file_path: Path, plate_index: int) -> dict:
    objects, _bbox = extract_printable_objects_from_archive(file_path, plate_index)
    try:
        with zipfile.ZipFile(file_path, "r") as zf:
            names = set(zf.namelist())
    except (OSError, zipfile.BadZipFile):
        names = set()
    return {
        "objects": [{"id": oid, "name": entry["name"]} for oid, entry in objects.items()],
        "has_top": _VIEWS["top"].format(plate_index) in names,
        "has_pick": _VIEWS["pick"].format(plate_index) in names,
    }
