"""One test per module file of the installed Mailman package.

The tests are generated when this module is imported, from the *.py files
under the install's Mailman/ directory, because some of them (Defaults.py,
mm_cfg.py) exist only in the install.  Each test imports its module in a
fresh interpreter, with the install's bin/ on the path and "import paths"
first, as the real scripts do, and with SyntaxWarning turned into an
error.  The failing list therefore shows which modules do not import yet.
Without an install (MMTEST_PREFIX unset) no test is defined.
"""
from __future__ import print_function

import os
import subprocess
import unittest

from mmtest import env

CODE = '''
import sys
sys.path.insert(0, %r)
import paths
import %s
'''



def module_names():
    """The dotted names of the modules under the install's Mailman/."""
    top = os.path.join(env.PREFIX, 'Mailman') if env.PREFIX else ''
    names = []
    if not os.path.isdir(top):
        return names
    for dirpath, dirnames, filenames in os.walk(top):
        dirnames[:] = [d for d in dirnames if d != '__pycache__']
        for fn in filenames:
            if not fn.endswith('.py'):
                continue
            rel = os.path.relpath(os.path.join(dirpath, fn), env.PREFIX)
            parts = rel[:-3].split(os.sep)
            if parts[-1] == '__init__':
                parts.pop()
            names.append('.'.join(parts))
    return sorted(names)



class ImportTest(unittest.TestCase):
    pass



def make_test(name):
    def test(self):
        code = CODE % (env.bin_path(''), name)
        child_env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
        proc = subprocess.Popen(
            [env.PYTHON, '-W', 'error::SyntaxWarning', '-c', code],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=child_env, universal_newlines=True)
        out, err = proc.communicate()
        if proc.returncode != 0:
            lines = err.strip().splitlines()
            self.fail(lines[-1] if lines else 'rc=%d' % proc.returncode)
    test.__name__ = 'test_import_' + name.replace('.', '_')
    return test


for _name in module_names():
    _test = make_test(_name)
    setattr(ImportTest, _test.__name__, _test)
