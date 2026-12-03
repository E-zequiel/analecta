"""Atomic page publish helpers shared by every synthesis page rewrite."""

from __future__ import annotations

import contextlib
import os
from pathlib import Path


def publish_page_atomic(page_path: Path, markdown: str) -> None:
    """Publish *markdown* to *page_path* through an atomic rename.

    Writes the complete markdown to a sibling temporary file named
    ``.{name}.{pid}.tmp`` (dot-prefixed so it stays out of vault
    listings), then publishes it with a single ``os.replace`` — bound
    through the ``os`` module attribute, never ``from os import
    replace`` — so a reader never observes a half-written page and the
    injection seam used by the crash-window tests holds.

    The temporary file is cleaned up when any exception escapes the
    publish, not only ``OSError`` (S2): a ``UnicodeEncodeError`` from
    ``write_text`` with lone surrogates, or any other failure raised
    mid-publish, must not leave an orphaned ``.tmp`` next to the page.
    The original exception propagates after the cleanup.

    Args:
        page_path: Final destination path of the page.
        markdown: Complete page markdown to publish.

    Raises:
        Whatever the publish raised, unchanged after the cleanup:
        ``OSError`` when the temp-file write or the atomic rename
        fails, but also any other failure raised mid-publish — a
        ``UnicodeEncodeError`` from ``write_text`` with lone
        surrogates, a ``RuntimeError`` from an injected seam, etc.
        The sibling temp file is cleaned up first; a cleanup failure
        (``PermissionError`` on the ``unlink``) is suppressed so it
        never masks the original exception.
    """
    tmp_path = page_path.with_name(f".{page_path.name}.{os.getpid()}.tmp")
    try:
        tmp_path.write_text(markdown, encoding="utf-8")
        os.replace(tmp_path, page_path)
    except BaseException:
        # R3/R4-001: the cleanup must never mask the original publish
        # exception. ``unlink`` is an OS call, so only ``OSError`` is
        # plausible here — anything else escapes and stops the caller.
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise
