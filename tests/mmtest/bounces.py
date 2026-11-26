# -*- coding: utf-8 -*-
"""The sample bounces under tests/bounces/ and how to aim them at a list."""
from __future__ import print_function

import io
import os
import re

from mmtest import env
from mmtest.mailflow import HOST

BOUNCES = 'test-bounces@' + HOST   # the bounces address of the list "test"

_HEADER_END = re.compile(br'\r?\n\r?\n')



def sample_bytes(filename):
    with io.open(os.path.join(env.SRC, 'tests', 'bounces', filename),
                 'rb') as f:
        return f.read()



def rewrite(raw, to, addr=None, member=None):
    """Point a sample bounce at ``to`` and, when given, make it be about
    ``member`` instead of ``addr``."""
    mo = _HEADER_END.search(raw)
    head, rest = raw[:mo.start()], raw[mo.start():]
    to_line = b'To: ' + to.encode('ascii')
    # The first To: header, with its continuation lines.
    head, n = re.subn(br'(?im)^To:.*(?:\r?\n[ \t].*)*', lambda m: to_line,
                      head, count=1)
    if not n:
        head += b'\n' + to_line
    raw = head + rest
    if addr is not None:
        raw, n = re.subn(re.escape(addr.encode('ascii')),
                         lambda m: member.encode('ascii'), raw,
                         flags=re.I)
        assert n, 'address %s not found' % addr
    return raw
