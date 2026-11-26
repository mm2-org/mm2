"""Golden-file assertions: tests/golden/<name>.txt, recorded with --record.

Every space that immediately precedes a tab is written as the literal text
``\\x20`` (before recording and before comparing), because git's whitespace
check rejects "space before tab" in indents; the golden keeps the
information and every golden in the project is treated the same.  To keep
this injective, every backslash is first written as two backslashes, so
" <tab>" gives ``\\x20<tab>`` and a literal backslash followed by x20 and a
tab gives ``\\\\x20<tab>``.  (Text that went through normalize_text has
been doubled there already and is doubled again; each step is injective, so
the composition is too.)
"""
from __future__ import print_function

import difflib
import io
import os
import re

from mmtest import env



def golden_path(name):
    # Read at call time, so that the selftests can point it elsewhere.
    src = os.environ.get('MMTEST_SRC') or env.SRC
    return os.path.join(src, 'tests', 'golden', *(name + '.txt').split('/'))



def assert_golden(testcase, name, actual):
    path = golden_path(name)
    # Exactly one trailing newline (keeps the files clean for git).
    actual = actual.replace(u'\\', u'\\\\')
    actual = re.sub(u' +(?=\t)', lambda m: u'\\x20' * len(m.group(0)), actual)
    if actual.strip():
        actual = actual.rstrip(u'\n') + u'\n'
    if os.environ.get('MMTEST_RECORD') == '1':
        if not os.path.isdir(os.path.dirname(path)):
            os.makedirs(os.path.dirname(path))
        with io.open(path, 'w', encoding='utf-8', newline='\n') as fp:
            fp.write(actual)
        return
    if not os.path.exists(path):
        testcase.fail('golden file %s is missing; run with --record'
                      % path)
    with io.open(path, 'r', encoding='utf-8', newline='') as fp:
        expected = fp.read()
    if expected != actual:
        diff = u''.join(difflib.unified_diff(
            expected.splitlines(True), actual.splitlines(True),
            'golden/%s.txt' % name, 'actual'))
        testcase.fail(u'output differs from golden/%s.txt:\n%s'
                      % (name, diff))
