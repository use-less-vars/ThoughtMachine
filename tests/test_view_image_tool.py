"""Behavioural tests for ``tools/view_image_tool.py`` (the ViewImageTool).

The tool's whole contract is that it returns METADATA ONLY: the image bytes are
filed as an attachment (durable copy via ``agent.core.image_files``, in-process
copy via ``agent.core.image_store``) and only the minted id + dimensions + hash
come back in the tool result string.  So the tests pin, against real files on
disk and the real stores:

1. **The success envelope.**  ``ok``/``path``/``media_type``/``bytes``/
   ``width``/``height``/``sha256``/``attachment``/``visible_to_model``/``note``
   -- and NO base64 (or ``data:image`` URI) of the image anywhere in it, plus
   ``_image_attachment_ids == [id]`` (the one fact the executor lifts onto the
   tool message's ``images`` key).
2. **Three formats, pure-Python headers.**  PNG (IHDR), JPEG (SOFn marker
   walk) and all three WebP canvas chunks (``VP8 `` / ``VP8L`` / ``VP8X``).
   No imaging library is installed, so the builders here are hand-rolled.
3. **Fail-closed refusals.**  Every escape route gets its own error code, the
   byte cap is enforced from ``os.stat`` BEFORE the body is read, and the
   pixel cap is enforced from the HEADER before the body is read -- asserted by
   counting the bytes the tool actually reads off the file.
4. **A model that cannot see images** still files the attachment, reports
   ``visible_to_model: false`` and says so in ``note``.

Style: hermetic (``tmp_path`` workspace + ``THOUGHTMACHINE_VAULT_ROOT`` vault),
no network, no Docker daemon, no imaging library.
"""

from __future__ import annotations

import base64
import builtins
import hashlib
import json
import os
import struct
import sys
import zlib
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.core import image_files, image_store  # noqa: E402
from tools.view_image_tool import (  # noqa: E402
    MAX_VIEW_IMAGE_BYTES,
    MAX_VIEW_IMAGE_PIXELS,
    RETENTION_NOTE,
    ViewImageTool,
)

WORKSPACE_ID = "ws-view-image"
VISION_MODEL = "gpt-4o"
TEXT_ONLY_MODEL = "gpt-3.5-turbo"

ENVELOPE_KEYS = {
    "attachment",
    "bytes",
    "height",
    "media_type",
    "note",
    "ok",
    "path",
    "sha256",
    "visible_to_model",
    "width",
}


# ── image builders (hand-rolled: no imaging library is installed) ────────────

def _png_chunk(kind: bytes, payload: bytes) -> bytes:
    return (
        struct.pack(">I", len(payload))
        + kind
        + payload
        + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
    )


def _png(width: int, height: int) -> bytes:
    """A real, decodable PNG (8-bit RGB, one filter byte per scanline)."""
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    scanlines = b"".join(b"\x00" + b"\x00\x00\x00" * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(scanlines))
        + _png_chunk(b"IEND", b"")
    )


def _png_header_only(width: int, height: int) -> bytes:
    """Just enough PNG for the header parser: magic + IHDR, no pixel data."""
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr)


def _jpeg(width: int, height: int) -> bytes:
    """SOI + APP0 + SOF0 (frame header) + EOI: enough for the marker walk."""
    app0_payload = b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    app0 = b"\xff\xe0" + struct.pack(">H", len(app0_payload) + 2) + app0_payload
    sof_payload = struct.pack(">BHHB", 8, height, width, 1) + b"\x01\x11\x00"
    sof0 = b"\xff\xc0" + struct.pack(">H", len(sof_payload) + 2) + sof_payload
    return b"\xff\xd8" + app0 + sof0 + b"\xff\xd9"


def _riff(chunk: bytes) -> bytes:
    body = b"WEBP" + chunk
    return b"RIFF" + struct.pack("<I", len(body)) + body


def _webp_lossy(width: int, height: int) -> bytes:
    """VP8 (lossy): 3-byte frame tag, 3-byte start code, then w/h as le16."""
    payload = b"\x00\x00\x00" + b"\x9d\x01\x2a" + struct.pack("<HH", width, height)
    return _riff(b"VP8 " + struct.pack("<I", len(payload)) + payload)


def _webp_lossless(width: int, height: int) -> bytes:
    """VP8L: signature 0x2f, then width-1 / height-1 packed in 14-bit fields."""
    packed = (width - 1) | ((height - 1) << 14)
    payload = b"\x2f" + struct.pack("<I", packed) + b"\x00" * 16
    return _riff(b"VP8L" + struct.pack("<I", len(payload)) + payload)


