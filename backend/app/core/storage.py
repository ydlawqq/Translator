"""Document storage abstraction: local filesystem for dev, S3-compatible for prod.

Files are never stored in PostgreSQL (see instruction.md section 12).
"""
from __future__ import annotations

import hashlib
import logging
import shutil
import uuid
from pathlib import Path

from app.core.config import get_settings

logger = logging.getLogger(__name__)


class StorageError(Exception):
    pass


class LocalStorage:
    """Layout: <root>/papers/<arxiv_id>/..., <root>/translations/<task_id>/..."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _safe_join(self, *parts: str) -> Path:
        """Join path parts with path-traversal protection."""
        full = self.root.joinpath(*parts).resolve()
        if not full.is_relative_to(self.root):
            raise StorageError("Path traversal detected")
        return full

    def paper_dir(self, arxiv_id: str) -> Path:
        safe_id = self._sanitize_id(arxiv_id)
        return self._safe_join("papers", safe_id)

    def translation_dir(self, task_id: str) -> Path:
        safe_id = self._sanitize_id(task_id)
        return self._safe_join("translations", safe_id)

    @staticmethod
    def _sanitize_id(identifier: str) -> str:
        return "".join(c for c in identifier if c.isalnum() or c in "-._")

    def write(self, parts: list[str], data: bytes) -> Path:
        target = self._safe_join(*parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return target

    def write_stream(self, parts: list[str], stream) -> tuple[Path, int]:
        import httpx

        target = self._safe_join(*parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        size = 0
        with target.open("wb") as fh:
            for chunk in stream:
                fh.write(chunk)
                size += len(chunk)
                if size > get_settings().max_download_size:
                    fh.close()
                    target.unlink(missing_ok=True)
                    raise StorageError("Downloaded file exceeds size limit")
        return target, size

    def read_bytes(self, parts: list[str]) -> bytes:
        target = self._safe_join(*parts)
        return target.read_bytes()

    def exists(self, parts: list[str]) -> bool:
        return self._safe_join(*parts).exists()

    def list_dir(self, parts: list[str]) -> list[Path]:
        target = self._safe_join(*parts)
        if not target.exists():
            return []
        return sorted(target.iterdir())

    def remove_dir(self, parts: list[str]) -> None:
        target = self._safe_join(*parts)
        if target.exists():
            shutil.rmtree(target)

    def file_size(self, parts: list[str]) -> int:
        return self._safe_join(*parts).stat().st_size


def get_storage() -> LocalStorage:
    settings = get_settings()
    if settings.storage.type == "s3":
        # S3 support is a production option; for the MVP we fall back with a clear error.
        raise StorageError(
            "S3 storage is configured but not available in this build. Use STORAGE_TYPE=local."
        )
    return LocalStorage(settings.storage.path)


def new_task_id() -> str:
    return str(uuid.uuid4())


def content_hash(data: str | bytes) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()
