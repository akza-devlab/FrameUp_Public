import struct
import zlib
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app import art
from test_api import client, h  # noqa: F401  (the fixture)

TZ = ZoneInfo("Europe/Vienna")


def png(width=100, height=80, extra=()):
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    raw = b"".join(b"\x00" + b"\x80\x80\x80" * width for _ in range(height))
    out = art.PNG_SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    for kind, body in extra:
        out += chunk(kind, body)
    return out + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def jpeg(width=100, height=80, secret=b"GPS 48.2N 16.3E Canon EOS"):
    def seg(marker, body):
        return bytes([0xFF, marker]) + struct.pack(">H", len(body) + 2) + body
    return (b"\xff\xd8" + seg(0xE1, b"Exif\x00\x00" + secret) + seg(0xFE, b"comment " + secret)
            + seg(0xC0, b"\x08" + struct.pack(">HH", height, width) + b"\x01\x01\x11\x00")
            + seg(0xDA, b"\x01\x01\x00\x00\x3f\x00") + b"\x12\x34\xff\x00\x56" + b"\xff\xd9")


def upload(client, data, name="x", role="admin"):
    return client.post("/v1/art", params={"name": name}, content=data, headers=h(role))


def test_png_metadata_is_dropped():
    data = png(extra=[(b"tEXt", b"Author\x00Sam"), (b"eXIf", b"GPS secret")])
    assert b"Sam" in data
    ctype, clean, w, hgt = art.clean_image(data)
    assert (ctype, w, hgt) == ("image/png", 100, 80)
    assert b"Sam" not in clean and b"GPS" not in clean and b"IDAT" in clean


def test_jpeg_metadata_is_dropped():
    ctype, clean, w, hgt = art.clean_image(jpeg())
    assert (ctype, w, hgt) == ("image/jpeg", 100, 80)
    assert b"GPS" not in clean and b"Canon" not in clean and b"Exif" not in clean
    assert b"\x12\x34\xff\x00\x56" in clean and clean.endswith(b"\xff\xd9")


@pytest.mark.parametrize("data", [b"", b"GIF89a....", b"<svg/>", jpeg()[:-2], jpeg()[:30], png()[:-8],
                                  png(10, 10), png(9000, 80), b"\xff\xd8\xff"])
def test_bad_images_are_refused(data):
    with pytest.raises(art.BadImage):
        art.clean_image(data)


def test_png_with_wrong_crc_is_refused():
    data = bytearray(png())
    data[20] ^= 0xFF
    with pytest.raises(art.BadImage):
        art.clean_image(bytes(data))


def test_upload_list_delete(client):
    r = upload(client, png(extra=[(b"tEXt", b"Author\x00Sam")]), "Sunset")
    assert r.status_code == 201
    item = r.json()
    assert item["name"] == "Sunset" and item["in_rotation"] and (item["width"], item["height"]) == (100, 80)
    stored = next(client.main._art_dir().glob(f"{item['id']}.*")).read_bytes()
    assert b"Sam" not in stored and len(stored) == item["bytes"]
    assert [a["id"] for a in client.get("/v1/art", headers=h("admin")).json()] == [item["id"]]
    assert client.patch(f"/v1/art/{item['id']}", headers=h("admin"), json={"in_rotation": False}).json()["in_rotation"] is False
    assert client.delete(f"/v1/art/{item['id']}", headers=h("admin")).status_code == 204
    assert client.get("/v1/art", headers=h("admin")).json() == []
    assert not list(client.main._art_dir().glob(f"{item['id']}.*"))
    assert client.delete(f"/v1/art/{item['id']}", headers=h("admin")).status_code == 404


def test_upload_rejects_non_images_and_oversize(client):
    assert upload(client, b"just text").status_code == 422
    assert upload(client, b"\xff\xd8" + b"0" * (13 * 1024 * 1024)).status_code == 413
    assert client.get("/v1/art", headers=h("admin")).json() == []


def test_only_admin_manages_art(client):
    item = upload(client, jpeg()).json()
    for role in ("tv", "agent", "controller"):
        assert upload(client, jpeg(), role=role).status_code == 403
        assert client.get("/v1/art", headers=h(role)).status_code == 403
        assert client.delete(f"/v1/art/{item['id']}", headers=h(role)).status_code == 403
        assert client.patch(f"/v1/art/{item['id']}", headers=h(role), json={"in_rotation": False}).status_code == 403
    assert client.post("/v1/art", content=png()).status_code == 401
    assert len(client.get("/v1/art", headers=h("admin")).json()) == 1


def test_controller_reads_current_and_file_only(client):
    assert client.get("/v1/art/current", headers=h("controller")).json() == {"id": None}
    item = upload(client, jpeg()).json()
    cur = client.get("/v1/art/current", headers=h("controller")).json()
    assert cur["id"] == item["id"] and cur["sha256"] == item["sha256"] and cur["until"]
    f = client.get(cur["file"], headers=h("controller"))
    assert f.status_code == 200 and f.headers["content-type"] == "image/jpeg" and b"Canon" not in f.content
    for role in ("tv", "agent"):
        assert client.get("/v1/art/current", headers=h(role)).status_code == 403
    assert client.get(cur["file"], headers=h("agent")).status_code == 403
    assert client.get(cur["file"], headers=h("tv")).status_code == 200    # the dashboard shows it
    assert client.get("/v1/art/nope/file", headers=h("controller")).status_code == 404


