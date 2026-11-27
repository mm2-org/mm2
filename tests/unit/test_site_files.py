"""The bare-name import of a site's mm_cfg.py: "from Defaults import *".

Python 3 has no implicit relative import, so the package Mailman puts
its module Defaults into sys.modules under the bare name as well.  Every
test runs its code in a subprocess, because the modules are cached, with
the install's bin/ on the path and "import paths" first, as the real
scripts do.  A test that needs another mm_cfg.py builds a temporary
Mailman package of symlinks to the installed files plus its own
mm_cfg.py; the installed one is never touched.
"""
from __future__ import print_function

import os
import subprocess
import tempfile
import textwrap
import shutil
import unittest

from mmtest import env

PRELUDE = '''
import sys
sys.path.insert(0, %r)
import paths
''' % env.bin_path('')

# The text of mm_cfg.py.dist.in without its comments: the docstring, then
# the import, which is the layout of the mm_cfg.py of 2.1.5.
OLD_LAYOUT = '''\
"""This module contains your site-specific settings."""

###############################################
# Here's where we get the distributed defaults.

from Defaults import *

##################################################
# Put YOUR site-specific settings below this line.
'''

# Appended to a test's mm_cfg.py: count the runs of its body.
COUNT_RUNS = '''
import builtins
builtins.MM_CFG_RUNS = getattr(builtins, 'MM_CFG_RUNS', 0) + 1
'''



def run_python(code, prefix_dir=None):
    """Run code in a fresh interpreter and return its stdout, stripped.

    With prefix_dir, that directory goes first on sys.path after
    "import paths", so that its Mailman package is the one imported.
    """
    head = PRELUDE
    if prefix_dir:
        head += 'sys.path.insert(0, %r)\n' % prefix_dir
    proc = subprocess.run([env.PYTHON, '-c', head + textwrap.dedent(code)],
                          capture_output=True, text=True,
                          env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'))
    if proc.returncode != 0:
        raise AssertionError('rc=%d\n%s' % (proc.returncode, proc.stderr))
    return proc.stdout.strip()



class SiteFilesTest(unittest.TestCase):

    def site_with_mm_cfg(self, text):
        """Return a directory holding a Mailman package that is the
        installed one except for its mm_cfg.py, which has text."""
        top = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, top)
        pkg = os.path.join(top, 'Mailman')
        os.mkdir(pkg)
        real = os.path.join(env.PREFIX, 'Mailman')
        for name in os.listdir(real):
            if name in ('mm_cfg.py', '__pycache__') or name.endswith('.pyc'):
                continue
            os.symlink(os.path.join(real, name), os.path.join(pkg, name))
        with open(os.path.join(pkg, 'mm_cfg.py'), 'w') as fp:
            fp.write(text)
        return top

    def test_installed_mm_cfg_imports(self):
        out = run_python('''
            from Mailman import mm_cfg, Defaults
            print(mm_cfg.SMTPHOST, mm_cfg.DEFAULT_EMAIL_HOST ==
                  Defaults.DEFAULT_EMAIL_HOST, mm_cfg.__name__)
            ''')
        self.assertEqual(out, '127.0.0.1 True Mailman.mm_cfg')

    def test_defaults_is_one_module_under_both_names(self):
        out = run_python('''
            import Mailman
            import Defaults, Mailman.Defaults
            print(Defaults is Mailman.Defaults, Defaults.__name__,
                  Defaults.__spec__.name)
            ''')
        self.assertEqual(out, 'True Mailman.Defaults Mailman.Defaults')

    def test_the_package_alone_does_not_run_mm_cfg(self):
        out = run_python('''
            import Mailman
            print([n for n in ('Defaults', 'mm_cfg', 'Mailman.Defaults',
                               'Mailman.mm_cfg') if n in sys.modules])
            ''')
        self.assertEqual(out, "['Defaults', 'Mailman.Defaults']")

    def test_other_bare_names_are_not_served(self):
        out = run_python('''
            import Mailman
            for name in ('mm_cfg', 'Utils', 'no_such_module_xyz'):
                try:
                    __import__(name)
                except ImportError:
                    print(name, 'ImportError')
                else:
                    print(name, 'imported')
            ''')
        self.assertEqual(out.splitlines(), [
            'mm_cfg ImportError', 'Utils ImportError',
            'no_such_module_xyz ImportError'])

    def test_a_top_level_module_on_the_path_does_not_shadow_defaults(self):
        shadow = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, shadow)
        with open(os.path.join(shadow, 'Defaults.py'), 'w') as fp:
            fp.write('SHADOW = True\n')
        out = run_python('''
            sys.path.insert(0, %r)
            import Mailman, Defaults
            print(Defaults is Mailman.Defaults, hasattr(Defaults, 'SHADOW'))
            ''' % shadow)
        self.assertEqual(out, 'True False')

    def test_mm_cfg_of_2_1_5_layout_with_overrides_loads_once(self):
        top = self.site_with_mm_cfg(OLD_LAYOUT + COUNT_RUNS +
                                    textwrap.dedent('''
            DEFAULT_EMAIL_HOST = 'lists.example.org'
            SMTPPORT = 2525
            '''))
        out = run_python('''
            import builtins
            import Mailman.mm_cfg, Mailman.Defaults
            from Mailman import mm_cfg
            print(mm_cfg.__file__.startswith(%r), builtins.MM_CFG_RUNS)
            print(mm_cfg.DEFAULT_EMAIL_HOST, mm_cfg.SMTPPORT)
            print(Mailman.Defaults.DEFAULT_EMAIL_HOST)
            print(mm_cfg.VERSION == Mailman.Defaults.VERSION)
            ''' % top, prefix_dir=top)
        lines = out.splitlines()
        self.assertEqual(lines[:2], ['True 1', 'lists.example.org 2525'])
        self.assertNotEqual(lines[2], 'lists.example.org')
        self.assertEqual(lines[3], 'True')
        # the installed mm_cfg.py was not the one used and is unchanged
        with open(os.path.join(env.PREFIX, 'Mailman', 'mm_cfg.py')) as fp:
            self.assertNotIn('lists.example.org', fp.read())


if __name__ == '__main__':
    unittest.main()
