"""Private file storage, validation, MIME checks, and safe upload helpers."""

from io import BytesIO
import mimetypes
from pathlib import Path
import re
import tempfile
import uuid
from flask import current_app
from PIL import Image, UnidentifiedImageError
from werkzeug.datastructures import FileStorage
from app.services.audit_service import get_setting
from app.services import object_storage
from app.utils.security import resolve_safe_path, safe_slug

# Category -> set of allowed lowercase extensions (without leading dot)
ALLOWED_EXTENSIONS: dict[str, set[str]] = {
    "code": {"c", "cpp", "cc", "h", "hpp", "ino", "py", "js", "ts", "html", "css", "json", "xml", "yaml", "yml", "sh", "bat", "v", "vh", "vhd", "sv"},
    "document": {"pdf", "docx", "doc", "txt", "md", "csv", "xlsx"},
    "image": {"png", "jpg", "jpeg", "webp"},
    "video": {"mp4", "webm"},
    "design": {"kicad_sch", "kicad_pcb", "kicad_pro", "kicad_mod", "sch", "pcb", "brd", "gbr", "drl", "step", "stl", "f3d", "slx", "mdl"},
    "archive": {"zip", "7z", "rar", "pdsprj", "dsn", "sim", "asc", "cir"},
}

QR_ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}

# Magic byte prefixes for sanity validation on binary formats
_MAGIC_PREFIXES: dict[str, tuple[bytes, ...]] = {
    "pdf": (b"%PDF-",),
    "zip": (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"),
    "7z": (b"7z\xbc\xaf\x27\x1c",),
    "rar": (b"Rar!\x1a\x07",),
    "webm": (b"\x1a\x45\xdf\xa3",),
}

_EXT_CLEAN_RE = re.compile(r"[^a-z0-9_]")


def _extra_allowed_extensions() -> set[str]:
    raw = get_setting("extra_allowed_extensions", "")
    result: set[str] = set()
    for token in raw.split(","):
        ext = _EXT_CLEAN_RE.sub("", token.strip().lower().lstrip("."))
        if ext:
            result.add(ext)
    return result


def get_file_extension(filename: str) -> str:
    if not filename or "." not in filename:
        return ""
    return filename.rsplit(".", 1)[1].strip().lower()


def classify_extension(ext: str) -> str | None:
    ext = ext.lower().lstrip(".")
    for group, exts in ALLOWED_EXTENSIONS.items():
        if ext in exts:
            return group
    if ext in _extra_allowed_extensions():
        return "archive"
    return None


def max_bytes_for_group(group: str) -> int:
    cfg = current_app.config
    limits = {
        "code": cfg.get("MAX_SOURCE_CODE_BYTES", 25 * 1024 * 1024),
        "document": cfg.get("MAX_DOCUMENT_BYTES", 50 * 1024 * 1024),
        "image": cfg.get("MAX_IMAGE_BYTES", 15 * 1024 * 1024),
        "video": cfg.get("MAX_VIDEO_BYTES", 500 * 1024 * 1024),
        "design": cfg.get("MAX_ARCHIVE_BYTES", 500 * 1024 * 1024),
        "archive": cfg.get("MAX_ARCHIVE_BYTES", 500 * 1024 * 1024),
    }
    return int(limits.get(group, 50 * 1024 * 1024))


def all_allowed_extensions_sorted() -> list[str]:
    combined = set(_extra_allowed_extensions())
    for exts in ALLOWED_EXTENSIONS.values():
        combined.update(exts)
    return sorted(combined)


def format_file_size(size_bytes: int) -> str:
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    if size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f} MB"
    return f"{size_bytes / (1024 * 1024 * 1024):.2f} GB"


def _sanitize_original_name(raw_name: str) -> str:
    # Keep basename only so attackers cannot inject directory components
    name = Path(raw_name.replace("\\", "/")).name.strip()
    name = re.sub(r"[\x00-\x1f<>:\"/\\|?*]+", "_", name)
    return name[:250] or "file"