def _webp_extended(width: int, height: int) -> bytes:
    """VP8X: 4 flag bytes, then 24-bit canvas width-1 and height-1."""
    payload = (
        b"\x00\x00\x00\x00"
        + (width - 1).to_bytes(3, "little")
        + (height - 1).to_bytes(3, "little")
        + b"\x00" * 8
    )
    return _riff(b"VP8X" + struct.pack("<I", len(payload)) + payload)


# ── fixtures ────────────────────────────────────────────────────────────────

@pytest.fixture()
def workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "workspace"
    ws.mkdir()
    return ws


@pytest.fixture()
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "vault"
    root.mkdir()
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(root))
    return root


@pytest.fixture(autouse=True)
def _clean_image_store():
    image_store.reset()
    yield
    image_store.reset()


def _tool(workspace: Path, path: str, **agent_config) -> ViewImageTool:
    config = {"model": VISION_MODEL, "workspace_id": WORKSPACE_ID}
    config.update(agent_config)
    return ViewImageTool(
        path=path,
        workspace_path=str(workspace),
        agent_config=config,
    )


def _run(workspace: Path, path: str, **agent_config):
    tool = _tool(workspace, path, **agent_config)
    return tool, json.loads(tool.execute())


def _count_reads(monkeypatch: pytest.MonkeyPatch, target: Path) -> list:
    """Count the bytes the tool reads off *target* (patches ``builtins.open``).

    Returns a one-element list holding the cumulative byte count, so a test
    can assert the tool refused BEFORE reading the body.
    """
    real_open = builtins.open
    total = [0]
    wanted = os.path.realpath(str(target))

    class _Counting:
        def __init__(self, handle):
            self._handle = handle

        def read(self, size: int = -1) -> bytes:
            data = self._handle.read(size)
            total[0] += len(data)
            return data

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._handle.close()
            return False

        def __getattr__(self, name):
            return getattr(self._handle, name)

    def spy(file, *args, **kwargs):
        handle = real_open(file, *args, **kwargs)
        try:
            candidate = os.path.realpath(os.fspath(file))
        except (TypeError, OSError):
            return handle
        if candidate != wanted:
            return handle
        return _Counting(handle)

    monkeypatch.setattr(builtins, "open", spy)
    return total


# ── 1. the success envelope ────────────────────────────────────────────────

def test_png_happy_path_files_attachment_and_returns_metadata_only(
    workspace: Path, vault: Path
):
    image = _png(3, 5)
    (workspace / "shot.png").write_bytes(image)

    tool, result = _run(workspace, "shot.png")

    assert set(result) == ENVELOPE_KEYS
    assert result["ok"] is True
    assert result["path"] == "shot.png"
    assert result["media_type"] == "image/png"
    assert result["bytes"] == len(image)
    assert (result["width"], result["height"]) == (3, 5)
    assert result["sha256"] == hashlib.sha256(image).hexdigest()
    assert result["visible_to_model"] is True
    assert result["note"] == RETENTION_NOTE

    attachment_id = result["attachment"]["id"]
    assert image_files.IMAGE_ID_RE.match(attachment_id)
    assert result["attachment"] == {
        "id": attachment_id,
        "media_type": "image/png",
        "width": 3,
        "height": 5,
    }

    # The id is the ONE fact the executor lifts onto the tool message.
    assert tool._image_attachment_ids == [attachment_id]

    # Durable copy: on disk under the vault, byte-identical.
    stored_path = image_files.image_path(WORKSPACE_ID, attachment_id)
    assert stored_path is not None
    assert stored_path.read_bytes() == image
    assert stored_path.parent == image_files.workspace_images_dir(WORKSPACE_ID)

    # Cache copy: resolvable by the provider adapter.
    assert image_store.get(attachment_id) == (image, "image/png")


def test_tool_result_never_carries_the_image_bytes(workspace: Path, vault: Path):
    image = _png(2, 2)
    (workspace / "shot.png").write_bytes(image)

    tool = _tool(workspace, "shot.png")
    raw = tool.execute()

    assert base64.b64encode(image).decode("ascii") not in raw
    # Even a head-sized slice of the payload must not leak as base64.
    head_b64 = base64.b64encode(image[:48]).decode("ascii")
    assert head_b64 not in raw
    assert "data:image" not in raw
    assert len(raw) < 1024


def test_jpeg_happy_path(workspace: Path, vault: Path):
    image = _jpeg(640, 480)
    (workspace / "photo.jpg").write_bytes(image)

    tool, result = _run(workspace, "photo.jpg")

    assert result["ok"] is True
    assert result["media_type"] == "image/jpeg"
    assert (result["width"], result["height"]) == (640, 480)
    assert result["bytes"] == len(image)
    assert result["sha256"] == hashlib.sha256(image).hexdigest()
    attachment_id = result["attachment"]["id"]
    assert image_files.IMAGE_ID_RE.match(attachment_id)
    assert tool._image_attachment_ids == [attachment_id]
    assert image_store.get(attachment_id) == (image, "image/jpeg")
    # A JPEG is stored with the .jpg extension, never the client's.
    assert image_files.image_path(WORKSPACE_ID, attachment_id).suffix == ".jpg"


