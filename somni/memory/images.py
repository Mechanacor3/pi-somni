"""Images attached to records: checking, storing by content and reading back."""

import base64
import binascii
import io
import os
import tempfile

from .constants import IMAGE_SUFFIX, MAX_IMAGE_BYTES, MAX_IMAGE_INPUT, MAX_IMAGE_STORE_BYTES, SHA256
from .errors import SomniError
from .evidence import _resolve_digest
from .files import _no_symlink, _read_regular, _sync_directory
from .hashing import sha


def _image_type(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _image_bytes(image, max_bytes, resize=None):
    if not isinstance(image, dict):
        return None
    mime, encoded = image.get("mimeType"), image.get("data")
    if mime == "image/jpg":
        mime = "image/jpeg"
    if (not isinstance(mime, str) or mime not in IMAGE_SUFFIX or not isinstance(encoded, str)
            or len(encoded) > (MAX_IMAGE_INPUT + 2) // 3 * 4):
        return None
    try:
        data = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        return None
    if len(data) > MAX_IMAGE_INPUT or _image_type(data) != mime:
        return None
    if resize:
        pillow, max_edge = resize
        try:
            with pillow.open(io.BytesIO(data)) as original:
                if max(original.size) > max_edge or len(data) > max_bytes:
                    if original.width * original.height > 24_000_000:
                        return None
                    preview = original.convert("RGB")
                    preview.thumbnail((max_edge, max_edge))
                    output = io.BytesIO()
                    preview.save(output, "JPEG", quality=80)
                    mime, data = "image/jpeg", output.getvalue()
        except (OSError, ValueError, SyntaxError, pillow.DecompressionBombError):
            return None
    return (mime, data) if len(data) <= max_bytes else None


class Images:
    def _image_path(self, descriptor):
        digest = descriptor["sha256"]
        if not isinstance(digest, str) or not SHA256.fullmatch(digest) or descriptor["mime_type"] not in IMAGE_SUFFIX:
            raise SomniError("invalid stored image descriptor")
        return self.store / "images" / f"{digest}.{IMAGE_SUFFIX[descriptor['mime_type']]}"

    def _read_image(self, descriptor):
        data = _read_regular(self._image_path(descriptor), MAX_IMAGE_BYTES)
        if len(data) != descriptor["bytes"] or sha(data) != descriptor["sha256"]:
            raise SomniError("stored image does not match its transcript digest")
        return data

    def _store_image(self, mime, data):
        descriptor = {"sha256": sha(data), "mime_type": mime, "bytes": len(data)}
        path = self._image_path(descriptor)
        _no_symlink(path)
        if path.exists():
            self._read_image(descriptor)
            return descriptor
        if not path.parent.exists():
            path.parent.mkdir(mode=0o700)
            _sync_directory(self.store)
        if self._image_store_bytes is None:
            self._image_store_bytes = sum(entry.lstat().st_size for entry in path.parent.iterdir())
        if self._image_store_bytes + len(data) > MAX_IMAGE_STORE_BYTES:
            return None
        fd, tmp = tempfile.mkstemp(prefix=".image-", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
            self._image_store_bytes += len(data)
            _sync_directory(path.parent)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        return descriptor

    def _image_descriptor(self, ref, digest):
        record = self._records_by_id.get(ref)
        if record is None:
            raise SomniError(f"transcript record {ref!r} does not exist")
        full = _resolve_digest(record, ref, digest)
        return next(descriptor for descriptor in record["images"] if descriptor["sha256"] == full)

    def image(self, ref, digest):
        descriptor = self._image_descriptor(ref, digest)
        data = self._read_image(descriptor)
        return {"type": "image", "mimeType": descriptor["mime_type"], "data": base64.b64encode(data).decode("ascii")}

    def _check_cited_images(self, evidence):
        for item in evidence:
            if "image_sha256" in item:
                self._read_image(self._image_descriptor(item["ref"], item["image_sha256"]))
