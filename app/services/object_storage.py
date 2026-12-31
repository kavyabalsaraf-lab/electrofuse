"""Optional S3-compatible object storage adapter (Cloudflare R2, Backblaze B2, Supabase S3, AWS S3).

Automatically activates when S3_ENDPOINT_URL, S3_BUCKET, S3_ACCESS_KEY_ID, and
S3_SECRET_ACCESS_KEY are all set in environment variables. When blank (local dev),
Electrofuse transparently falls back to private_storage/ and app/static/uploads/.
"""

from pathlib import Path
from typing import Iterator
from flask import Response, abort, current_app, request

_CHUNK_SIZE = 256 * 1024  # 256 KB streaming chunks
_client_cache: dict[tuple, object] = {}


def is_s3_enabled() -> bool:
    cfg = current_app.config
    return bool(
        cfg.get("S3_ENDPOINT_URL")
        and cfg.get("S3_BUCKET")
        and cfg.get("S3_ACCESS_KEY_ID")
        and cfg.get("S3_SECRET_ACCESS_KEY")
    )


def _get_client():
    import boto3
    from botocore.config import Config

    cfg = current_app.config
    key = (
        cfg["S3_ENDPOINT_URL"],
        cfg["S3_REGION"],
        cfg["S3_ACCESS_KEY_ID"],
        cfg["S3_SECRET_ACCESS_KEY"],
    )
    if key not in _client_cache:
        _client_cache[key] = boto3.client(
            "s3",
            endpoint_url=cfg["S3_ENDPOINT_URL"],
            region_name=cfg["S3_REGION"],
            aws_access_key_id=cfg["S3_ACCESS_KEY_ID"],
            aws_secret_access_key=cfg["S3_SECRET_ACCESS_KEY"],
            config=Config(signature_version="s3v4", retries={"max_attempts": 3}),
        )
    return _client_cache[key]


def build_key(prefix: str, relative_path: str) -> str:
    clean_prefix = prefix.strip("/")
    clean_rel = relative_path.replace("\\", "/").lstrip("/")
    if ".." in clean_rel.split("/"):
        raise ValueError("Unsafe object storage key detected.")
    return f"{clean_prefix}/{clean_rel}"


def upload_local_file(local_path: Path, prefix: str, relative_path: str, content_type: str) -> None:
    key = build_key(prefix, relative_path)
    client = _get_client()
    client.upload_file(
        str(local_path),
        current_app.config["S3_BUCKET"],
        key,
        ExtraArgs={"ContentType": content_type or "application/octet-stream"},
    )


def upload_bytes(data: bytes, prefix: str, relative_path: str, content_type: str) -> None:
    key = build_key(prefix, relative_path)
    client = _get_client()
    client.put_object(
        Bucket=current_app.config["S3_BUCKET"],
        Key=key,
        Body=data,
        ContentType=content_type or "application/octet-stream",
    )


def delete_object(prefix: str, relative_path: str) -> None:
    if not relative_path:
        return
    try:
        key = build_key(prefix, relative_path)
        _get_client().delete_object(Bucket=current_app.config["S3_BUCKET"], Key=key)
    except Exception:
        current_app.logger.warning("Failed deleting S3 object %s/%s", prefix, relative_path, exc_info=True)


def read_object_bytes(prefix: str, relative_path: str, max_bytes: int | None = None) -> bytes:
    key = build_key(prefix, relative_path)
    kwargs = {"Bucket": current_app.config["S3_BUCKET"], "Key": key}
    if max_bytes is not None:
        kwargs["Range"] = f"bytes=0-{int(max_bytes)}"
    resp = _get_client().get_object(**kwargs)
    return resp["Body"].read()


def stream_object_with_range(
    prefix: str,
    relative_path: str,
    mime_type: str,
    inline_filename: str = "",
    cache_control: str = "private, no-store",
) -> Response:
    """Stream an S3/R2 object in chunks with HTTP 206 Range forwarding."""
    from botocore.exceptions import ClientError

    key = build_key(prefix, relative_path)
    client = _get_client()
    kwargs = {"Bucket": current_app.config["S3_BUCKET"], "Key": key}
    range_header = request.headers.get("Range")
    if range_header:
        kwargs["Range"] = range_header.strip()

    try:
        obj = client.get_object(**kwargs)
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        if code in {"NoSuchKey", "404"} or status == 404:
            abort(404)
        if code == "InvalidRange" or status == 416:
            return Response(status=416)
        current_app.logger.exception("S3 stream failed for key %s", key)
        abort(500)

    body = obj["Body"]

    def _iter_body() -> Iterator[bytes]:
        try:
            while True:
                chunk = body.read(_CHUNK_SIZE)
                if not chunk:
                    break
                yield chunk
        finally:
            body.close()

    headers = {
        "Accept-Ranges": "bytes",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": cache_control,
    }
    if inline_filename:
        safe_disp = inline_filename.replace('"', "").replace("\r", "").replace("\n", "")
        headers["Content-Disposition"] = f'inline; filename="{safe_disp}"'

    status_code = 206 if "ContentRange" in obj else 200
    if "ContentRange" in obj:
        headers["Content-Range"] = obj["ContentRange"]
    if "ContentLength" in obj:
        headers["Content-Length"] = str(obj["ContentLength"])

    return Response(
        _iter_body(),
        status=status_code,
        mimetype=mime_type or obj.get("ContentType") or "application/octet-stream",
        headers=headers,
        direct_passthrough=True,
    )