@pytest.mark.parametrize(
    "builder, width, height",
    [
        (_webp_lossy, 320, 200),
        (_webp_lossless, 17, 9),
        (_webp_extended, 4096, 2048),
    ],
    ids=["vp8", "vp8l", "vp8x"],
)
def test_webp_happy_path_covers_every_canvas_chunk(
    workspace: Path, vault: Path, builder, width: int, height: int
):
    image = builder(width, height)
    (workspace / "shot.webp").write_bytes(image)

    tool, result = _run(workspace, "shot.webp")

    assert result["ok"] is True
    assert result["media_type"] == "image/webp"
    assert (result["width"], result["height"]) == (width, height)
    assert result["sha256"] == hashlib.sha256(image).hexdigest()
    attachment_id = result["attachment"]["id"]
    assert tool._image_attachment_ids == [attachment_id]
    assert image_store.get(attachment_id) == (image, "image/webp")
    assert image_files.image_path(WORKSPACE_ID, attachment_id).suffix == ".webp"


def test_path_is_returned_stripped(workspace: Path, vault: Path):
    (workspace / "shot.png").write_bytes(_png(1, 1))

    _tool_obj, result = _run(workspace, "  shot.png  ")

    assert result["ok"] is True
    assert result["path"] == "shot.png"


# ── 2. path refusals ───────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "bad_path",
    [
        "../outside.png",
        "sub/../../outside.png",
        "%2e%2e%2foutside.png",
        "/etc/passwd",
        "file:///etc/passwd",
        "http://example.invalid/shot.png",
        "sub\\shot.png",
    ],
)
def test_escape_routes_are_refused(workspace: Path, vault: Path, bad_path: str):
    (workspace / "shot.png").write_bytes(_png(1, 1))

    _tool_obj, result = _run(workspace, bad_path)

    assert result["ok"] is False
    assert result["error"] == "path_outside_workspace"
    assert result["detail"]
    assert set(result) == {"detail", "error", "ok"}


def test_blank_path_is_refused(workspace: Path, vault: Path):
    _tool_obj, result = _run(workspace, "   ")

    assert result["ok"] is False
    assert result["error"] == "path_required"


def test_symlink_escaping_the_workspace_is_refused(
    tmp_path: Path, workspace: Path, vault: Path
):
    outside = tmp_path / "outside.png"
    outside.write_bytes(_png(2, 2))
    link = workspace / "escape.png"
    link.symlink_to(outside)

    _tool_obj, result = _run(workspace, "escape.png")

    assert result["ok"] is False
    assert result["error"] == "symlink_escape"


def test_missing_file_is_refused(workspace: Path, vault: Path):
    _tool_obj, result = _run(workspace, "nope.png")

    assert result["ok"] is False
    assert result["error"] == "not_a_file"


def test_directory_is_refused(workspace: Path, vault: Path):
    (workspace / "adir.png").mkdir()

    _tool_obj, result = _run(workspace, "adir.png")

    assert result["ok"] is False
    assert result["error"] == "not_a_file"


# ── 3. content refusals ────────────────────────────────────────────────────

def test_non_image_bytes_named_png_are_refused(workspace: Path, vault: Path):
    (workspace / "fake.png").write_bytes(b"this is not an image at all\n")

    _tool_obj, result = _run(workspace, "fake.png")

    assert result["ok"] is False
    assert result["error"] == "not_an_image"


@pytest.mark.parametrize(
    "payload, kind",
    [
        (b"GIF89a" + b"\x00" * 40, "GIF"),
        (b"BM" + b"\x00" * 40, "BMP"),
        (b"II*\x00" + b"\x00" * 40, "TIFF"),
        (b"<svg xmlns='http://www.w3.org/2000/svg'></svg>", "SVG"),
    ],
)
def test_refused_image_formats_are_named(
    workspace: Path, vault: Path, payload: bytes, kind: str
):
    (workspace / "other.png").write_bytes(payload)

    _tool_obj, result = _run(workspace, "other.png")

    assert result["ok"] is False
    assert result["error"] == "unsupported_media_type"
    assert kind in result["detail"]


