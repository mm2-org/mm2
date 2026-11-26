# -*- coding: utf-8 -*-
import io
import os
import shutil
import tempfile
import unittest

from mmtest.golden import assert_golden, golden_path



class GoldenTest(unittest.TestCase):
    NAME = u'_selftest/x'

    def setUp(self):
        saved = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(),
                                 os.environ.update(saved)))
        # Record into a scratch tree, never into tests/golden/.
        tmp = tempfile.mkdtemp(prefix='mmtest-golden-')
        self.addCleanup(shutil.rmtree, tmp)
        os.environ['MMTEST_SRC'] = tmp
        os.environ.pop('MMTEST_RECORD', None)
        self.path = golden_path(self.NAME)

    def recorded(self, text):
        os.environ['MMTEST_RECORD'] = '1'
        assert_golden(self, self.NAME, text)
        os.environ.pop('MMTEST_RECORD')
        with io.open(self.path, encoding='utf-8', newline='') as fp:
            return fp.read()

    def assert_differs(self, text):
        with self.assertRaises(AssertionError) as cm:
            assert_golden(self, self.NAME, text)
        return cm.exception.args[0]

    def test_golden_record_then_compare(self):
        self.assertIn('--record', self.assert_differs(u'one\n'))
        self.assertEqual(self.recorded(u'one\ngr\xfc\xdfe\n'),
                         u'one\ngr\xfc\xdfe\n')
        assert_golden(self, self.NAME, u'one\ngr\xfc\xdfe\n')
        msg = self.assert_differs(u'one\ntwo\n')
        self.assertIn(u'-gr\xfc\xdfe', msg)
        self.assertIn(u'+two', msg)

    def test_space_before_tab_is_written_as_x20(self):
        self.assertEqual(self.recorded(u'a  \tb\n \tc\n\td e\n'),
                         u'a\\x20\\x20\tb\n\\x20\tc\n\td e\n')
        assert_golden(self, self.NAME, u'a  \tb\n \tc\n\td e\n')
        # A different number of spaces is a difference.
        self.assert_differs(u'a\tb\n \tc\n\td e\n')

    def test_escape_is_injective(self):
        bs = u'\\'
        cases = [u'a \tb', u'a' + bs + u'x20\tb', u'a' + bs + u' \tb',
                 u'a' + bs + bs + u'x20\tb', u'a' + bs + bs + u' \tb',
                 u'a' + bs, u'a' + bs + bs]
        outs = [self.recorded(c + u'\n') for c in cases]
        self.assertEqual(len(set(outs)), len(cases), outs)
        self.assertEqual(outs[0], u'a' + bs + u'x20\tb\n')
        self.assertEqual(outs[1], u'a' + bs * 2 + u'x20\tb\n')
        # Comparing uses the same escaping.
        assert_golden(self, self.NAME, cases[-1] + u'\n')
        self.assert_differs(cases[0] + u'\n')


if __name__ == '__main__':
    unittest.main()
