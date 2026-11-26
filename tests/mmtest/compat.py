"""Python 2/3 compatibility helpers for the tests."""
import sys

PY2 = sys.version_info[0] == 2

if PY2:
    text_type = unicode  # noqa: F821
else:
    text_type = str



def to_bytes(s, enc='utf-8'):
    if isinstance(s, bytes):
        return s
    return s.encode(enc)



def to_text(b, enc='utf-8', errors='strict'):
    if isinstance(b, text_type):
        return b
    return b.decode(enc, errors)
