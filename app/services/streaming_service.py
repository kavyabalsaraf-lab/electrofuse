"""Authorized file streaming (with HTTP Range support) and code rendering."""

from pathlib import Path
import re
from flask import Response, abort, request
from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import get_lexer_for_filename, TextLexer

_RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")
_CHUNK_SIZE = 256 * 1024  # 256 KB streaming chunks


def stream_file_with_range(file_path: Path, mime_type: str, inline_filename: str = "") -> Response:
    """Serve a file safely in chunks with HTTP 206 Range support for video seeking."""
    if not file_path.is_file():
        abort(404)

    file_size = file_path.stat().st_size
    range_header = request.headers.get("Range")

    def _iter_range(start: int, length: int):
        remaining = length
        with open(file_path, "rb") as fh:
            fh.seek(start)
            while remaining > 0:
                data = fh.read(min(_CHUNK_SIZE, remaining))
                if not data:
                    break
                remaining -= len(data)
                yield data

    headers = {
        "Accept-Ranges": "bytes",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store",
    }
    if inline_filename:
        safe_disp = inline_filename.replace('"', "").replace("\r", "").replace("\n", "")
        headers["Content-Disposition"] = f'inline; filename="{safe_disp}"'

    if range_header:
        match = _RANGE_RE.match(range_header.strip())
        if match:
            start_str, end_str = match.groups()
            start = int(start_str) if start_str else 0
            end = int(end_str) if end_str else file_size - 1
            if start >= file_size or end < start:
                return Response(
                    status=416,
                    headers={"Content-Range": f"bytes */{file_size}"},
                )
            end = min(end, file_size - 1)
            length = end - start + 1
            headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"
            headers["Content-Length"] = str(length)
            return Response(
                _iter_range(start, length),
                status=206,
                mimetype=mime_type,
                headers=headers,
                direct_passthrough=True,
            )

    headers["Content-Length"] = str(file_size)
    return Response(
        _iter_range(0, file_size),
        status=200,
        mimetype=mime_type,
        headers=headers,
        direct_passthrough=True,
    )


def render_highlighted_code(file_path: Path, original_filename: str, max_bytes: int = 512 * 1024) -> tuple[str, str]:
    """Return (highlighted_html, pygments_css) for a text/code file."""
    with open(file_path, "rb") as fh:
        raw = fh.read(max_bytes + 1)
    truncated = len(raw) > max_bytes
    text = raw[:max_bytes].decode("utf-8", errors="replace")
    if truncated:
        text += "\n\n# ... preview truncated (file exceeds 512 KB) ..."

    try:
        lexer = get_lexer_for_filename(original_filename, stripall=False)
    except Exception:
        lexer = TextLexer()

    formatter = HtmlFormatter(style="monokai", linenos="table", cssclass="codehilite")
    return highlight(text, lexer, formatter), formatter.get_style_defs(".codehilite")