def _validate_file_signature(file_path: Path, ext: str) -> None:
    if ext in QR_ALLOWED_EXTENSIONS:
        try:
            with Image.open(file_path) as img:
                img.verify()
        except (UnidentifiedImageError, OSError) as exc:
            raise ValueError("Uploaded file is not a valid image.") from exc
        return

    with open(file_path, "rb") as fh:
        header = fh.read(16)

    if ext in _MAGIC_PREFIXES:
        if not any(header.startswith(prefix) for prefix in _MAGIC_PREFIXES[ext]):
            raise ValueError(f"File contents do not match the '.{ext}' format.")
    elif ext == "mp4":
        # MP4 container signature carries 'ftyp' at bytes 4..8
        if len(header) < 8 or header[4:8] != b"ftyp":
            raise ValueError("Uploaded file is not a valid MP4 video.")


def save_private_project_file(
    file_storage: FileStorage,
    category_slug: str,
    project_id: int,
) -> dict:
    """Validate and save an uploaded project resource into private_storage/projects."""
    if not file_storage or not file_storage.filename:
        raise ValueError("No file selected.")

    original_name = _sanitize_original_name(file_storage.filename)
    ext = get_file_extension(original_name)
    group = classify_extension(ext)
    if not ext or not group:
        raise ValueError(
            f"File extension '.{ext or 'none'}' is not permitted. "
            "Check allowed formats in Website Settings."
        )

    storage_filename = f"{uuid.uuid4().hex}.{ext}"
    rel_dir = f"{safe_slug(category_slug)}/{int(project_id)}"
    rel_path = f"{rel_dir}/{storage_filename}"
    guessed_mime = mimetypes.guess_type(original_name)[0] or "application/octet-stream"

    max_allowed = max_bytes_for_group(group)
    written = 0
    chunk_size = 1024 * 1024  # 1 MB streaming copy so large videos don't spike RAM

    if object_storage.is_s3_enabled():
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix=f".{ext}") as tmp:
                tmp_path = Path(tmp.name)
                while True:
                    chunk = file_storage.stream.read(chunk_size)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > max_allowed:
                        raise ValueError(
                            f"File exceeds the maximum limit of {format_file_size(max_allowed)} for {group} files."
                        )
                    tmp.write(chunk)
            if written == 0:
                raise ValueError("Uploaded file is empty.")
            _validate_file_signature(tmp_path, ext)
            object_storage.upload_local_file(tmp_path, "projects", rel_path, guessed_mime)
        finally:
            if tmp_path and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
    else:
        base_projects = Path(current_app.config["PRIVATE_PROJECTS_DIR"])
        target_path = resolve_safe_path(base_projects, rel_path)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with open(target_path, "wb") as out:
                while True:
                    chunk = file_storage.stream.read(chunk_size)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > max_allowed:
                        raise ValueError(
                            f"File exceeds the maximum limit of {format_file_size(max_allowed)} for {group} files."
                        )
                    out.write(chunk)

            if written == 0:
                raise ValueError("Uploaded file is empty.")

            _validate_file_signature(target_path, ext)
        except Exception:
            if target_path.exists():
                target_path.unlink(missing_ok=True)
            raise

    return {
        "original_filename": original_name,
        "storage_filename": storage_filename,
        "storage_path": rel_path,
        "file_extension": ext,
        "mime_type": guessed_mime,
        "file_size": written,
    }


def delete_private_project_file(relative_path: str) -> None:
    if not relative_path:
        return
    if object_storage.is_s3_enabled():
        object_storage.delete_object("projects", relative_path)
        return
    base_projects = Path(current_app.config["PRIVATE_PROJECTS_DIR"])
    try:
        target = resolve_safe_path(base_projects, relative_path)
        if target.is_file():
            target.unlink(missing_ok=True)
    except ValueError:
        current_app.logger.warning("Refused to delete unsafe path: %s", relative_path)