def test_truncated_png_header_is_refused(workspace: Path, vault: Path):
    (workspace / "trunc.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 8)

    _tool_obj, result = _run(workspace, "trunc.png")

    assert result["ok"] is False
    assert result["error"] == "not_an_image"


def test_truncated_jpeg_without_a_frame_header_is_refused(
    workspace: Path, vault: Path
):
    # SOI + EOI only: a marker walk that never reaches a SOFn.
    (workspace / "trunc.jpg").write_bytes(b"\xff\xd8\xff\xd9")

    _tool_obj, result = _run(workspace, "trunc.jpg")

    assert result["ok"] is False
    assert result["error"] == "not_an_image"


def test_webp_with_an_unknown_chunk_is_refused(workspace: Path, vault: Path):
    payload = b"\x00" * 20
    (workspace / "odd.webp").write_bytes(
        _riff(b"ANIM" + struct.pack("<I", len(payload)) + payload)
    )

    _tool_obj, result = _run(workspace, "odd.webp")

    assert result["ok"] is False
    assert result["error"] == "not_an_image"


# ── 4. caps: refused BEFORE the body is read ───────────────────────────────

def test_oversize_bytes_refuses_before_reading_the_body(
    workspace: Path, vault: Path, monkeypatch: pytest.MonkeyPatch
):
    big = workspace / "big.png"
    with open(big, "wb") as handle:  # sparse: no 6 MiB write
        handle.truncate(MAX_VIEW_IMAGE_BYTES + 1)

    read = _count_reads(monkeypatch, big)
    _tool_obj, result = _run(workspace, "big.png")

    assert result["ok"] is False
    assert result["error"] == "too_large_bytes"
    assert read[0] == 0


def test_oversize_pixels_is_refused_from_the_header_only(
    workspace: Path, vault: Path, monkeypatch: pytest.MonkeyPatch
):
    # 7000 x 6000 = 42 MP > the 40 MP cap.  The body is a small dummy IDAT
    # payload, so a body read would be visible in the read count.
    too_many = _png_header_only(7000, 6000) + _png_chunk(b"IDAT", b"\x00" * 200)
    assert 7000 * 6000 > MAX_VIEW_IMAGE_PIXELS
    assert len(too_many) > 200
    (workspace / "bomb.png").write_bytes(too_many)

    read = _count_reads(monkeypatch, workspace / "bomb.png")
    _tool_obj, result = _run(workspace, "bomb.png")

    assert result["ok"] is False
    assert result["error"] == "too_many_pixels"
    # Only the bounded header window (32 sniff + 32) was read off the file.
    assert read[0] <= 64
    assert read[0] < len(too_many)


def test_exactly_at_the_byte_cap_is_accepted(
    workspace: Path, vault: Path, monkeypatch: pytest.MonkeyPatch
):
    # A PNG padded to exactly the cap must still be filed: the limit is a
    # ceiling, not an off-by-one.
    image = _png(1, 1)
    padding = MAX_VIEW_IMAGE_BYTES - len(image)
    (workspace / "exact.png").write_bytes(image + b"\x00" * padding)

    _tool_obj, result = _run(workspace, "exact.png")

    assert result["ok"] is True
    assert result["bytes"] == MAX_VIEW_IMAGE_BYTES


# ── 5. workspace identity and model visibility ─────────────────────────────

def test_missing_workspace_id_is_refused(workspace: Path, vault: Path):
    (workspace / "shot.png").write_bytes(_png(2, 2))
    tool = ViewImageTool(
        path="shot.png",
        workspace_path=str(workspace),
        agent_config={"model": VISION_MODEL},
    )

    result = json.loads(tool.execute())

    assert result["ok"] is False
    assert result["error"] == "no_workspace"
    assert tool._image_attachment_ids == []


def test_missing_workspace_root_is_refused(workspace: Path, vault: Path):
    tool = ViewImageTool(
        path="shot.png",
        agent_config={"model": VISION_MODEL, "workspace_id": WORKSPACE_ID},
    )

    result = json.loads(tool.execute())

    assert result["ok"] is False
    assert result["error"] == "no_workspace"


def test_non_vision_model_still_files_the_attachment(
    workspace: Path, vault: Path
):
    image = _png(4, 4)
    (workspace / "shot.png").write_bytes(image)

    tool, result = _run(workspace, "shot.png", model=TEXT_ONLY_MODEL)

    # The attachment IS filed -- the bytes are withheld from the turn, not
    # destroyed, so switching to a vision model can still send them.
    assert result["ok"] is True
    assert result["visible_to_model"] is False
    assert TEXT_ONLY_MODEL in result["note"]
    assert RETENTION_NOTE in result["note"]
    attachment_id = result["attachment"]["id"]
    assert image_files.IMAGE_ID_RE.match(attachment_id)
    assert image_store.get(attachment_id) == (image, "image/png")
    assert tool._image_attachment_ids == [attachment_id]


def test_explicit_supports_images_flag_wins(workspace: Path, vault: Path):
    (workspace / "shot.png").write_bytes(_png(2, 2))

    _tool_obj, result = _run(
        workspace, "shot.png", model=TEXT_ONLY_MODEL, supports_images=True
    )

    assert result["ok"] is True
    assert result["visible_to_model"] is True
    assert result["note"] == RETENTION_NOTE
