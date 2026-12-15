"""Art images: checking and cleaning uploads, and choosing which one shows now.

No image library is used. A JPEG or PNG is read just far enough to check it is one, learn its
size and drop everything that is not picture data (camera model, GPS position, comments, thumbnails),
so what is stored and sent to the TV carries no metadata."""
import random
import struct
import zlib
from datetime import datetime

MAX_UPLOAD = 12 * 1024 * 1024      # bytes accepted per image
MAX_SIDE = 8192                    # pixels, either way
MAX_PIXELS = 40_000_000
MIN_SIDE = 64

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PNG_KEEP = {b"IHDR", b"PLTE", b"tRNS", b"IDAT", b"IEND"}   # the rest (text, time, gamma, profiles) is dropped


class BadImage(ValueError):
    pass


def _check_size(width: int, height: int) -> None:
    if min(width, height) < MIN_SIDE:
        raise BadImage(f"the image is too small (at least {MIN_SIDE} pixels each way)")
    if max(width, height) > MAX_SIDE or width * height > MAX_PIXELS:
        raise BadImage("the image is too large (at most 8192 pixels a side, 40 megapixels)")


def clean_jpeg(data: bytes) -> tuple[bytes, int, int]:
    if data[:2] != b"\xff\xd8":
        raise BadImage("not a JPEG file")
    out = bytearray(b"\xff\xd8")
    pos, size, dims = 2, len(data), None
    while pos < size:
        if data[pos] != 0xFF:
            raise BadImage("damaged JPEG")
        while pos < size and data[pos] == 0xFF:      # fill bytes
            pos += 1
        if pos >= size:
            break
        marker = data[pos]
        pos += 1
        if marker == 0xD9:                            # end of image
            if dims is None:
                raise BadImage("damaged JPEG")
            out += b"\xff\xd9"
            _check_size(*dims)
            return bytes(out), dims[0], dims[1]
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:  # markers without a length
            out += bytes([0xFF, marker])
            continue
        if pos + 2 > size:
            raise BadImage("damaged JPEG")
        length = struct.unpack(">H", data[pos:pos + 2])[0]
        if length < 2 or pos + length > size:
            raise BadImage("damaged JPEG")
        body = data[pos:pos + length]
        pos += length
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            if length < 8:
                raise BadImage("damaged JPEG")
            height, width = struct.unpack(">HH", body[3:7])
            dims = (width, height)
        drop = (0xE0 <= marker <= 0xEF and marker != 0xEE) or marker == 0xFE   # APPn (Adobe APP14 kept: colours), comments
        if not drop:
            out += bytes([0xFF, marker]) + body
        if marker == 0xDA:                            # scan: entropy-coded data up to the next real marker
            if dims is None:
                raise BadImage("damaged JPEG")
            start = pos
            while pos + 1 < size:
                if data[pos] == 0xFF and data[pos + 1] not in (0x00, 0xFF) and not 0xD0 <= data[pos + 1] <= 0xD7:
                    break
                pos += 1
            out += data[start:pos]
    raise BadImage("damaged JPEG")


def clean_png(data: bytes) -> tuple[bytes, int, int]:
    if data[:8] != PNG_SIGNATURE:
        raise BadImage("not a PNG file")
    out = bytearray(PNG_SIGNATURE)
    pos, dims, seen_idat, ended = 8, None, False, False
    while pos + 12 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        kind = data[pos + 4:pos + 8]
        end = pos + 12 + length
        if end > len(data):
            raise BadImage("damaged PNG")
        chunk = data[pos:end]
        if zlib.crc32(data[pos + 4:end - 4]) != struct.unpack(">I", data[end - 4:end])[0]:
            raise BadImage("damaged PNG")
        if pos == 8:
            if kind != b"IHDR" or length != 13:
                raise BadImage("damaged PNG")
            dims = struct.unpack(">II", data[pos + 8:pos + 16])
            _check_size(*dims)
        if kind in PNG_KEEP:
            out += chunk
        seen_idat = seen_idat or kind == b"IDAT"
        pos = end
        if kind == b"IEND":
            ended = True
            break
    if not (dims and seen_idat and ended):
        raise BadImage("damaged PNG")
    return bytes(out), dims[0], dims[1]


def clean_image(data: bytes) -> tuple[str, bytes, int, int]:
    """Returns (content type, cleaned bytes, width, height) or raises BadImage."""
    if len(data) > MAX_UPLOAD:
        raise BadImage("the image is larger than 12 MB")
    if data[:2] == b"\xff\xd8":
        return ("image/jpeg",) + clean_jpeg(data)
    if data[:8] == PNG_SIGNATURE:
        return ("image/png",) + clean_png(data)
    raise BadImage("only JPEG and PNG images are accepted")


# --- which image shows now ----------------------------------------------------
def _cycle_order(ids: list[str], cycle: int, shuffle: bool, previous_last: str | None) -> list[str]:
    if not shuffle or len(ids) < 3:      # with two there is nothing to shuffle; they alternate
        return list(ids)
    order = list(ids)
    random.Random(f"art-{cycle}-{len(ids)}").shuffle(order)
    if order[0] == previous_last:     # never the same picture twice in a row (the swap leaves the last one alone)
        order[0], order[1] = order[1], order[0]
    return order


def current(docs: list[dict], now: datetime, rotation) -> tuple[str | None, datetime | None]:
    """The picture to show now and when that changes, from the stored pictures and the rotation
    settings. With rotation off the first picture in rotation stays (no `until`)."""
    ids = [d["id"] for d in sorted((d for d in docs if d["in_rotation"]), key=lambda d: (d["created_at"], d["id"]))]
    if not ids:
        return None, None
    if not rotation.enabled:
        return ids[0], None
    return pick(ids, now, rotation.interval_minutes, rotation.order == "shuffle")


def pick(ids: list[str], now: datetime, interval_minutes: int, shuffle: bool) -> tuple[str | None, datetime | None]:
    """The image for this moment and when it changes. `ids` are the images in rotation, in a
    stable order. The choice depends only on the clock, so a restart or a second look gives the
    same answer; shuffling reshuffles after every full round."""
    if not ids:
        return None, None
    step = interval_minutes * 60
    slot = int(now.timestamp()) // step
    n = len(ids)
    cycle, index = divmod(slot, n)
    previous = _cycle_order(ids, cycle - 1, shuffle, None)[-1] if shuffle and cycle > 0 else None
    order = _cycle_order(ids, cycle, shuffle, previous)
    until = datetime.fromtimestamp((slot + 1) * step, now.tzinfo)
    return order[index], until