def delete_public_thumbnail(filename: str | None) -> None:
    if not filename:
        return
    if object_storage.is_s3_enabled():
        object_storage.delete_object("thumbnails", filename)
        return
    try:
        target = resolve_safe_path(Path(current_app.config["PUBLIC_UPLOADS_DIR"]), filename)
        if target.is_file():
            target.unlink(missing_ok=True)
    except ValueError:
        pass


def delete_upi_qr_file(filename: str | None) -> None:
    if not filename:
        return
    if object_storage.is_s3_enabled():
        object_storage.delete_object("qr", filename)
        return
    try:
        target = resolve_safe_path(Path(current_app.config["PRIVATE_QR_DIR"]), filename)
        target.unlink(missing_ok=True)
    except ValueError:
        pass


def compress_thumbnail_bytes(file_storage: FileStorage) -> bytes:
    """Validate and compress a thumbnail image to lightweight JPEG bytes (~30-60 KB) for DB storage."""
    if not file_storage or not file_storage.filename:
        raise ValueError("No thumbnail selected.")

    ext = get_file_extension(file_storage.filename)
    if ext not in QR_ALLOWED_EXTENSIONS:
        raise ValueError("Thumbnail must be PNG, JPG, JPEG, or WEBP.")

    data = file_storage.read(max_bytes_for_group("image") + 1)
    if not data:
        raise ValueError("Thumbnail file is empty.")
    if len(data) > max_bytes_for_group("image"):
        raise ValueError("Thumbnail exceeds 15 MB limit.")

    try:
        with Image.open(BytesIO(data)) as img:
            img = img.convert("RGB")
            img.thumbnail((800, 500))
            out_buf = BytesIO()
            img.save(out_buf, format="JPEG", quality=78, optimize=True)
            return out_buf.getvalue()
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError("Invalid thumbnail image.") from exc


def compress_qr_bytes(file_storage: FileStorage) -> bytes:
    """Validate and compress a static UPI QR image to crisp PNG bytes for permanent DB storage."""
    if not file_storage or not file_storage.filename:
        raise ValueError("Please select a QR image file.")

    ext = get_file_extension(file_storage.filename)
    if ext not in QR_ALLOWED_EXTENSIONS:
        raise ValueError("QR code image must be PNG, JPG, JPEG, or WEBP.")

    data = file_storage.read(max_bytes_for_group("image") + 1)
    if not data or len(data) > max_bytes_for_group("image"):
        raise ValueError("QR image must be non-empty and under 15 MB.")

    try:
        with Image.open(BytesIO(data)) as img:
            img = img.convert("RGB")
            img.thumbnail((720, 720))
            out_buf = BytesIO()
            img.save(out_buf, format="PNG", optimize=True)
            return out_buf.getvalue()
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError("Uploaded QR file is not a valid image.") from exc


def save_public_thumbnail(file_storage: FileStorage) -> str:
    """Validate and re-encode a public project thumbnail (S3/R2 when enabled, else static/uploads)."""
    if not file_storage or not file_storage.filename:
        raise ValueError("No thumbnail selected.")

    ext = get_file_extension(file_storage.filename)
    if ext not in QR_ALLOWED_EXTENSIONS:
        raise ValueError("Thumbnail must be PNG, JPG, JPEG, or WEBP.")

    data = file_storage.read(max_bytes_for_group("image") + 1)
    if not data:
        raise ValueError("Thumbnail file is empty.")
    if len(data) > max_bytes_for_group("image"):
        raise ValueError("Thumbnail exceeds 15 MB limit.")

    try:
        with Image.open(BytesIO(data)) as img:
            img = img.convert("RGB")
            img.thumbnail((960, 600))
            filename = f"thumb_{uuid.uuid4().hex}.jpg"
            out_buf = BytesIO()
            img.save(out_buf, format="JPEG", quality=85, optimize=True)
            encoded = out_buf.getvalue()
            if object_storage.is_s3_enabled():
                object_storage.upload_bytes(encoded, "thumbnails", filename, "image/jpeg")
            else:
                dest = resolve_safe_path(Path(current_app.config["PUBLIC_UPLOADS_DIR"]), filename)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(encoded)
            return filename
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError("Invalid thumbnail image.") from exc


