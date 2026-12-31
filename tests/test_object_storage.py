"""Tests for S3/R2 permanent object storage adapter and key traversal safety."""

from io import BytesIO
from PIL import Image
import pytest
from werkzeug.datastructures import FileStorage
from app import create_app
from app.services import object_storage
from app.services.storage_service import (
    save_payment_screenshot,
    save_private_project_file,
    save_public_thumbnail,
    save_upi_qr_image,
)
from app.services.streaming_service import render_highlighted_code_from_storage, serve_stored_asset


class _FakeBody:
    def __init__(self, data: bytes):
        self._buf = BytesIO(data)

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def close(self) -> None:
        pass


class _FakeS3Client:
    def __init__(self):
        self.objects: dict[str, tuple[bytes, str]] = {}

    def upload_file(self, filename, bucket, key, ExtraArgs=None):
        with open(filename, "rb") as fh:
            data = fh.read()
        self.objects[key] = (data, (ExtraArgs or {}).get("ContentType", "application/octet-stream"))

    def put_object(self, Bucket, Key, Body, ContentType="application/octet-stream"):
        self.objects[Key] = (Body, ContentType)

    def delete_object(self, Bucket, Key):
        self.objects.pop(Key, None)

    def get_object(self, Bucket, Key, Range=None):
        if Key not in self.objects:
            from botocore.exceptions import ClientError

            raise ClientError(
                {"Error": {"Code": "NoSuchKey"}, "ResponseMetadata": {"HTTPStatusCode": 404}},
                "GetObject",
            )
        data, ctype = self.objects[Key]
        if Range and Range.startswith("bytes="):
            start_s, end_s = Range[6:].split("-", 1)
            start = int(start_s) if start_s else 0
            end = min(int(end_s), len(data) - 1) if end_s else len(data) - 1
            sliced = data[start : end + 1]
            return {
                "Body": _FakeBody(sliced),
                "ContentType": ctype,
                "ContentRange": f"bytes {start}-{end}/{len(data)}",
                "ContentLength": len(sliced),
            }
        return {"Body": _FakeBody(data), "ContentType": ctype, "ContentLength": len(data)}


def _png_bytes() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (32, 32), color=(22, 139, 255)).save(buf, format="PNG")
    return buf.getvalue()


def test_build_key_blocks_traversal():
    assert object_storage.build_key("projects", "esp32/1/code.ino") == "projects/esp32/1/code.ino"
    with pytest.raises(ValueError):
        object_storage.build_key("projects", "../../etc/passwd")


def test_s3_upload_preview_and_stream_roundtrip(monkeypatch):
    app = create_app("testing")
    app.config.update(
        S3_ENDPOINT_URL="https://example.r2.cloudflarestorage.com",
        S3_BUCKET="electrofuse-test",
        S3_ACCESS_KEY_ID="key",
        S3_SECRET_ACCESS_KEY="secret",
        S3_REGION="auto",
    )
    fake = _FakeS3Client()
    monkeypatch.setattr(object_storage, "_get_client", lambda: fake)

    with app.app_context():
        assert object_storage.is_s3_enabled() is True

        # Project code upload + highlighted preview
        ino = FileStorage(stream=BytesIO(b"void setup() {}\nvoid loop() {}\n"), filename="bot.ino")
        meta = save_private_project_file(ino, "esp32-projects", 1)
        assert f"projects/{meta['storage_path']}" in fake.objects
        html, css = render_highlighted_code_from_storage(meta["storage_path"], "bot.ino")
        assert "codehilite" in html and ".codehilite" in css

        # Thumbnail, QR, and payment screenshot all stored in bucket prefixes
        thumb = save_public_thumbnail(FileStorage(stream=BytesIO(_png_bytes()), filename="t.png"))
        qr = save_upi_qr_image(FileStorage(stream=BytesIO(_png_bytes()), filename="q.png"))
        shot = save_payment_screenshot(FileStorage(stream=BytesIO(_png_bytes()), filename="s.png"), 1, 1)
        assert f"thumbnails/{thumb}" in fake.objects
        assert f"qr/{qr}" in fake.objects
        assert f"payment_screenshots/{shot}" in fake.objects

    with app.test_request_context("/media/thumbnails/" + thumb):
        resp = serve_stored_asset("thumbnails", "PUBLIC_UPLOADS_DIR", thumb, "image/jpeg")
        assert resp.status_code == 200
        assert len(b"".join(resp.iter_encoded())) > 0

    with app.test_request_context("/stream", headers={"Range": "bytes=0-10"}):
        resp = object_storage.stream_object_with_range("projects", meta["storage_path"], "text/plain")
        assert resp.status_code == 206
        assert b"".join(resp.iter_encoded()) == b"void setup("
