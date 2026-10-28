from functools import lru_cache

from smriti_backend.settings import get_settings
from smriti_backend.storage.base import InvalidKeyError, Storage
from smriti_backend.storage.local import LocalFileStorage

__all__ = ["InvalidKeyError", "LocalFileStorage", "Storage", "get_storage"]


@lru_cache
def get_storage() -> Storage:
    return LocalFileStorage(get_settings().storage_dir)