def save_upi_qr_image(file_storage: FileStorage) -> str:
    """Validate and store the static UPI QR image (S3/R2 when enabled, else private_storage/qr/)."""
    if not file_storage or not file_storage.filename:
        raise ValueError("Please select a QR image file.")

    ext = get_file_extension(file_storage.filename)
    if ext not in QR_ALLOWED_EXTENSIONS:
        raise ValueError("QR code image must be PNG, JPG, JPEG, or WEBP.")

    data = file_storage.read(max_bytes_for_group("image") + 1)
    if not data or len(data) > max_bytes_for_group("image"):
        raise ValueError("QR image must be non-empty and under 15 MB.")

    try:
        with Image.open(BytesIO(data)) as img:
            img = img.convert("RGB")
            filename = f"upi_qr_{uuid.uuid4().hex}.png"
            out_buf = BytesIO()
            img.save(out_buf, format="PNG", optimize=True)
            encoded = out_buf.getvalue()
            if object_storage.is_s3_enabled():
                object_storage.upload_bytes(encoded, "qr", filename, "image/png")
            else:
                dest = resolve_safe_path(Path(current_app.config["PRIVATE_QR_DIR"]), filename)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(encoded)
            return filename
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError("Uploaded QR file is not a valid image.") from exc


def compress_payment_screenshot_bytes(file_storage: FileStorage) -> bytes:
    """Validate and compress a UPI payment screenshot to JPEG bytes for permanent DB storage."""
    if not file_storage or not file_storage.filename:
        raise ValueError("Please upload a screenshot of your completed UPI payment.")

    ext = get_file_extension(file_storage.filename)
    if ext not in QR_ALLOWED_EXTENSIONS:
        raise ValueError("Payment screenshot must be PNG, JPG, JPEG, or WEBP.")

    data = file_storage.read(max_bytes_for_group("image") + 1)
    if not data:
        raise ValueError("Uploaded screenshot is empty.")
    if len(data) > max_bytes_for_group("image"):
        raise ValueError("Payment screenshot exceeds the 15 MB limit.")

    try:
        with Image.open(BytesIO(data)) as img:
            img = img.convert("RGB")
            img.thumbnail((1280, 1280))
            out_buf = BytesIO()
            img.save(out_buf, format="JPEG", quality=80, optimize=True)
            return out_buf.getvalue()
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError("Uploaded file is not a valid screenshot image.") from exc


def save_payment_screenshot(file_storage: FileStorage, user_id: int, project_id: int) -> str:
    """Validate and save a UPI payment screenshot (S3/R2 when enabled, else private_storage/)."""
    if not file_storage or not file_storage.filename:
        raise ValueError("Please upload a screenshot of your completed UPI payment.")

    ext = get_file_extension(file_storage.filename)
    if ext not in QR_ALLOWED_EXTENSIONS:
        raise ValueError("Payment screenshot must be PNG, JPG, JPEG, or WEBP.")

    data = file_storage.read(max_bytes_for_group("image") + 1)
    if not data:
        raise ValueError("Uploaded screenshot is empty.")
    if len(data) > max_bytes_for_group("image"):
        raise ValueError("Payment screenshot exceeds the 15 MB limit.")

    try:
        with Image.open(BytesIO(data)) as img:
            img = img.convert("RGB")
            img.thumbnail((1600, 1600))
            rel_path = f"u{int(user_id)}_p{int(project_id)}_{uuid.uuid4().hex}.jpg"
            out_buf = BytesIO()
            img.save(out_buf, format="JPEG", quality=88, optimize=True)
            encoded = out_buf.getvalue()
            if object_storage.is_s3_enabled():
                object_storage.upload_bytes(encoded, "payment_screenshots", rel_path, "image/jpeg")
            else:
                dest = resolve_safe_path(Path(current_app.config["PRIVATE_PAYMENTS_DIR"]), rel_path)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(encoded)
            return rel_path
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError("Uploaded file is not a valid screenshot image.") from exc

