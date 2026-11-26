"""Discover and run one test suite: python -m mmtest.runner --suite NAME.

unittest has no -k on Python 2.7, so the filtering is done here.
"""
from __future__ import print_function

import argparse
import os
import sys
import unittest

TESTS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))



def _flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            for t in _flatten(item):
                yield t
        else:
            yield item



def load(suite_name, substr=None):
    start = os.path.join(TESTS_DIR, suite_name)
    result = unittest.TestSuite()
    if not os.path.isdir(start):
        return result
    loader = unittest.TestLoader()
    found = loader.discover(start, pattern='test*.py',
                            top_level_dir=TESTS_DIR)
    for test in _flatten(found):
        if substr is None or substr in test.id():
            result.addTest(test)
    return result



def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--suite', required=True)
    ap.add_argument('-k', dest='substr')
    ap.add_argument('-v', dest='verbose', action='store_true')
    args = ap.parse_args(argv)
    suite = load(args.suite, args.substr)
    if suite.countTestCases() == 0:
        print('no tests in suite %s' % args.suite)
        return 0
    res = unittest.TextTestRunner(
        verbosity=2 if args.verbose else 1).run(suite)
    return 0 if res.wasSuccessful() else 1


if __name__ == '__main__':
    sys.exit(main())
