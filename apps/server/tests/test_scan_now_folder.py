"""Scan now, for one folder: the REST side of scanning a folder by itself.

The button posts with no body and scans the whole library, as it always
did. A body naming a folder queues a scan of that folder and what is under
it. A folder that is not there, or a share that is down, is refused there
and then, while the person asking can still be told.
"""

import shutil
from pathlib import Path

from fastapi.testclient import TestClient
from test_libraries_api import sign_in_admin


def _library(client: TestClient, tmp_path: Path) -> tuple[str, Path]:
    """A library with two folders of footage, and its initial scan cancelled
    so the queue starts empty."""
    root = tmp_path / "gelco"
    (root / "To Sort").mkdir(parents=True)
    (root / "To Sort" / "MVI_5243.MP4").write_bytes(b"a clip")
    (root / "Coatesville" / "2026").mkdir(parents=True)
    (root / "Coatesville" / "2026" / "a.jpg").write_bytes(b"a photo")
    created = client.post("/api/v1/libraries", json={"name": "GELCO", "root_path": str(root)})
    assert created.status_code == 201, created.text
    lib_id = created.json()["id"]
    assert client.post(f"/api/v1/libraries/{lib_id}/scan/cancel").status_code == 200
    return lib_id, root


def test_scan_now_without_a_body_still_scans_the_whole_library(
    client: TestClient, tmp_path: Path
) -> None:
    """The web app posts with no body. Accepting a folder must not change
    what that does."""
    sign_in_admin(client)
    lib_id, _ = _library(client, tmp_path)

    queued = client.post(f"/api/v1/libraries/{lib_id}/scan")

    assert queued.status_code == 202, queued.text
    assert (queued.json()["status"], queued.json()["folder"]) == ("pending", None)
    for body in (None, {}, {"folder": None}, {"folder": " / "}):
        again = client.post(f"/api/v1/libraries/{lib_id}/scan", json=body)
        assert again.status_code == 409, f"{body!r}: one whole-library scan at a time"


def test_scan_now_with_a_folder_queues_that_folder_as_the_disk_spells_it(
    client: TestClient, tmp_path: Path
) -> None:
    sign_in_admin(client)
    lib_id, _ = _library(client, tmp_path)

    queued = client.post(f"/api/v1/libraries/{lib_id}/scan", json={"folder": "to sort/"})

    assert queued.status_code == 202, queued.text
    assert (queued.json()["status"], queued.json()["folder"]) == ("pending", "To Sort")


def test_a_folder_already_being_scanned_is_not_queued_again(
    client: TestClient, tmp_path: Path
) -> None:
    sign_in_admin(client)
    lib_id, _ = _library(client, tmp_path)
    assert (
        client.post(f"/api/v1/libraries/{lib_id}/scan", json={"folder": "Coatesville"}).status_code
        == 202
    )

    same = client.post(f"/api/v1/libraries/{lib_id}/scan", json={"folder": "coatesville"})
    inside = client.post(f"/api/v1/libraries/{lib_id}/scan", json={"folder": "Coatesville/2026"})

    assert (same.status_code, inside.status_code) == (409, 409)


def test_a_folder_scan_waiting_does_not_block_another_folder_or_the_whole_library(
    client: TestClient, tmp_path: Path
) -> None:
    """Scan now used to refuse whenever any scan of the library was active.
    With folders scanned by themselves that would let a scan of `To Sort`
    stop the whole library being asked for."""
    sign_in_admin(client)
    lib_id, _ = _library(client, tmp_path)
    assert (
        client.post(f"/api/v1/libraries/{lib_id}/scan", json={"folder": "To Sort"}).status_code
        == 202
    )

    other = client.post(f"/api/v1/libraries/{lib_id}/scan", json={"folder": "Coatesville"})
    whole = client.post(f"/api/v1/libraries/{lib_id}/scan")

    assert (other.status_code, whole.status_code) == (202, 202)
    # And the whole library, once queued, takes in any folder asked for next.
    late = client.post(f"/api/v1/libraries/{lib_id}/scan", json={"folder": "Coatesville/2026"})
    assert late.status_code == 409


def test_a_folder_that_is_not_there_is_refused_and_the_folders_there_are_named(
    client: TestClient, tmp_path: Path
) -> None:
    sign_in_admin(client)
    lib_id, _ = _library(client, tmp_path)

    missing = client.post(f"/api/v1/libraries/{lib_id}/scan", json={"folder": "To Srot"})
    outside = client.post(f"/api/v1/libraries/{lib_id}/scan", json={"folder": "../elsewhere"})

    assert missing.status_code == 404
    assert missing.json()["error"]["message"] == (
        "No folder 'To Srot' in the library's top folder. Folders there: Coatesville, To Sort."
    )
    assert outside.status_code == 404
    assert client.get(f"/api/v1/libraries/{lib_id}/scan").json()["status"] == "cancelled", (
        "nothing was queued"
    )


def test_a_folder_on_a_share_that_is_down_is_refused(client: TestClient, tmp_path: Path) -> None:
    sign_in_admin(client)
    lib_id, root = _library(client, tmp_path)
    shutil.rmtree(root)

    down = client.post(f"/api/v1/libraries/{lib_id}/scan", json={"folder": "To Sort"})

    assert down.status_code == 409
    assert down.json()["error"]["message"] == (
        "Library folder is not reachable. A folder cannot be scanned until it is back."
    )
    assert client.get(f"/api/v1/libraries/{lib_id}/scan").json()["status"] == "cancelled"


def test_two_scans_waiting_can_still_be_cancelled_one_at_a_time(
    client: TestClient, tmp_path: Path
) -> None:
    """Pause, resume and cancel looked for the one active scan and failed
    with a server error when there were two."""
    sign_in_admin(client)
    lib_id, _ = _library(client, tmp_path)
    for folder in ("To Sort", "Coatesville"):
        assert (
            client.post(f"/api/v1/libraries/{lib_id}/scan", json={"folder": folder}).status_code
            == 202
        )

    first = client.post(f"/api/v1/libraries/{lib_id}/scan/cancel")
    second = client.post(f"/api/v1/libraries/{lib_id}/scan/cancel")
    none_left = client.post(f"/api/v1/libraries/{lib_id}/scan/cancel")

    assert (first.status_code, second.status_code, none_left.status_code) == (200, 200, 409)
    assert {first.json()["folder"], second.json()["folder"]} == {"To Sort", "Coatesville"}