def test_rotation_flag_and_switch(client):
    a = upload(client, jpeg()).json()
    b = upload(client, png()).json()
    client.patch(f"/v1/art/{a['id']}", headers=h("admin"), json={"in_rotation": False})
    assert client.get("/v1/art/current", headers=h("controller")).json()["id"] == b["id"]
    client.patch(f"/v1/art/{b['id']}", headers=h("admin"), json={"in_rotation": False})
    assert client.get("/v1/art/current", headers=h("controller")).json() == {"id": None}
    client.patch(f"/v1/art/{b['id']}", headers=h("admin"), json={"in_rotation": True})
    s = client.get("/v1/settings", headers=h("admin")).json()
    assert s["art"] == {"enabled": True, "interval_minutes": 60, "order": "in_turn", "show_in": "app", "mat": "white"}
    s["art"]["enabled"] = False
    client.put("/v1/settings", headers=h("admin"), json=s)
    assert client.get("/v1/art/current", headers=h("controller")).json() == {"id": None}
    s["art"]["interval_minutes"] = 0
    assert client.put("/v1/settings", headers=h("admin"), json=s).status_code == 422


def test_the_feed_names_the_picture_when_the_app_shows_art(client):
    feed = client.get("/v1/feed", headers=h("tv")).json()
    assert feed["art_display"] == "app" and feed["art"] is None          # nothing uploaded yet
    assert feed["art_mat"] == "white"
    a = upload(client, jpeg()).json()
    feed = client.get("/v1/feed", headers=h("tv")).json()
    assert feed["art"]["id"] == a["id"] and feed["art"]["until"]
    assert client.get(f"/v1/art/{a['id']}/file", headers=h("tv")).status_code == 200
    s = client.get("/v1/settings", headers=h("admin")).json()
    s["art"]["enabled"] = False                                          # rotation off: the picture stays
    client.put("/v1/settings", headers=h("admin"), json=s)
    feed = client.get("/v1/feed", headers=h("tv")).json()
    assert feed["art"] == {"id": a["id"], "until": None}
    s["art"]["show_in"] = "samsung"                                      # Samsung's Art Mode: the app shows none
    client.put("/v1/settings", headers=h("admin"), json=s)
    feed = client.get("/v1/feed", headers=h("tv")).json()
    assert feed["art_display"] == "samsung" and feed["art"] is None
    assert client.get("/v1/schedule", headers=h("controller")).json()["art_display"] == "samsung"
    s["art"]["mat"] = "very_warm"
    assert client.put("/v1/settings", headers=h("admin"), json=s).status_code == 200
    s["art"]["mat"] = "black"
    client.put("/v1/settings", headers=h("admin"), json=s)
    assert client.get("/v1/feed", headers=h("tv")).json()["art_mat"] == "black"
    s["art"]["mat"] = "gold"                                             # only the offered mats
    assert client.put("/v1/settings", headers=h("admin"), json=s).status_code == 422


def test_thumbnails(client):
    a = upload(client, png(200, 120)).json()
    assert not a["has_thumb"]
    assert client.get(f"/v1/art/{a['id']}/thumb", headers=h("admin")).status_code == 404
    assert client.put(f"/v1/art/{a['id']}/thumb", headers=h("admin"), content=png()).status_code == 422   # JPEG only
    assert client.put(f"/v1/art/{a['id']}/thumb", headers=h("admin"), content=jpeg(2000, 1000)).status_code == 422
    assert client.put(f"/v1/art/{a['id']}/thumb", headers=h("tv"), content=jpeg()).status_code == 403
    assert client.put(f"/v1/art/{a['id']}/thumb", headers=h("admin"), content=jpeg() + b"0" * 210_000).status_code == 413
    assert client.put(f"/v1/art/{a['id']}/thumb", headers=h("admin"), content=jpeg()).status_code == 204
    t = client.get(f"/v1/art/{a['id']}/thumb", headers=h("admin"))
    assert t.status_code == 200 and t.headers["content-type"] == "image/jpeg" and b"Canon" not in t.content
    assert client.get("/v1/art", headers=h("admin")).json()[0]["has_thumb"]
    assert client.get(f"/v1/art/{a['id']}/thumb", headers=h("tv")).status_code == 403
    assert client.put("/v1/art/nope/thumb", headers=h("admin"), content=jpeg()).status_code == 404
    client.delete(f"/v1/art/{a['id']}", headers=h("admin"))
    assert not list(client.main._art_dir().glob(f"{a['id']}*"))


IDS = ["a", "b", "c"]


def at(minutes):
    return datetime(2026, 1, 1, 0, 0, tzinfo=TZ) + timedelta(minutes=minutes)


