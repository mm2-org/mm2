"""Discover and run one test suite: python -m mmtest.runner --suite NAME.

unittest has no -k on Python 2.7, so the filtering is done here.
"""
from __future__ import print_function

import argparse
import os
import sys
import time
import unittest

TESTS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))



def _flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            for t in _flatten(item):
                yield t
        else:
            yield item



def class_id(test):
    cls = test.__class__
    return '%s.%s' % (cls.__module__, cls.__name__)



def load(suite_name, substr=None, classes=None):
    start = os.path.join(TESTS_DIR, suite_name)
    result = unittest.TestSuite()
    if not os.path.isdir(start):
        return result
    loader = unittest.TestLoader()
    found = loader.discover(start, pattern='test*.py',
                            top_level_dir=TESTS_DIR)
    for test in _flatten(found):
        if substr is not None and substr not in test.id():
            continue
        if classes is not None and class_id(test) not in classes:
            continue
        result.addTest(test)
    return result



class TimingResult(unittest.TextTestResult):
    """TextTestResult that adds up the seconds spent in each test class."""
    class_seconds = {}

    def startTest(self, test):
        self._t0 = time.time()
        unittest.TextTestResult.startTest(self, test)

    def stopTest(self, test):
        unittest.TextTestResult.stopTest(self, test)
        cid = class_id(test)
        self.class_seconds[cid] = self.class_seconds.get(cid, 0.0) + (
            time.time() - self._t0)



def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--suite', required=True)
    ap.add_argument('-k', dest='substr')
    ap.add_argument('-v', dest='verbose', action='store_true')
    ap.add_argument('--list-classes', action='store_true',
                    help='print "<class id> <test count>" lines and exit')
    ap.add_argument('--classes-file',
                    help='run only the classes listed in this file')
    ap.add_argument('--timings-out',
                    help='write "<class id> <seconds>" lines to this file')
    args = ap.parse_args(argv)
    classes = None
    if args.classes_file:
        with open(args.classes_file) as fp:
            classes = set(l.strip() for l in fp if l.strip())
    suite = load(args.suite, args.substr, classes)
    if args.list_classes:
        counts = {}
        for t in _flatten(suite):
            counts[class_id(t)] = counts.get(class_id(t), 0) + 1
        for cid in sorted(counts):
            print('%s %d' % (cid, counts[cid]))
        return 0
    if suite.countTestCases() == 0:
        print('no tests in suite %s' % args.suite)
        return 0
    result_class = TimingResult
    result_class.class_seconds = {}
    res = unittest.TextTestRunner(
        verbosity=2 if args.verbose else 1,
        resultclass=result_class).run(suite)
    if args.timings_out:
        with open(args.timings_out, 'w') as fp:
            for cid in sorted(result_class.class_seconds):
                fp.write('%s %.3f\n' % (cid, result_class.class_seconds[cid]))
    return 0 if res.wasSuccessful() else 1


if __name__ == '__main__':
    sys.exit(main())
