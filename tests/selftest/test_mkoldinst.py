# -*- coding: utf-8 -*-
"""Tests of tests/tools/mkoldinst.py, the snapshot generator (no Mailman
needed).  The generator is Python 3 only."""
from __future__ import print_function

import io
import os
import shutil
import sys
import tarfile
import tempfile
import unittest

from mmtest.compat import PY2

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(HERE, os.pardir, 'tools')
TOOL = os.path.join(TOOLS, 'mkoldinst.py')

mkoldinst = None
if not PY2:
    import importlib.util
    spec = importlib.util.spec_from_file_location('mkoldinst', TOOL)
    mkoldinst = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mkoldinst)



def write(path, text):
    d = os.path.dirname(path)
    if not os.path.isdir(d):
        os.makedirs(d)
    with io.open(path, 'w', encoding='utf-8') as f:
        f.write(text)



def read(path):
    with io.open(path, encoding='utf-8') as f:
        return f.read()



@unittest.skipIf(PY2, 'mkoldinst.py is Python 3 only')
class ShimTest(unittest.TestCase):
    def setUp(self):
        self.src = tempfile.mkdtemp(prefix='mkoldinst-test-')
        self.addCleanup(shutil.rmtree, self.src)

    def path(self, *parts):
        return os.path.join(self.src, *parts)

    def test_errors_shim(self):
        write(self.path('Mailman', 'Errors.py'),
              u'MMNeedApproval = "MMNeedApproval"\n'
              u'MMBadEmailError   =  "MMBadEmailError"\n'
              u'MMOther = "Different"\n'
              u'class MMOk(Exception): pass\n')
        self.assertIn('Errors', mkoldinst.apply_shims(self.src))
        self.assertEqual(
            read(self.path('Mailman', 'Errors.py')),
            u'class MMNeedApproval(Exception): pass\n'
            u'class MMBadEmailError(Exception): pass\n'
            u'MMOther = "Different"\n'
            u'class MMOk(Exception): pass\n')

    def test_quickexit_shim(self):
        write(self.path('Mailman', 'Utils.py'),
              u"quickexit = 'quickexit'\nx = 1\n")
        self.assertIn('quickexit', mkoldinst.apply_shims(self.src))
        self.assertEqual(read(self.path('Mailman', 'Utils.py')),
                         u'class quickexit(Exception): pass\nx = 1\n')

    def test_hold_classtype_shim(self):
        write(self.path('Mailman', 'Handlers', 'Hold.py'),
              u'if type(exc) is ClassType:\n    pass\n')
        self.assertIn('hold', mkoldinst.apply_shims(self.src))
        self.assertEqual(
            read(self.path('Mailman', 'Handlers', 'Hold.py')),
            u'if isinstance(exc, (ClassType, type)):\n    pass\n')

    def test_shims_skip_missing_patterns(self):
        self.assertEqual(mkoldinst.apply_shims(self.src), [])
        write(self.path('Mailman', 'Errors.py'), u'class X(Exception): pass\n')
        write(self.path('Mailman', 'Utils.py'), u'x = 1\n')
        self.assertEqual(mkoldinst.apply_shims(self.src), [])
        self.assertEqual(read(self.path('Mailman', 'Errors.py')),
                         u'class X(Exception): pass\n')

    def test_email_package_shim(self):
        for name in ('Message', 'Generator', 'Utils', 'base64MIME',
                     'MIMEText', '_parseaddr', 'quopriMIME'):
            write(self.path('pythonlib', 'email', name + '.py'), u'')
        self.assertIn('email', mkoldinst.apply_shims(self.src))
        self.assertEqual(
            read(self.path('pythonlib', 'email', 'message.py')),
            u'from email.Message import *\n')
        self.assertEqual(
            read(self.path('pythonlib', 'email', 'generator.py')),
            u'from email.Generator import *\n')
        self.assertEqual(
            read(self.path('pythonlib', 'email', 'utils.py')),
            u'from email.Utils import *\n')
        self.assertEqual(
            read(self.path('pythonlib', 'email', 'base64mime.py')),
            u'from email.base64MIME import *\n')
        self.assertEqual(sorted(os.listdir(self.path('pythonlib', 'email'))),
                         ['Generator.py', 'MIMEText.py', 'Message.py',
                          'Utils.py', '_parseaddr.py', 'base64MIME.py',
                          'base64mime.py', 'generator.py', 'message.py',
                          'quopriMIME.py', 'quoprimime.py', 'utils.py'])



