# -*- coding: utf-8 -*-
"""Tests of tests/tools/covreport.py, the coverage report."""
from __future__ import print_function

import io
import os
import pickle
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
COVREPORT = os.path.join(os.path.dirname(HERE), 'tools', 'covreport.py')



def write(root, rel, text):
    path = os.path.join(root, *rel.split('/'))
    if not os.path.isdir(os.path.dirname(path)):
        os.makedirs(os.path.dirname(path))
    with io.open(path, 'w', encoding='utf-8') as fp:
        fp.write(text)
    return path



class LcovTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)

    def test_lcov_names_the_source_files(self):
        src = os.path.join(self.tmp, 'src')
        prefix = os.path.join(self.tmp, 'inst')
        covdir = os.path.join(self.tmp, 'cov')
        code = u'x = 1\nif x:\n    y = 2\nelse:\n    y = 3\n'
        write(src, 'Mailman/Plain.py', code)
        write(src, 'Mailman/Made.py.in', code)
        write(src, 'bin/tool', code)
        plain = write(prefix, 'Mailman/Plain.py', code)
        write(prefix, 'Mailman/Made.py', code)
        write(prefix, 'Mailman/Local.py', code)
        write(prefix, 'bin/tool', code)
        os.makedirs(covdir)
        with open(os.path.join(covdir, 'cov-1.pickle'), 'wb') as fp:
            pickle.dump({(plain, 1): 3, (plain, 2): 1, (plain, 3): 1}, fp)
        out = os.path.join(self.tmp, 'out.lcov')
        subprocess.check_output([sys.executable, COVREPORT,
                                 '--prefix', prefix, '--coverage-dir', covdir,
                                 '--src', src, '--lcov', out])
        with io.open(out, encoding='utf-8') as fp:
            records = fp.read().split('end_of_record\n')
        self.assertEqual(records.pop(), '')
        by_name = dict((r.splitlines()[0], r.splitlines()[1:])
                       for r in records)
        self.assertEqual(sorted(by_name), ['SF:Mailman/Made.py.in',
                                           'SF:Mailman/Plain.py',
                                           'SF:bin/tool'])
        self.assertEqual(by_name['SF:Mailman/Plain.py'],
                         ['DA:1,1', 'DA:2,1', 'DA:3,1', 'DA:5,0',
                          'LF:4', 'LH:3'])
        self.assertEqual(by_name['SF:bin/tool'][-2:], ['LF:4', 'LH:0'])


if __name__ == '__main__':
    unittest.main()
