from __future__ import print_function

import glob
import os
import pickle
import subprocess
import unittest

from mmtest import env

COVDIR = os.environ.get('MMTEST_COVERAGE_DIR')



class CoverageHookTest(unittest.TestCase):
    @unittest.skipUnless(COVDIR, 'MMTEST_COVERAGE_DIR is not set')
    def test_subprocess_is_recorded(self):
        rc = subprocess.call([env.PYTHON, env.bin_path('list_lists'), '-b'],
                             stdout=subprocess.PIPE)
        self.assertEqual(rc, 0)
        found = False
        for path in glob.glob(os.path.join(COVDIR, 'cov-*.pickle')):
            with open(path, 'rb') as fp:
                counts = pickle.load(fp)
            if any(fn.endswith('/bin/list_lists') for fn, _ in counts):
                found = True
        self.assertTrue(found, 'no recorded run of bin/list_lists')