@unittest.skipIf(PY2, 'mkoldinst.py is Python 3 only')
class HelpersTest(unittest.TestCase):
    def setUp(self):
        self.src = tempfile.mkdtemp(prefix='mkoldinst-test-')
        self.addCleanup(shutil.rmtree, self.src)

    def test_data_charset(self):
        write(os.path.join(self.src, 'Mailman', 'Defaults.py.in'),
              u"add_language('ru',    _('Russian'),             'koi8-r')\n"
              u"add_language('ja',    _('Japanese'),            "
              u"'euc-jp',      'ltr')\n"
              u"add_language('sr',    _('Serbian'),"
              u"             'utf-8',      'ltr')\n")
        self.assertEqual(mkoldinst.data_charset(self.src, 'ru'), 'koi8-r')
        self.assertEqual(mkoldinst.data_charset(self.src, 'ja'), 'euc-jp')
        self.assertEqual(mkoldinst.data_charset(self.src, 'sr'), 'utf-8')

    def test_manifest(self):
        path = os.path.join(self.src, 'x.MANIFEST.txt')
        info = {'release': '2.1.5', 'commit': 'bfcd71ec', 'data_version': 98,
                'shims': ['quickexit', 'Errors'], 'skipped': []}
        mkoldinst.write_manifest(
            path, info, [('lists/b/config.pck', 20), ('archives/a', 3)])
        lines = read(path).splitlines()
        self.assertEqual(lines[:5], [
            'release: 2.1.5', 'commit: bfcd71ec', 'data_version: 98',
            'shims: Errors, quickexit', 'skipped:'])
        self.assertEqual(lines[-2:], ['archives/a 3', 'lists/b/config.pck 20'])
        self.assertTrue(read(path).endswith('\n'))



def scenario_module():
    """tests/tools/oldinst_scenario.py runs inside old releases under
    Python 2.7 and is imported by the generator under Python 3."""
    sys.path.insert(0, TOOLS)
    try:
        import oldinst_scenario
    finally:
        sys.path.remove(TOOLS)
    return oldinst_scenario



class ScenarioTextTest(unittest.TestCase):
    def test_scenario_text_encodes(self):
        sc = scenario_module()
        self.assertTrue(sc.RUSSIAN)
        for key, text in sorted(sc.RUSSIAN.items()):
            for charset in ('koi8-r', 'utf-8'):
                self.assertIsInstance(text.encode(charset), bytes, key)
        self.assertTrue(sc.RUSSIAN['description'].encode('koi8-r')
                        .startswith(u'Русский'.encode('koi8-r')))
        self.assertTrue(sc.RUSSIAN['description'].encode('koi8-r')
                        .startswith(b'\xf2\xd5\xd3\xd3\xcb\xc9\xca'))

    def test_member_names_encode_in_their_language(self):
        sc = scenario_module()
        # Names go through Utils.canonstr() in the member's language,
        # which falls back from us-ascii to iso-8859-1.
        charsets = {'ru': 'koi8-r', 'de': 'iso-8859-1', 'ja': 'euc-jp',
                    'en': 'us-ascii'}
        for listname, members in sorted(sc.MEMBERS.items()):
            lang = sc.LIST_LANGUAGE[listname]
            for m in members:
                name = m[1]
                cs = charsets[m[2] or lang]
                if cs == 'us-ascii':
                    cs = 'iso-8859-1'
                name.encode(cs)