def test_in_turn_follows_the_clock():
    seq = [art.pick(IDS, at(m), 30, False)[0] for m in range(0, 30 * 7, 30)]
    start = IDS.index(seq[0])
    assert seq == [IDS[(start + i) % 3] for i in range(7)]
    assert art.pick(IDS, at(5), 30, False)[0] == art.pick(IDS, at(29), 30, False)[0]   # constant inside a slot
    _, until = art.pick(IDS, at(5), 30, False)
    assert until - at(0) == timedelta(minutes=30) and until.tzinfo is not None


def test_shuffle_shows_each_once_per_round_and_never_repeats():
    ids = ["a", "b", "c", "d"]
    # rounds follow the clock (slot // 4), so start the sample on a round boundary
    first = next(m for m in range(4) if int(at(m * 10).timestamp()) // 600 % 4 == 0)
    seq = [art.pick(ids, at((first + m) * 10), 10, True)[0] for m in range(4 * 40)]
    for r in range(40):
        assert sorted(seq[r * 4:(r + 1) * 4]) == ids
    assert all(x != y for x, y in zip(seq, seq[1:]))
    assert seq == [art.pick(ids, at((first + m) * 10), 10, True)[0] for m in range(4 * 40)]   # same answer when asked again


def test_single_and_empty():
    assert art.pick([], at(0), 10, True) == (None, None)
    assert {art.pick(["only"], at(m), 10, True)[0] for m in range(0, 100, 10)} == {"only"}


def test_failed_file_write_leaves_no_picture_behind(client, monkeypatch):
    from pathlib import Path

    def broken(self, data):
        raise OSError("disk full")
    monkeypatch.setattr(Path, "write_bytes", broken)
    with pytest.raises(OSError):
        upload(client, png())
    monkeypatch.undo()
    assert client.get("/v1/art", headers=h("admin")).json() == []


def _seg(marker, body):
    return bytes([0xFF, marker]) + struct.pack(">H", len(body) + 2) + body


SOF = _seg(0xC0, b"\x08" + struct.pack(">HH", 80, 100) + b"\x01\x01\x11\x00")
SOS = _seg(0xDA, b"\x01\x01\x00\x00\x3f\x00")


def test_jpeg_keeps_adobe_and_restart_markers_but_drops_app_segments():
    data = (b"\xff\xd8" + _seg(0xEE, b"Adobe\x00colour") + _seg(0xE2, b"ICC secret") + SOF + SOS
            + b"\x01\x02\xff\xd0\x03\xff\xff\xd9")
    _, clean, w, h_ = art.clean_image(data)
    assert (w, h_) == (100, 80)
    assert b"Adobe" in clean and b"secret" not in clean
    assert b"\x01\x02\xff\xd0\x03" in clean and clean.endswith(b"\xff\xd9")


def test_jpeg_markers_without_length_are_passed_through():
    data = b"\xff\xd8\xff\x01" + SOF + SOS + b"\x01\xff\xd9"
    _, clean, _, _ = art.clean_image(data)
    assert clean.startswith(b"\xff\xd8\xff\x01")


@pytest.mark.parametrize("data", [
    b"\xff\xd8\xff\xd9",                                   # ends before any frame header
    b"\xff\xd8\x00\x01",                                   # not a marker
    b"\xff\xd8\xff\xe0",                                   # marker cut off before its length
    b"\xff\xd8\xff\xe0\x00\x01x",                          # impossible length
    b"\xff\xd8\xff\xe0\x00\xff" + b"x" * 5,                # length past the end
    b"\xff\xd8" + _seg(0xC0, b"\x08\x00") + b"\xff\xd9",   # frame header too short
    b"\xff\xd8" + SOS + b"\xff\xd9",                       # scan before frame header
    b"\xff\xd8" + SOF + SOS + b"\x01\x02",                 # never ends
])
def test_damaged_jpegs_are_refused(data):
    with pytest.raises(art.BadImage):
        art.clean_jpeg(data)


def test_png_header_and_structure_errors():
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    sig = art.PNG_SIGNATURE
    idat, iend = chunk(b"IDAT", zlib.compress(b"x")), chunk(b"IEND", b"")
    for data in (sig + chunk(b"IDAT", b"x") + iend,                 # no IHDR first
                 sig + chunk(b"IHDR", b"\x00" * 12) + idat + iend,  # IHDR wrong length
                 png()[:-12] + chunk(b"tEXt", b"x"),                # never ends
                 sig + png(100, 80)[8:33] + iend):                  # no pixel data
        with pytest.raises(art.BadImage):
            art.clean_png(data)
    with pytest.raises(art.BadImage):
        art.clean_png(b"not a png at all")
    with pytest.raises(art.BadImage):
        art.clean_jpeg(b"not a jpeg")


def test_oversize_and_pixel_limits():
    with pytest.raises(art.BadImage):
        art.clean_image(b"\xff\xd8" + b"0" * (art.MAX_UPLOAD + 1))
    with pytest.raises(art.BadImage):
        art._check_size(8000, 8000)    # under the side limit, over 40 megapixels
    art._check_size(art.MIN_SIDE, art.MIN_SIDE)
