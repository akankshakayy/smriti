"""Storage interface. All file access in Smriti goes through this, never raw paths.

Keys are relative, slash-separated names such as "meetings/42/audio/mic.wav".
Implementations decide where the bytes live (local disk today, object storage later).
"""

from typing import BinaryIO, Protocol


class InvalidKeyError(ValueError):
    """The key is empty, absolute, or tries to escape the storage root."""


class Storage(Protocol):
    def save(self, key: str, data: bytes | BinaryIO, *, overwrite: bool = False) -> None:
        """Store `data` under `key`.

        Raises FileExistsError if the key exists and `overwrite` is False: stored
        originals (audio, raw ASR output) are immutable unless the caller opts in.
        """
        ...

    def open(self, key: str) -> BinaryIO:
        """Open `key` for binary reading. Raises FileNotFoundError if missing."""
        ...

    def delete(self, key: str) -> None:
        """Delete `key`. Raises FileNotFoundError if missing."""
        ...

    def exists(self, key: str) -> bool: ...

    def delete_prefix(self, prefix: str) -> int:
        """Delete every key under `prefix` (a folder-like key ending in "/"), e.g.
        everything of one deleted meeting. Returns how many were deleted; 0 when
        nothing is there (so it is safe to repeat)."""
        ...
