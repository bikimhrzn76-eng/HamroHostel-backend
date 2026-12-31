from pathlib import Path

from rest_framework import serializers

MAX_BYTES = 5 * 1024 * 1024
SIGNATURES = {".jpg": (b"\xff\xd8\xff",), ".jpeg": (b"\xff\xd8\xff",), ".png": (b"\x89PNG\r\n\x1a\n",), ".pdf": (b"%PDF",)}
CONTENT_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".pdf": "application/pdf"}


def check_upload(file, allow_pdf):
    """Checks the extension, the 5 MB limit and the real file signature. Returns the verified content type."""
    if file is None or not hasattr(file, "read"):
        raise serializers.ValidationError({"file": "Choose a file to upload."})
    ext = Path(file.name).suffix.lower()
    allowed = [".jpg", ".jpeg", ".png"] + ([".pdf"] if allow_pdf else [])
    if ext not in allowed:
        raise serializers.ValidationError({"file": "Upload a JPG, PNG or PDF file." if allow_pdf else "Upload a JPG or PNG image."})
    if file.size > MAX_BYTES:
        raise serializers.ValidationError({"file": "Each file must be 5 MB or smaller."})
    head = file.read(8)
    file.seek(0)
    if not any(head.startswith(sig) for sig in SIGNATURES[ext]):
        raise serializers.ValidationError({"file": f"This file is not a valid {ext.lstrip('.').upper()}."})
    return CONTENT_TYPES[ext]
