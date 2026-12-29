"""The one door a picture comes through before a model or a conversation sees it (H520).

Every path that takes a picture from outside (the chat composer, ``/api/vlm/describe``, the screen
question, Telegram photos and stickers, ``file_read``) hands it to this module, which

* reads the type from the bytes and never from the label or the file name,
* refuses, by name, what is empty, too large, damaged, moving or not a picture, before anything
  is stored or sent,
* applies the turn a camera noted and drops EXIF, XMP and IPTC data (where a camera writes the place),
* hands on one of the four types the vision providers take, and writes any other type it can read
  as PNG,
* fetches an http(s) address itself, through the checked and recorded client, so that an address
  never reaches a model server.

Decoding runs in :data:`_POOL`, never on the event loop and never more than :data:`WORKERS` at a
time, whoever asks. :func:`shrunk` and :func:`is_size_refusal` are the other half: a picture a
provider refused *for its size* is sent once more, smaller; no other refusal is repeated.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import io
import math
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from urllib.parse import unquote, urljoin, urlsplit

WORKERS = 2
_POOL = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="image-decode")

#: What every major vision provider takes, by the decoder's name.
ACCEPTED = {"PNG": "image/png", "JPEG": "image/jpeg", "GIF": "image/gif", "WEBP": "image/webp"}
#: The decoders that may see the bytes of each type found. Nothing else is ever tried: some of the
#: library's other decoders start programs or read formats nobody attaches.
_DECODERS = {**{name: (name,) for name in ACCEPTED}, "JPEG": ("JPEG", "MPO"),
             "BMP": ("BMP",), "TIFF": ("TIFF",), "AVIF": ("AVIF",)}
READABLE = "PNG, JPEG, GIF, WebP, BMP, TIFF or AVIF"
_ORIENTATION = 0x0112
_CAMERA_NOTES = ("exif", "xmp", "photoshop", "iptc")

#: The side a smaller copy is brought to at most after a size refusal.
SMALLER_SIDE = 1568
_SMALLEST_SIDE = 256

#: The shortest side of a region somebody may ask to see on its own.
MIN_REGION_SIDE = 8

MAX_FETCH_HOPS = 5
FETCH_SECONDS = 35


class ImageRefused(ValueError):
    """A picture that is not taken. ``code`` is for programs; the text is one sentence for a person."""

    def __init__(self, code: str, text: str, **facts) -> None:
        super().__init__(text)
        self.code = code
        self.facts = facts


@dataclass(frozen=True)
class Limits:
    """What one path takes. ``fit`` scales a larger picture down; ``max_side`` refuses it.
    ``max_bytes`` is what may come in, and what is handed on unless ``max_out_bytes`` says less."""

    max_bytes: int
    max_pixels: int
    max_side: int | None = None
    fit: int | None = None
    animated: bool = False
    max_out_bytes: int | None = None


@dataclass(frozen=True)
class Region:
    """A part of a picture, in the pixels of the original the way up it is shown."""

    x: int
    y: int
    width: int
    height: int


#: A picture somebody attached to a question: an ordinary 4K screenshot or panorama fits.
ATTACHED = Limits(4 * 1024 * 1024, 16 * 1024 * 1024, max_side=8192)
#: The way to a model: a screenshot of several large screens still fits.
VISION = Limits(20 * 1024 * 1024, 64 * 1024 * 1024)


@dataclass(frozen=True)
class SourceImage:
    """A picture that may be stored and sent, with what it was."""

    data: bytes
    media_type: str
    width: int
    height: int
    original_type: str
    original_width: int
    original_height: int
    changed: bool
    #: The original's width and height the way up it is shown: what a :class:`Region` counts in.
    upright_size: tuple[int, int] | None = None

    @property
    def data_uri(self) -> str:
        return f"data:{self.media_type};base64,{base64.b64encode(self.data).decode('ascii')}"


def _megabytes(size: int) -> str:
    return f"{size / (1024 * 1024):.4g} MiB"


def sniff(raw: bytes) -> str:
    """The decoder name the leading bytes say, ``"SVG"`` or ``"HEIC"``, or ``""``."""
    head = raw[:1024]
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if head.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "GIF"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "WEBP"
    if head.startswith(b"BM"):
        return "BMP"
    if head.startswith((b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")):
        return "TIFF"
    if head[4:8] == b"ftyp":
        if head[8:12] in (b"avif", b"avis"):
            return "AVIF"
        if head[8:12] in (b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1"):
            return "HEIC"
    text = head.removeprefix(b"\xef\xbb\xbf").lstrip().lower()
    if text.startswith(b"<") and b"<svg" in text:
        return "SVG"
    return ""


def _found(raw: bytes) -> str:
    kind = sniff(raw)
    if kind == "SVG":
        raise ImageRefused("image_svg", "an SVG is a drawing, not a picture: attach it in the Nerva app, "
                                        "which draws it first, or export it as PNG")
    if kind == "HEIC":
        raise ImageRefused("image_heic", "a HEIC photo cannot be read here: export it as JPEG")
    if not kind:
        raise ImageRefused("image_type", f"this is not an image Nerva can read ({READABLE})")
    return kind


def _too_many_pixels(limits: Limits, width: int = 0, height: int = 0) -> ImageRefused:
    size = f"{width}x{height} px" if width else "more pixels than can be read"
    side = f" and {limits.max_side} on a side" if limits.max_side else ""
    return ImageRefused("image_dimensions_too_large",
                        f"the image is too large: {size}, at most {limits.max_pixels / 1e6:.0f} million "
                        f"pixels{side}", width=width, height=height, max_pixels=limits.max_pixels)


def _notes(image) -> bool:
    """Does the file carry what a camera or an editor wrote beside the picture?"""
    return any(value and any(word in str(key).lower() for word in _CAMERA_NOTES)
               for key, value in image.info.items())


def _turned(image):
    """The picture the way up its camera noted, and whether that changed it."""
    from PIL import ImageOps

    try:
        if image.getexif().get(_ORIENTATION, 1) in (0, 1):
            return image, False
        return ImageOps.exif_transpose(image), True
    except Exception:  # noqa: BLE001 - notes that cannot be read are dropped, not obeyed
        return image, False


def scaled_size(width: int, height: int, side: int) -> tuple[int, int]:
    """The size of a picture brought within *side*. ``screen_grounding.resized_dims`` repeats it, to
    turn a point a model named into one on the screen."""
    if max(width, height) <= side:
        return width, height
    scale = side / float(max(width, height))
    return max(1, int(width * scale)), max(1, int(height * scale))


def _written(image, kind: str, max_bytes: int, side: int) -> tuple[bytes, int, int]:
    """*image* as *kind* within *side* and *max_bytes*, made smaller until it fits."""
    icc = image.info.get("icc_profile") if image.mode in ("RGB", "RGBA", "L", "P") else None
    for _ in range(8):
        size = scaled_size(*image.size, side)
        picture = image
        if size != image.size:
            if picture.mode in ("P", "1", "PA"):
                picture = picture.convert("RGBA" if kind != "JPEG" else "RGB")
            picture = picture.resize(size)
        options = {"icc_profile": icc} if icc else {}
        if kind in ("JPEG", "WEBP"):
            untouched = kind == "JPEG" and image.format == "JPEG" and picture is image
            options["quality"] = "keep" if untouched else 85 if size != image.size else 95
        out = io.BytesIO()
        picture.save(out, format=kind, **options)
        data = out.getvalue()
        if len(data) <= max_bytes:
            return data, *size
        side = int(max(size) * min(0.9, 0.95 * math.sqrt(max_bytes / len(data))))
        if side < 1:
            break
    raise ImageRefused("image_too_large", f"the image does not fit in {_megabytes(max_bytes)}",
                       max_image_bytes=max_bytes)


def normalize(raw: bytes, limits: Limits = VISION, region: Region | None = None) -> SourceImage:
    """Read *raw* whole and return it as one of the :data:`ACCEPTED` types, or raise
    :class:`ImageRefused`. A picture that already is one, upright and without camera notes, keeps
    its exact bytes. A *region* is cut out before anything is made smaller, and written as PNG: a
    JPEG would blur the small text it was asked for. Heavy: call it through :func:`admit` or
    :func:`admit_now`."""
    raw = bytes(raw)
    if not raw:
        raise ImageRefused("image_empty", "the image is empty")
    if len(raw) > limits.max_bytes:
        raise ImageRefused("image_too_large", f"the image exceeds {_megabytes(limits.max_bytes)}",
                           max_image_bytes=limits.max_bytes)
    found = _found(raw)
    from PIL import Image

    try:
        with Image.open(io.BytesIO(raw), formats=_DECODERS[found]) as image:
            width, height = image.size
            # Only the header has been read: a lying one is stopped before anything is allocated.
            if (width < 1 or height < 1 or width * height > limits.max_pixels
                    or limits.max_side is not None and max(width, height) > limits.max_side):
                raise _too_many_pixels(limits, width, height)
            # A phone's JPEG can carry a second picture for its own use; the first is the photo.
            moving = image.format != "MPO" and bool(getattr(image, "is_animated", False))
            if moving and found == "TIFF":
                raise ImageRefused("image_many_pages", "this TIFF has more than one page: save the page "
                                                       "you mean as PNG")
            if moving and not limits.animated:
                raise ImageRefused("image_animated", "animated images are not supported: save one frame")
            if found == "PNG":
                image.verify()              # its checksums; the file is opened again below
        with Image.open(io.BytesIO(raw), formats=_DECODERS[found]) as image:
            image.load()
            return _handed_on(image, raw, found, moving, limits, region)
    except ImageRefused:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise _too_many_pixels(limits) from None
    except Exception as exc:  # noqa: BLE001 - whatever a decoder says, the picture cannot be used
        raise ImageRefused("image_unreadable", "the image is damaged or incomplete") from exc


def _cut(image, region: Region):
    """*region* of an upright picture, or a refusal that says how large the picture is."""
    width, height = image.size
    if (region.x < 0 or region.y < 0 or min(region.width, region.height) < MIN_REGION_SIDE
            or region.x + region.width > width or region.y + region.height > height):
        raise ImageRefused(
            "region_out_of_bounds",
            f"the region {region.width}x{region.height} px at x={region.x}, y={region.y} does not lie in the image, "
            f"which is {width}x{height} px; a region has at least {MIN_REGION_SIDE} px on a side",
            original_width=width, original_height=height)
    return image.crop((region.x, region.y, region.x + region.width, region.y + region.height))


def _handed_on(image, raw: bytes, found: str, moving: bool, limits: Limits,
               region: Region | None = None) -> SourceImage:
    original = {"original_type": f"image/{found.lower()}", "original_width": image.width,
                "original_height": image.height}
    too_wide = limits.fit is not None and max(image.size) > limits.fit
    if moving:
        if too_wide:
            raise _too_many_pixels(replace(limits, max_side=limits.fit), *image.size)
        return SourceImage(raw, ACCEPTED[found], image.width, image.height, changed=False, **original)
    upright, turned = _turned(image)
    original["upright_size"] = upright.size
    most = limits.max_out_bytes or limits.max_bytes
    # Written again, a GIF stays readable by every provider as PNG, and loses no colour.
    kind = image.format if image.format in ("JPEG", "WEBP") else "JPEG" if image.format == "MPO" else "PNG"
    if region is not None:
        upright, kind = _cut(upright, region), "PNG"
    elif not (turned or too_wide or _notes(image) or image.format not in ACCEPTED or len(raw) > most):
        return SourceImage(raw, ACCEPTED[found], image.width, image.height, changed=False, **original)
    if upright.mode in ("F", "I"):
        raise ImageRefused("image_unreadable", "this file holds measurements, not a picture: export it as PNG")
    if upright.mode == "I;16B":
        upright = upright.convert("I").convert("I;16")      # to RGB, every grey would become white
    if kind == "PNG" and upright.mode not in ("1", "L", "LA", "P", "RGB", "RGBA", "I;16"):
        upright = upright.convert("RGBA" if upright.mode in ("RGBa", "La", "PA") else "RGB")
        upright.info.pop("icc_profile", None)       # it described the colours before the change
    data, width, height = _written(upright, kind, most, limits.fit or max(upright.size))
    return SourceImage(data, ACCEPTED[kind], width, height, changed=True, **original)


async def admit(raw: bytes, limits: Limits = VISION, region: Region | None = None) -> SourceImage:
    """:func:`normalize` off the event loop, at most :data:`WORKERS` at a time."""
    asked = (raw, limits) if region is None else (raw, limits, region)
    return await asyncio.get_running_loop().run_in_executor(_POOL, normalize, *asked)


def admit_now(raw: bytes, limits: Limits = VISION) -> SourceImage:
    """:func:`normalize` for code that already runs in a worker thread, under the same bound."""
    return _POOL.submit(normalize, raw, limits).result()


def from_data_uri(uri: str, limits: Limits = VISION) -> bytes:
    """The bytes of a base64 ``data:`` address. What it says about their type is ignored."""
    header, comma, payload = uri.partition(",")
    if not comma or not header.startswith("data:") or not header.endswith(";base64"):
        raise ImageRefused("image_encoding", "an image must be a base64 data: address")
    if len(payload) > 4 * ((limits.max_bytes + 2) // 3):
        raise ImageRefused("image_too_large", f"the image exceeds {_megabytes(limits.max_bytes)}",
                           max_image_bytes=limits.max_bytes)
    try:
        return base64.b64decode(payload, validate=True)
    except (ValueError, binascii.Error):
        raise ImageRefused("image_encoding", "the image is not valid base64") from None


async def resolve(source, limits: Limits = VISION, *, client_factory=None) -> SourceImage:
    """A picture given as bytes, a ``data:`` address or an http(s) address, ready to hand on.

    A path is never one of them: what a request says can not be used to read a file of this
    computer. A caller that holds a file reads it itself."""
    if isinstance(source, SourceImage):
        return source
    if isinstance(source, (bytes, bytearray, memoryview)):
        return await admit(bytes(source), limits)
    if isinstance(source, str) and source.startswith("data:"):
        return await admit(from_data_uri(source, limits), limits)
    if isinstance(source, str) and urlsplit(source).scheme.lower() in ("http", "https"):
        return await admit(await fetched(source, limits, client_factory), limits)
    raise ImageRefused("image_source", "an image must be sent as a data: address or an http(s) address")


async def fetched(address: str, limits: Limits, client_factory=None) -> bytes:
    """*address* read through the client every plugin uses: each hop is checked against private
    addresses, the owner's refused sites and the emergency stop, dialled at the address that was
    checked, and written in the network record."""
    from .http_client import PluginEgressError, PluginHTTPClient, PluginTimeouts

    client = (client_factory or PluginHTTPClient)(
        "image_source", timeouts=PluginTimeouts(connect=5, read=10, total=30))
    unread = ImageRefused("image_fetch", "the image address could not be read")
    try:
        async with asyncio.timeout(FETCH_SECONDS):
            for _ in range(MAX_FETCH_HOPS):
                async with client.stream("GET", address, follow_redirects=False,
                                         headers={"Accept": "image/*"}) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        address = urljoin(address, response.headers.get("location") or "")
                        continue
                    if response.status_code != 200:
                        raise unread
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk)
                        if len(data) > limits.max_bytes:
                            raise ImageRefused("image_too_large", "the image exceeds "
                                               + _megabytes(limits.max_bytes),
                                               max_image_bytes=limits.max_bytes)
                    return bytes(data)
        raise unread
    except ImageRefused:
        raise
    except PluginEgressError:
        raise ImageRefused("image_address_refused",
                           "Nerva does not read images from this address") from None
    except Exception as exc:  # noqa: BLE001 - a transport failure, without the address or its text
        raise unread from exc
    finally:
        with contextlib.suppress(Exception):
            await client.close()


_NOT_READ = {
    "outside_scope": "this picture is outside the folders Nerva may read (JARVIS_FILE_ROOTS): attach it with "
                     "Attach image",
    "symlink_escape": "this is a link that leads outside the folders Nerva may read: attach the picture itself "
                      "with Attach image",
    "secret_path": "Nerva does not open this place: attach the picture with Attach image",  # nosec B105 - words for the owner
}


def file_named(path: str, limits: Limits, resolve=None) -> tuple[str, bytes]:
    """The name and the bytes of a picture in the owner's file folders. *resolve* is the reach of a
    caller whose files are fewer (a card's workspace, a worktree); it raises ``FileScopeError``."""
    from .file_tools import FileScope, FileScopeError

    missing = ImageRefused("image_not_found", "there is no picture with this name on Nerva's computer")
    try:
        target = (resolve or FileScope.from_env().resolve)(path)
    except FileScopeError as refused:
        raise (ImageRefused(f"image_{refused.reason}", _NOT_READ[refused.reason])
               if refused.reason in _NOT_READ else missing) from None
    except (OSError, RuntimeError, ValueError):
        raise missing from None
    try:
        if not target.is_file():            # never a device or a pipe, which a read could wait on
            raise missing
        with target.open("rb") as stream:
            data = stream.read(limits.max_bytes + 1)
    except OSError:
        raise ImageRefused("image_unreadable", "the picture could not be read") from None
    return target.name, data


async def named(reference: str, limits: Limits = VISION, *, client_factory=None) -> tuple[str, SourceImage]:
    """The picture a person wrote down in a question and then chose to attach: an http(s) address,
    or a file in the folders the file tools may read (H522). Its name and the picture.

    The one place where text opens a file, so only an owner's click may call it."""
    if urlsplit(reference).scheme.lower() in ("http", "https"):
        from .tool_rpc import ToolRPCValidationError
        from .web_tools import _clean_url

        try:
            address = _clean_url(reference)
        except ToolRPCValidationError:
            raise ImageRefused("image_address_refused", "Nerva does not read this address (http or https, no "
                                                        "sign-in in it)") from None
        last = unquote(urlsplit(address).path.rpartition("/")[2])
        return last or "image", await resolve(address, limits, client_factory=client_factory)
    path = unquote(reference[7:]) if reference.lower().startswith("file:///") else reference
    name, data = await asyncio.to_thread(file_named, path, limits)
    return name, await admit(data, limits)


async def resolve_all(sources, limits: Limits = VISION) -> list[SourceImage]:
    """:func:`resolve` for each, in order. The first refusal says which picture it is about."""
    out = []
    for number, source in enumerate(sources, 1):
        try:
            out.append(await resolve(source, limits))
        except ImageRefused as refused:
            if len(sources) > 1:
                raise ImageRefused(refused.code, f"image {number}: {refused}", **refused.facts) from refused
            raise
    return out


# ── after a provider refused a picture for its size ──────────────────────────

#: What a smaller copy is called where the person reads the answer.
SMALLER_NOTICE = ("The model's server refused the images for their size, so it was sent smaller copies. "
                  "Small text in them may be unreadable.")

_SIZE_WORDS = re.compile(
    r"request[ _]entity[ _]too[ _]large|request[ _]too[ _]large|payload[ _]too[ _]large|body[ _]too[ _]large"
    r"|payload size exceeds|image[ _](?:is[ _])?too[ _](?:large|big)"
    r"|image[^\n]{0,160}?(?:exceed|too large|too big|larger than|maximum (?:allowed )?(?:size|dimension))"
    r"|(?:exceed|too large)[^\n]{0,80}?image (?:size|dimension)")
#: "Exceeds" alone may speak of a count, a quota or a time: it counts beside a measure of size only.
_PLAIN_WORDS = re.compile(r"too[ _]?(?:large|big)|payload size exceeds")
_MEASURE = re.compile(r"size|dimension|resolution|pixel|width|height|bytes|\d ?(?:[kmg]i?b|px)\b")
#: How many pictures or tokens there are, a quota, or a picture too small: a smaller copy changes nothing.
_OTHER_WORDS = re.compile(r"token|context length|number of images|too many images|image count|images? per "
                          r"|quota|rate limit|too small|must be (?:at least|larger|greater|bigger)")


def is_size_refusal(status: int | None, text: str = "") -> bool:
    """Did a provider refuse a request because it, or a picture in it, is too large? HTTP 413 says
    so; a 400 or 422 only when its own words do. Nothing else does."""
    if status == 413:
        return True
    if status not in (400, 422):
        return False
    words = str(text or "")[:4096].lower()
    return bool(_SIZE_WORDS.search(words) and (_PLAIN_WORDS.search(words) or _MEASURE.search(words))
                and not _OTHER_WORDS.search(words))


def _shrink(raw: bytes) -> SourceImage | None:
    from PIL import Image

    with Image.open(io.BytesIO(raw), formats=tuple(ACCEPTED) + ("MPO",)) as image:
        image.load()
        width, height = image.size
        side = min(SMALLER_SIDE, max(max(width, height) * 3 // 4, _SMALLEST_SIDE))
        size = scaled_size(width, height, side)
        see_through = "A" in image.getbands() or "transparency" in image.info
        picture = image.convert("RGBA" if see_through else "RGB").resize(size)
    best = None
    for kind in ("PNG",) if see_through else ("JPEG", "PNG"):
        out = io.BytesIO()
        picture.save(out, format=kind, **({"quality": 85} if kind == "JPEG" else {}))
        if best is None or out.tell() < len(best[0]):
            best = out.getvalue(), kind
    if size == (width, height) and len(best[0]) >= len(raw):
        return None
    return SourceImage(best[0], ACCEPTED[best[1]], *size, original_type="", original_width=width,
                       original_height=height, changed=True)


async def shrunk(raw: bytes) -> SourceImage | None:
    """A smaller copy of an admitted picture, or None when it can not be made smaller."""
    try:
        return await asyncio.get_running_loop().run_in_executor(_POOL, _shrink, raw)
    except Exception:  # noqa: BLE001 - no smaller copy, so the provider's refusal stands
        return None


async def shrunk_messages(messages: list) -> list | None:
    """Chat messages whose ``image_url`` parts carry smaller copies; None when none got smaller."""
    out, any_smaller = [], False
    for message in messages:
        parts = message.get("content")
        if not isinstance(parts, list):
            out.append(message)
            continue
        content = []
        for part in parts:
            url = part.get("image_url", {}).get("url", "") if part.get("type") == "image_url" else ""
            copy = await shrunk(from_data_uri(url)) if url.startswith("data:") else None
            any_smaller = any_smaller or copy is not None
            content.append(part if copy is None else {**part, "image_url": {"url": copy.data_uri}})
        out.append({**message, "content": content})
    return out if any_smaller else None

