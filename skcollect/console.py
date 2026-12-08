"""Console setup that survives non-UTF-8 terminals.

Windows ships cp936 (Chinese) or cp1252 (Western) console encodings. Printing a
character the code page cannot represent raises ``UnicodeEncodeError`` and kills
the process — which is exactly what happened when this tool printed a Chinese
alert line on a cp1252 console. Escaping unrepresentable characters instead of
raising is the difference between "ugly output" and "crash".
"""

from __future__ import annotations

import sys


def setup() -> None:
    """Best effort: never raise from here, stdin/stdout may be captured or closed."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:  # pytest capture, StringIO, ...
            continue
        try:
            reconfigure(errors="backslashreplace")
        except (OSError, ValueError, AttributeError):
            continue
