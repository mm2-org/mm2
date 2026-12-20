# -*- coding: utf-8 -*-
"""Fixtures of the unit tests: the same non-ASCII words in several encodings,
raw messages and a base class for the handler and archiver tests.

Messages are written as bytes, the way a queue runner reads them, and
parsed with Mailman's own message class and the email package Mailman
itself imports (available after Mailman's path set-up).
"""
from __future__ import print_function

import io
import os
import time

from unit.base import UnitTestCase

# The same word (Jörg) in the three forms an API can be handed today.
JOERG_UTF8 = b'J\xc3\xb6rg'
JOERG_LATIN1 = b'J\xf6rg'
JOERG_TEXT = u'J\xf6rg'
# Hiragana "ko n" as EUC-JP bytes (the charset of the ja language), as
# ISO-2022-JP bytes and as text.
KONN_EUCJP = b'\xa4\xb3\xa4\xf3'
KONN_JIS = b'\x1b$B$3$s\x1b(B'
KONN_TEXT = u'こん'
PNG = b'\x89PNG\r\n\x1a\n\x00\x01'
PNG_B64 = b'iVBORw0KGgoAAQ==\n'



def mime_raw(headers, body, ctype=None, cte=None, extra=()):
    """Return a raw message of byte strings: headers is a list of lines."""
    lines = [b'From: author@example.com', b'To: u@localhost.localdomain',
             b'Subject: test', b'Message-ID: <fixture@example.com>',
             b'Date: Sun, 15 Jan 2023 10:00:00 +0000']
    lines.extend(headers)
    if ctype is not None:
        lines.append(b'MIME-Version: 1.0')
        lines.append(b'Content-Type: ' + ctype)
    if cte is not None:
        lines.append(b'Content-Transfer-Encoding: ' + cte)
    lines.extend(extra)
    return b'\n'.join(lines) + b'\n\n' + body



def multipart_raw(parts, headers=(), ctype=b'multipart/mixed'):
    """Return a raw multipart message; parts are (header lines, body)."""
    body = []
    for hdrs, content in parts:
        body.append(b'--BOUNDARY\n' + b'\n'.join(hdrs) + b'\n\n' + content)
    body = b'\n'.join(body) + b'\n--BOUNDARY--\n'
    return mime_raw(list(headers), body,
                    ctype + b'; boundary="BOUNDARY"')



class MessageTestCase(UnitTestCase):
    """Parses raw messages with Mailman's message class."""

    def setUp(self):
        UnitTestCase.setUp(self)
        # Archive pages and attachment directories hold local dates.
        self.setenv('TZ', 'UTC')
        time.tzset()
        self.addCleanup(time.tzset)
        import email
        import email.header
        from Mailman import Message, mm_cfg
        from Mailman.Logging.Syslog import syslog
        # Log files are opened lazily and kept; start from the clean var/.
        syslog.close()
        self.addCleanup(syslog.close)
        self.email = email
        self.Message = Message
        self.mm_cfg = mm_cfg

    def parse(self, raw):
        if isinstance(raw, bytes):
            return self.Message.message_from_bytes(raw)
        return self.Message.message_from_string(raw)

    def speak(self, lang):
        """Make the list speak lang, as a queue runner does for it."""
        from Mailman import i18n
        self.addCleanup(i18n.set_translation, i18n.get_translation())
        i18n.set_language(lang)
        self.mlist.preferred_language = lang
        return self.mlist

    def error_log(self):
        """The text of the error log written so far."""
        from mmtest import env
        from Mailman.Logging.Syslog import syslog
        syslog.close()
        with io.open(os.path.join(env.VAR, 'logs', 'error'),
                     encoding='utf-8', errors='replace') as fp:
            return fp.read()

    def parts(self, msg):
        """The (content type, charset) of every part, depth first."""
        return [(p.get_content_type(), p.get_content_charset())
                for p in msg.walk()]

    def decoded_headers(self, value):
        """The decoded (bytes, charset) pairs of an RFC 2047 header."""
        import email.header
        return email.header.decode_header(value)
