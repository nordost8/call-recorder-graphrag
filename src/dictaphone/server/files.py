"""Range-aware audio responses."""

from __future__ import annotations

from pathlib import Path

from fastapi import Request
from fastapi.responses import FileResponse, Response

_MEDIA = {
    ".wav": "audio/wav",
    ".opus": "audio/ogg",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
}


def media_type_for(path: Path) -> str:
    """Best-effort content type for a session audio file."""
    return _MEDIA.get(path.suffix.lower(), "application/octet-stream")


def parse_byte_range(header: str, size: int) -> tuple[int, int]:
    """Parse a single ``bytes=`` range. Raises ValueError when it cannot be satisfied."""
    if size <= 0 or not header.startswith("bytes="):
        raise ValueError("unsatisfiable range")
    spec = header.removeprefix("bytes=").split(",", 1)[0].strip()
    if "-" not in spec:
        raise ValueError("unsatisfiable range")
    start_text, end_text = spec.split("-", 1)
    if start_text == "":
        if not end_text.isdigit() or int(end_text) <= 0:
            raise ValueError("unsatisfiable range")
        length = int(end_text)
        start = max(0, size - length)
        return start, size - 1
    if not start_text.isdigit() or (end_text != "" and not end_text.isdigit()):
        raise ValueError("unsatisfiable range")
    start = int(start_text)
    end = int(end_text) if end_text else size - 1
    if start < 0 or start >= size or end < start:
        raise ValueError("unsatisfiable range")
    return start, min(end, size - 1)


def audio_response(path: Path, request: Request) -> Response:
    """Return the file, honouring a single Range header."""
    size = path.stat().st_size
    media = media_type_for(path)
    header = request.headers.get("range")
    if header is None:
        return FileResponse(path, media_type=media, headers={"Accept-Ranges": "bytes"})
    try:
        start, end = parse_byte_range(header, size)
    except ValueError:
        return Response(
            status_code=416,
            headers={"Content-Range": f"bytes */{size}", "Accept-Ranges": "bytes"},
        )
    length = end - start + 1
    with path.open("rb") as handle:
        handle.seek(start)
        payload = handle.read(length)
    return Response(
        content=payload,
        status_code=206,
        media_type=media,
        headers={
            "Accept-Ranges": "bytes",
            "Content-Range": f"bytes {start}-{end}/{size}",
            "Content-Length": str(len(payload)),
        },
    )