@unittest.skipIf(PY2, 'mkoldinst.py is Python 3 only')
class GeneratorHelpersTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='mkoldinst-test-')
        self.addCleanup(shutil.rmtree, self.dir)

    def test_config_text_is_ascii_python2_bytes(self):
        text = mkoldinst.config_text(
            [('description', u'Русский'), ('n', 3), ('flag', False),
             ('rules', [(u"it's", 7, False)])], 'koi8-r')
        self.assertEqual(
            text,
            "description = '\\xf2\\xd5\\xd3\\xd3\\xcb\\xc9\\xca'\n"
            "n = 3\nflag = False\n"
            "rules = [('it\\x27s', 7, False,)]\n")

    def test_stale_configure(self):
        self.assertTrue(mkoldinst._stale(self.dir))
        write(os.path.join(self.dir, 'configure'), u'')
        self.assertFalse(mkoldinst._stale(self.dir))

    def test_tarball_is_reproducible(self):
        var = os.path.join(self.dir, 'var')
        for name in ('qfiles/in/b', 'lists/x/b', 'lists/x/a', 'data/z'):
            write(os.path.join(var, name), u'1')
        outs = []
        for n in (1, 2):
            out = os.path.join(self.dir, '%d.tar.gz' % n)
            mkoldinst.make_tarball(var, out)
            with open(out, 'rb') as f:
                outs.append(f.read())
        self.assertEqual(outs[0], outs[1])
        self.assertEqual(outs[0][4:8], b'\0\0\0\0')
        with tarfile.open(os.path.join(self.dir, '1.tar.gz')) as tar:
            self.assertEqual(tar.getnames(), [
                'data', 'data/z', 'lists', 'lists/x', 'lists/x/a',
                'lists/x/b', 'qfiles', 'qfiles/in', 'qfiles/in/b'])

    def test_build_uses_the_given_python(self):
        # build() configures the release for --python; stop it at "make".
        src = os.path.join(self.dir, 'src')
        os.makedirs(src)
        write(os.path.join(src, 'configure'), u'')
        commands = []

        def run(cmd, cwd, log, env=None, check=True):
            commands.append(cmd)
            if cmd[0] == 'make':
                raise mkoldinst.BuildError('stop')
            return 0
        self.addCleanup(setattr, mkoldinst, 'run', mkoldinst.run)
        mkoldinst.run = run
        self.addCleanup(setattr, mkoldinst, 'is_py3', mkoldinst.is_py3)
        mkoldinst.is_py3 = lambda python: False
        self.assertRaises(mkoldinst.BuildError, mkoldinst.build, src,
                          os.path.join(self.dir, 'inst'), None,
                          '/opt/py27/bin/python')
        self.assertEqual(commands[0][0], './configure')
        self.assertIn('--with-python=/opt/py27/bin/python', commands[0])
        self.assertEqual(mkoldinst.DEFAULT_PYTHON, '/usr/bin/python2')

    def test_python3_port_shims(self):
        # Only with py3, and only the lines they are for.
        src = os.path.join(self.dir, 'src')
        files = {
            ('Mailman', 'mm_cfg.py.dist.in'):
                u'  from Defaults import *\nfrom Defaults import *\n',
            ('Mailman', 'Defaults.py.in'): u'from Version import *\n',
            ('Mailman', 'htmlformat.py'): u'from mm_cfg import MAILMAN_URL\n',
            ('Mailman', 'Archiver', 'Archiver.py'):
                u'        if not txt.startswith(unixfrom):\n',
            ('bin', 'withlist'): u'sys.exitfunc = atexit\n',
        }
        for parts, text in files.items():
            os.makedirs(os.path.join(src, *parts[:-1]), exist_ok=True)
            write(os.path.join(src, *parts), text)
        self.assertEqual(mkoldinst.apply_shims(src), [])
        self.assertEqual(sorted(mkoldinst.apply_shims(src, py3=True)),
                         ['archive', 'imports', 'withlist'])

        def read(*parts):
            with io.open(os.path.join(src, *parts), encoding='utf-8') as f:
                return f.read()
        self.assertEqual(read('Mailman', 'mm_cfg.py.dist.in'),
                         u'  from Defaults import *\n'
                         u'from Mailman.Defaults import *\n')
        self.assertEqual(read('Mailman', 'Defaults.py.in'),
                         u'from Mailman.Version import *\n')
        self.assertEqual(read('Mailman', 'htmlformat.py'),
                         u'from Mailman.mm_cfg import MAILMAN_URL\n')
        self.assertEqual(read('Mailman', 'Archiver', 'Archiver.py'),
                         u'        if unixfrom and not '
                         u'txt.startswith(unixfrom):\n')
        self.assertEqual(read('bin', 'withlist'),
                         u'import atexit as _atexit\n'
                         u'_atexit.register(atexit)\n')

    def test_bad_revision_is_a_build_error(self):
        os.makedirs(os.path.join(self.dir, 'src'))
        self.assertRaises(mkoldinst.BuildError, mkoldinst.export,
                          'no-such-revision-xyz', os.path.join(self.dir,
                                                               'src'))
