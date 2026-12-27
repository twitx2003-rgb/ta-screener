"""The companies' logos for the owner's app (owner, 2026-12-27: "a picture for every stock").

Finnhub's company profile names a logo's address. Each is drawn once as the same small round-safe
tile and kept on the branch `app` of the PRIVATE state repository, for the owner alone; a logo is its
company's trademark and never enters this repository:

    logos/<hash>.png     128 x 128
    logos.json           {ticker: hash}, "" for a stock Finnhub has no logo of

A run asks about `most` new stocks, the ones the owner sees first, so a few nights cover them all.
A stock without a logo keeps its letter in the app and is asked about again on the month's first day.
"""
from __future__ import annotations

import hashlib
import http.client
import io
import json
import logging
import math
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable
from datetime import date
from typing import Any, Callable

from ..errors import ProviderError, ScreenerError
from ..tv.data import RateLimited

log = logging.getLogger(__name__)

SIZE = 128
FILL = 0.92                    # the mark's diagonal, of the tile's width: a circle cuts nothing off
BYTES_MAX = 3 * 1024 * 1024
PIXELS_MAX = 20_000_000
BATCH = 100                    # saved every so many: the first ones do not wait for the last
WHITE, DARK = (255, 255, 255), (15, 15, 15)


def _get(url: str) -> bytes:
    if not url.startswith("https://"):
        raise ProviderError("a logo's address is not https")
    url = urllib.parse.quote(url, safe=":/?&=%#+,;@~!$'()*[]")       # some hold a space or a letter beyond ASCII
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(request, timeout=20) as answer:
            raw = answer.read(BYTES_MAX + 1)
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
        raise ProviderError(f"a logo did not come ({type(exc).__name__})") from None
    if len(raw) > BYTES_MAX:
        raise ProviderError("a logo is too large")
    return raw


def tile(raw: bytes) -> bytes | None:
    """A logo of any shape as a square tile: its own background to the edges (white behind a
    transparent one, dark behind a white mark), the mark inside the circle the app cuts. None
    when there is nothing to see."""
    from PIL import Image, ImageChops

    if b"<svg" in raw[:4000].lower():
        import resvg_py

        raw = bytes(resvg_py.svg_to_bytes(svg_string=raw.decode("utf-8", "replace"), width=4 * SIZE))
    picture = Image.open(io.BytesIO(raw))
    if picture.width * picture.height > PIXELS_MAX:
        return None
    picture = picture.convert("RGBA")
    w, h = picture.size
    corners = [picture.getpixel(at) for at in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1))]
    if min(c[3] for c in corners) < 250:
        alpha = picture.getchannel("A")
        if alpha.getbbox() is None:
            return None
        light = picture.convert("RGB").convert("L").histogram(alpha.point(lambda a: 255 if a > 128 else 0))
        seen = sum(light)
        back = DARK if seen and sum(light[225:]) / seen > 0.9 else WHITE
    elif all(max(abs(a - b) for a, b in zip(corners[0], c)) <= 14 for c in corners):
        back = corners[0][:3]
    else:                                      # a picture to its edges: as it is
        side = min(w, h)
        left, top = (w - side) // 2, (h - side) // 2
        return _png(picture.convert("RGB").crop((left, top, left + side, top + side)).resize((SIZE, SIZE), Image.LANCZOS))
    flat = Image.new("RGB", (w, h), back)
    flat.paste(picture, (0, 0), picture)
    box = ImageChops.difference(flat, Image.new("RGB", (w, h), back)).convert("L").point(lambda x: 255 if x > 12 else 0).getbbox()
    if box is None:
        return None
    mark = flat.crop(box)
    scale = SIZE * FILL / math.hypot(*mark.size)
    mark = mark.resize((max(1, round(mark.width * scale)), max(1, round(mark.height * scale))), Image.LANCZOS)
    out = Image.new("RGB", (SIZE, SIZE), back)
    out.paste(mark, ((SIZE - mark.width) // 2, (SIZE - mark.height) // 2))
    return _png(out)


def _png(picture) -> bytes:
    out = io.BytesIO()
    picture.quantize(128).save(out, "PNG", optimize=True)
    return out.getvalue()


def refresh(branch: Any, tickers: Iterable[str], address: Callable[[str], str], *, most: int, today: date,
            get: Callable[[str], bytes] = _get) -> dict[str, int]:
    """Ask about up to `most` of `tickers` (the first ones first) that are not known. `address`:
    a ticker's logo, "" without one. Counts only: the owner's own stocks are among them."""
    known = branch.read("logos.json", branch.head()) or {}
    due = [t for t in dict.fromkeys(tickers) if t not in known or (today.day == 1 and not known[t])][:most]
    done = {"known": len(known), "asked": 0, "new": 0, "none": 0, "failed": 0}
    found: dict[str, str] = {}
    files: dict[str, bytes] = {}

    def save() -> None:
        if found:
            new = dict(found)
            branch.write(dict(files), lambda head: {"logos.json": json.dumps(
                {**(branch.read("logos.json", head) or {}), **new}, sort_keys=True, separators=(",", ":")).encode()})
            found.clear()
            files.clear()

    for ticker in due:
        done["asked"] += 1
        try:
            url = address(ticker)
            picture = tile(get(url)) if url else None
        except RateLimited:
            break                              # the rest another night
        except (ScreenerError, OSError, ValueError, SyntaxError) as exc:       # Pillow raises the last three
            log.info("no logo: %s", type(exc).__name__)
            done["failed"] += 1
            continue
        if picture is None:
            found[ticker] = ""
            done["none"] += 1
        else:
            found[ticker] = hashlib.sha256(picture).hexdigest()[:16]
            files[f"logos/{found[ticker]}.png"] = picture
            done["new"] += 1
        if len(found) >= BATCH:
            save()
    save()
    return done
