"""Atomic page publish helpers shared by every synthesis page rewrite."""

from __future__ import annotations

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
        OSError: If the temp-file write or the atomic rename fails.
            Any sibling temp file is cleaned up first.
    """
    tmp_path = page_path.with_name(f".{page_path.name}.{os.getpid()}.tmp")
    try:
        tmp_path.write_text(markdown, encoding="utf-8")
        os.replace(tmp_path, page_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
