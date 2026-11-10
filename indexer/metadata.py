from datetime import datetime, timezone
from pathlib import Path
import hashlib

from .models import DocumentMetadata


def metadata_for_file(path: Path, vault_root: Path, user_id: str | None = None) -> DocumentMetadata:
    stat = path.stat()
    resolved_root = vault_root.resolve()
    resolved_path = path.resolve()
    if not resolved_path.is_relative_to(resolved_root):
        raise ValueError(f"File {path} is not contained within the configured vault root {vault_root}")
    relative_path = resolved_path.relative_to(resolved_root).as_posix()
    if user_id is not None:
        documents_root = (resolved_root / "documents").resolve()
        if resolved_path.is_relative_to(documents_root):
            relative_path = resolved_path.relative_to(documents_root).as_posix()
            source_path = f"users/{user_id}/documents/{relative_path}"
        else:
            source_path = f"users/{user_id}/{relative_path}"
    else:
        source_path = relative_path
    document_id = hashlib.sha256(source_path.encode("utf-8")).hexdigest()[:24]
    return DocumentMetadata(
        document_id=document_id,
        filename=path.name,
        file_type=path.suffix.lower().lstrip("."),
        source_path=source_path,
        file_size=stat.st_size,
        created_at=datetime.fromtimestamp(stat.st_ctime, tz=timezone.utc),
        updated_at=datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc),
    )