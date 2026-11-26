# -*- coding: utf-8 -*-
"""CLIBase: base class for the black-box tests of the bin/ tools.

The tools translate their messages into the language of the list and
convert them to the locale's charset (Mailman.i18n.tolocale), so setUp pins
LC_ALL to C.UTF-8 and fails clearly when that locale is missing.  Output
that is compared with a golden file goes to
tests/golden/bin/<golden_prefix><scenario>.txt.
"""
from __future__ import print_function

import os
import shutil
import subprocess
import tempfile

from mmtest import env
from mmtest.case import MailmanTestCase
from mmtest.compat import to_bytes
from mmtest.golden import assert_golden
from mmtest.mailflow import MailFlowMixin
from mmtest.normalize import normalize_text

_LOCALE_OK = []



def have_utf8_locale():
    """Whether C.UTF-8 can be set (probed once per process)."""
    if not _LOCALE_OK:
        e = dict(os.environ)
        e['LC_ALL'] = e['LANG'] = 'C.UTF-8'
        rc = subprocess.call(
            [env.PYTHON, '-c', 'import locale; '
             'locale.setlocale(locale.LC_ALL, "C.UTF-8")'],
            env=e, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        _LOCALE_OK.append(rc == 0)
    return _LOCALE_OK[0]



class CLIBase(MailFlowMixin, MailmanTestCase):
    golden_prefix = 'bin/'

    def setUp(self):
        super(CLIBase, self).setUp()
        if not have_utf8_locale():
            self.fail('the locale C.UTF-8 is not installed; these tests '
                      'run the tools with LC_ALL=C.UTF-8 (install it, e.g. '
                      'glibc-locales)')
        self.env['LC_ALL'] = 'C.UTF-8'
        self.env['LANG'] = 'C.UTF-8'
        self.tmpdir = tempfile.mkdtemp(prefix='mmtest-cli-')
        self.addCleanup(shutil.rmtree, self.tmpdir, True)

    def write(self, name, data):
        """A file with ``data`` (text is written as UTF-8); its path."""
        path = os.path.join(self.tmpdir, name)
        with open(path, 'wb') as f:
            f.write(to_bytes(data))
        return path

    def run_ok(self, *args, **kw):
        """Run a bin/ tool that must succeed quietly on stderr."""
        res = self.run_bin(*args, **kw)
        self.assert_ok(res)
        self.assertEqual(res.err, u'', 'stderr of %s' % (args,))
        return res

    def golden(self, name, text):
        assert_golden(self, self.golden_prefix + name, normalize_text(text))
