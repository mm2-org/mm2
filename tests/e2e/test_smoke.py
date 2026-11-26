from __future__ import print_function

import subprocess
import unittest

from mmtest import env
from mmtest.compat import to_text



def _run(args, cwd=None):
    p = subprocess.Popen(args, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, cwd=cwd)
    out, err = p.communicate()
    return p.returncode, to_text(out, errors='replace'), \
        to_text(err, errors='replace')



class SmokeTest(unittest.TestCase):
    def test_site_list_exists(self):
        rc, out, err = _run([env.PYTHON, env.bin_path('list_lists'), '-b'])
        self.assertEqual(rc, 0, err)
        self.assertIn('mailman', out.splitlines())

    def test_mm_cfg_is_test_config(self):
        code = ('from __future__ import print_function; import paths; '
                'from Mailman import mm_cfg; '
                'print(mm_cfg.SMTPHOST, '
                'mm_cfg.DMARC_ORGANIZATIONAL_DOMAIN_DATA_URL)')
        rc, out, err = _run([env.PYTHON, '-c', code],
                            cwd=env.bin_path(''))
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.strip(), '127.0.0.1 None')
