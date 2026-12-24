"""ViewImageTool -- read ONE workspace image and attach it to the turn.

The tool returns metadata ONLY (path, media_type, bytes, width, height,
sha256, attachment id).  The bytes never appear in the tool result string: they
live in the existing durable image store (``agent/core/image_files``) and the
existing in-process cache (``agent/core/image_store``), keyed by ONE minted
id -- the same pairing ``web_ui/backend/image_ingest.py`` performs for a pasted
image.  The executor lifts that id onto the tool message's ``images`` key, so
token accounting, retention, GC and provider conversion all apply unchanged.

No imaging library is installed: dimensions are read from the file HEADER in
pure Python, so an oversized (decompression-bomb) image is refused BEFORE the
body is read.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Literal, Optional, Tuple

from pydantic import Field

from tools.base import ToolBase

# ── constants ───────────────────────────────────────────────────────────────

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"

# Percent-encoded dot / separator / NUL: a second spelling of the same escape.
_ENCODED_ESCAPES = ("%2e", "%2f", "%5c", "%00")

# The same allow-list the paste path enforces (image_ingest.ALLOWED_MEDIA_TYPES)
# and the same triple image_files can store.  No GIF, no SVG.
ALLOWED_MEDIA_TYPES: Tuple[str, ...] = ("image/png", "image/jpeg", "image/webp")

# Caps.  Bytes mirrors image_ingest.MAX_IMAGE_BYTES so a tool-supplied image
# can never exceed what a pasted one may be.
MAX_VIEW_IMAGE_BYTES = 6 * 1024 * 1024
MAX_VIEW_IMAGE_PIXELS = 40_000_000

# Header windows.  PNG/WebP dimensions always sit in the first 32 bytes; a JPEG
# may carry EXIF before its frame header, so its marker walk gets a bounded
# window of its own (never the whole body).
_SNIFF_BYTES = 32
_JPEG_HEADER_WINDOW = 512 * 1024

RETENTION_NOTE = (
    "the attachment is subject to the session's image retention; "
    "older turns are tombstoned"
)


# ── pure helpers (header parsing; no I/O) ───────────────────────────────────

def sniff_media_type(head: bytes) -> Optional[str]:
    """Return the media type the BYTES declare, or None."""
    if head.startswith(_PNG_MAGIC):
        return "image/png"
    if head.startswith(_JPEG_MAGIC):
        return "image/jpeg"
    if len(head) >= 12 and head[0:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return None


def unsupported_image_kind(head: bytes) -> Optional[str]:
    """Name a recognisable-but-refused image format (GIF/BMP/SVG), else None."""
    if head.startswith(b"GIF8"):
        return "GIF"
    if head.startswith(b"BM"):
        return "BMP"
    if head.startswith(b"II*\x00") or head.startswith(b"MM\x00*"):
        return "TIFF"
    stripped = head.lstrip().lower()
    if stripped.startswith(b"<svg") or stripped.startswith(b"<?xml"):
        return "SVG"
    return None


def _png_dimensions(head: bytes) -> Optional[Tuple[int, int]]:
    """PNG IHDR is bytes 16..24 (width then height, big-endian 32-bit)."""
    if len(head) < 24 or head[12:16] != b"IHDR":
        return None
    width = int.from_bytes(head[16:20], "big")
    height = int.from_bytes(head[20:24], "big")
    if width <= 0 or height <= 0:
        return None
    return width, height


def _jpeg_dimensions(head: bytes) -> Optional[Tuple[int, int]]:
    """Walk JPEG markers to the first SOFn and read height then width."""
    n = len(head)
    i = 2
    while i + 1 < n:
        if head[i] != 0xFF:
            i += 1
            continue
        while i + 1 < n and head[i + 1] == 0xFF:
            i += 1
        if i + 1 >= n:
            return None
        marker = head[i + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        if marker == 0xD9 or marker == 0xDA:  # EOI / start of scan: no frame header
            return None
        if i + 4 > n:
            return None
        length = int.from_bytes(head[i + 2:i + 4], "big")
        if length < 2:
            return None
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            if i + 9 > n:
                return None
            height = int.from_bytes(head[i + 5:i + 7], "big")
            width = int.from_bytes(head[i + 7:i + 9], "big")
            if width <= 0 or height <= 0:
                return None
            return width, height
        i += 2 + length
    return None


def _webp_dimensions(head: bytes) -> Optional[Tuple[int, int]]:
    """VP8 (lossy) / VP8L (lossless) / VP8X (extended) canvas dimensions."""
    if len(head) < 30:
        return None
    chunk = head[12:16]
    if chunk == b"VP8 ":
        width = int.from_bytes(head[26:28], "little") & 0x3FFF
        height = int.from_bytes(head[28:30], "little") & 0x3FFF
    elif chunk == b"VP8L":
        if head[20] != 0x2F:
            return None
        packed = int.from_bytes(head[21:25], "little")
        width = (packed & 0x3FFF) + 1
        height = ((packed >> 14) & 0x3FFF) + 1
    elif chunk == b"VP8X":
        width = int.from_bytes(head[24:27], "little") + 1
        height = int.from_bytes(head[27:30], "little") + 1
    else:
        return None
    if width <= 0 or height <= 0:
        return None
    return width, height


def header_dimensions(media_type: str, head: bytes) -> Optional[Tuple[int, int]]:
    """Return ``(width, height)`` from the header, or None if unusable."""
    if media_type == "image/png":
        return _png_dimensions(head)
    if media_type == "image/jpeg":
        return _jpeg_dimensions(head)
    if media_type == "image/webp":
        return _webp_dimensions(head)
    return None


class ViewImageResolutionError(ValueError):
    """A refused path, carrying the closed error code it refuses with."""

    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code = code
        self.detail = detail


def resolve_view_image_path(path: str, workspace: str) -> Path:
    """Resolve *path* INSIDE *workspace* or raise ``ViewImageResolutionError``.

    Same guard shape as ``tools/visual_tool.py::_resolve_target``: every escape
    route gets its own message, and ``.resolve()`` is what catches a symlink
    inside the workspace that points outside it.
    """
    if not isinstance(path, str) or not path.strip():
        raise ViewImageResolutionError(
            "path_required", "A workspace-relative image path is required."
        )
    raw = path.strip()
    if "://" in raw or raw.lower().startswith(("file:", "http:", "https:")):
        raise ViewImageResolutionError(
            "path_outside_workspace",
            "The path must be workspace-relative, not a URL or file:// target.",
        )
    lowered = raw.lower()
    for escape in _ENCODED_ESCAPES:
        if escape in lowered:
            raise ViewImageResolutionError(
                "path_outside_workspace",
                "Percent-encoded separators, dots or NUL bytes are refused.",
            )
    if "\\" in raw:
        raise ViewImageResolutionError(
            "path_outside_workspace", "Backslash separators are refused."
        )
    if raw.startswith("/") or Path(raw).is_absolute():
        raise ViewImageResolutionError(
            "path_outside_workspace",
            "The path must be workspace-relative, not absolute.",
        )
    if ".." in Path(raw).parts:
        raise ViewImageResolutionError(
            "path_outside_workspace", "Parent-directory traversal ('..') is refused."
        )
    root = Path(workspace).resolve()
    resolved = (root / raw).resolve()
    if not (resolved == root or resolved.is_relative_to(root)):
        raise ViewImageResolutionError(
            "symlink_escape",
            "The path resolves outside the workspace (symlink escape).",
        )
    if not resolved.is_file():
        raise ViewImageResolutionError(
            "not_a_file", "The path does not name an existing regular file."
        )
    return resolved


class ViewImageTool(ToolBase):
    """Read one workspace image and attach it for the active model to see."""

    # ``visual:view`` is the grain the render tool already uses (it covers
    # "view and render artifacts"); ``filesystem:read`` because this reads a
    # workspace file.
    required_categories: ClassVar[List[str]] = ["visual:view", "filesystem:read"]

    name: ClassVar[str] = "ViewImageTool"

    # The tool's result carries an image attachment: the executor lifts the
    # minted id onto the tool message's ``images`` key.
    returns_image_attachment: ClassVar[bool] = True

    tool: Literal["ViewImageTool"] = Field(
        default="ViewImageTool",
        description="Read one workspace image file and attach it so the model can see it.",
    )
    path: str = Field(
        ...,
        description="Workspace-relative path of an image file (png/jpeg/webp).",
    )

    # ── envelope helpers ────────────────────────────────────────────────────

    def _fail(self, code: str, detail: str) -> str:
        return self._json({"ok": False, "error": code, "detail": detail})

    @staticmethod
    def _json(payload: Dict[str, Any]) -> str:
        import json

        return json.dumps(payload, ensure_ascii=False, sort_keys=True)

    # ── authority facts ─────────────────────────────────────────────────────

    def _workspace_id(self) -> Optional[str]:
        """The vault workspace id, from an injected authority fact only."""
        for source in (self.agent_config, self.session_permissions, self.effective_permissions):
            if isinstance(source, dict):
                value = source.get("workspace_id")
                if isinstance(value, str) and value.strip():
                    return value.strip()
        return None

    def _model_visibility(self) -> Tuple[bool, Optional[str]]:
        """``(visible_to_model, model_name)`` -- never raises."""
        config = self.agent_config if isinstance(self.agent_config, dict) else {}
        model = config.get("model")
        if not isinstance(model, str) or not model.strip():
            return True, model if isinstance(model, str) else None
        explicit = config.get("supports_images")
        vendor = None
        provider = config.get("provider")
        try:
            from llm_providers.base import catalogue_vendor, model_supports_images
        except Exception:  # pragma: no cover - import cycle guard
            return True, model
        try:
            if isinstance(provider, str) and provider:
                vendor = catalogue_vendor(provider)
        except Exception:
            vendor = None
        try:
            supported = bool(model_supports_images(model, explicit, vendor=vendor))
        except Exception:
            return True, model
        return supported, model

    # ── execution ───────────────────────────────────────────────────────────

    def execute(self) -> str:
        workspace = self._resolve_workspace_root()
        if not workspace:
            return self._fail(
                "no_workspace", "No registered workspace is available to read from."
            )
        try:
            resolved = resolve_view_image_path(self.path, str(workspace))
        except ViewImageResolutionError as refusal:
            return self._fail(refusal.code, refusal.detail)

        try:
            stat = os.stat(resolved)
        except OSError:
            return self._fail("unreadable_file", "The file could not be examined.")
        if not os.path.isfile(resolved):
            return self._fail(
                "not_a_file", "The path does not name an existing regular file."
            )
        if stat.st_size > MAX_VIEW_IMAGE_BYTES:
            return self._fail(
                "too_large_bytes",
                "The image is larger than the 6 MiB limit for a viewed image.",
            )

        # Read a bounded header window first: the media type is decided by the
        # BYTES, and the pixel cap is enforced BEFORE the body is read.
        try:
            with open(resolved, "rb") as handle:
                head = handle.read(_SNIFF_BYTES)
                media_type = sniff_media_type(head)
                if media_type is None:
                    kind = unsupported_image_kind(head)
                    if kind:
                        return self._fail(
                            "unsupported_media_type",
                            f"{kind} is not an accepted image type; only PNG, JPEG and WebP are.",
                        )
                    return self._fail(
                        "not_an_image", "The file's bytes are not a PNG, JPEG or WebP image."
                    )
                window = _JPEG_HEADER_WINDOW if media_type == "image/jpeg" else 64
                header = head + handle.read(max(0, window - len(head)))
                dimensions = header_dimensions(media_type, header)
                if dimensions is None:
                    return self._fail(
                        "not_an_image",
                        "The image header is truncated or inconsistent with its format.",
                    )
                width, height = dimensions
                if width * height > MAX_VIEW_IMAGE_PIXELS:
                    return self._fail(
                        "too_many_pixels",
                        "The image exceeds the 40 megapixel limit for a viewed image.",
                    )
                handle.seek(0)
                data = handle.read(MAX_VIEW_IMAGE_BYTES + 1)
        except OSError:
            return self._fail("unreadable_file", "The file could not be read.")

        if len(data) > MAX_VIEW_IMAGE_BYTES:
            return self._fail(
                "too_large_bytes",
                "The image is larger than the 6 MiB limit for a viewed image.",
            )

        workspace_id = self._workspace_id()
        if not workspace_id:
            return self._fail(
                "no_workspace", "No workspace id is available to file the attachment under."
            )

        sha256 = hashlib.sha256(data).hexdigest()

        try:
            from agent.core import image_files
            from agent.core import image_store
        except Exception:
            return self._fail(
                "attachment_store_failed", "The image attachment store is unavailable."
            )
        try:
            image_id = image_files.save_image(workspace_id, media_type, data)
            image_store.put(data, media_type, image_id=image_id)
        except Exception:
            return self._fail(
                "attachment_store_failed", "The image could not be filed as an attachment."
            )

        # The executor lifts this onto the tool message's ``images`` key.
        self._image_attachment_ids = [image_id]

        visible, model = self._model_visibility()
        envelope: Dict[str, Any] = {
            "ok": True,
            "path": self.path.strip(),
            "media_type": media_type,
            "bytes": len(data),
            "width": width,
            "height": height,
            "sha256": sha256,
            "attachment": {
                "id": image_id,
                "media_type": media_type,
                "width": width,
                "height": height,
            },
            "visible_to_model": visible,
            "note": RETENTION_NOTE,
        }
        if not visible:
            envelope["note"] = (
                f"filed as an attachment, but the active model '{model}' cannot view "
                "images -- the bytes were not sent. Switch to a vision-capable model "
                f"or describe the image another way. ({RETENTION_NOTE})"
            )

        self._log_tool_internal(
            "view_image attachment filed",
            {
                "path": self.path.strip(),
                "sha256": sha256,
                "bytes": len(data),
                "width": width,
                "height": height,
                "image_id": image_id,
            },
        )
        return self._json(envelope)
