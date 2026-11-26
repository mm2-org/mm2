# -*- coding: utf-8 -*-
"""Fixtures of the unit tests: the same non-ASCII words in several
encodings."""
from __future__ import print_function

# The same word (Jörg) in the three forms an API can be handed today.
JOERG_UTF8 = b'J\xc3\xb6rg'
JOERG_LATIN1 = b'J\xf6rg'
JOERG_TEXT = u'J\xf6rg'
# Hiragana "ko n" as EUC-JP bytes (the charset of the ja language) and as
# text.
KONN_EUCJP = b'\xa4\xb3\xa4\xf3'
KONN_TEXT = u'こん'
