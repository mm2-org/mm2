"""Discover and run one test suite: python -m mmtest.runner --suite NAME.

unittest has no -k on Python 2.7, so the filtering is done here.
"""
from __future__ import print_function

import argparse
import os
import signal
import sys
import time
import traceback
import unittest

from mmtest.failing import read_list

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



def load_error(modname, text):
    def test_load(self):
        raise AssertionError(text)
    cls = type('LoadError', (unittest.TestCase,), {'test_load': test_load})
    cls.__module__ = modname
    return cls('test_load')



def load(suite_name, substr=None, classes=None, skip=()):
    result = unittest.TestSuite()
    if suite_name == 'legacy':
        # The legacy tests import each other by bare names, from TESTS_DIR
        # (and bin/ of the install, for `import paths`).
        if TESTS_DIR not in sys.path:
            sys.path.insert(0, TESTS_DIR)
        import testall
        found = unittest.TestSuite()
        for modname in testall.MODULES:
            # A module that cannot be imported (a Mailman module that is
            # not ported yet) is one failing test, test_<name>.LoadError.
            try:
                mod = __import__('test_' + modname)
                found.addTest(mod.suite())
            except Exception:
                found.addTest(load_error('test_' + modname,
                                         traceback.format_exc()))
    else:
        start = os.path.join(TESTS_DIR, suite_name)
        if not os.path.isdir(start):
            return result
        loader = unittest.TestLoader()
        found = loader.discover(start, pattern='test*.py',
                                top_level_dir=TESTS_DIR)
    for test in _flatten(found):
        if substr is not None and substr not in test.id():
            continue
        if test.id() in skip:
            continue
        if classes is not None and class_id(test) not in classes:
            continue
        result.addTest(test)
    return result



class TestTimeout(BaseException):
    # Not an Exception: a test or helper that catches Exception must not
    # swallow it, because the alarm fires only once.
    pass



def _on_alarm(signum, frame):
    raise TestTimeout('timed out after %d seconds' %
                      TimingResult.test_timeout)



class TimingResult(unittest.TextTestResult):
    """TextTestResult that adds up the seconds spent in each test class.

    It also records the outcome of every test, ends a test that takes
    longer than test_timeout seconds (0: never) with an error, and treats
    the ids in `listed` as expected to fail: their failure is an expected
    failure and their success an unexpected one.
    """
    class_seconds = {}
    test_timeout = 0
    listed = frozenset()
    outcomes = {}
    listed_passes = []

    def startTest(self, test):
        self._t0 = time.time()
        unittest.TextTestResult.startTest(self, test)
        if self.test_timeout:
            signal.signal(signal.SIGALRM, _on_alarm)
            signal.alarm(self.test_timeout)

    def _record(self, test, outcome):
        # A failure in tearDown after a failure in the test stays 'fail'.
        if self.outcomes.get(test.id()) != 'fail':
            self.outcomes[test.id()] = outcome

    def _bad(self, test, err, base):
        self._record(test, 'fail')
        if test.id() in self.listed:
            self.addExpectedFailure(test, err)
        else:
            base(self, test, err)

    def addFailure(self, test, err):
        self._bad(test, err, unittest.TextTestResult.addFailure)

    def addError(self, test, err):
        self._bad(test, err, unittest.TextTestResult.addError)

    def addSubTest(self, test, subtest, err):
        # Python 3 only.  A failing subtest fails its test.
        if err is not None:
            self._record(test, 'fail')
            if test.id() in self.listed:
                self.expectedFailures.append(
                    (subtest, self._exc_info_to_string(err, test)))
                return
        unittest.TextTestResult.addSubTest(self, test, subtest, err)

    def addSuccess(self, test):
        failed = self.outcomes.get(test.id()) == 'fail'
        self._record(test, 'pass')
        if test.id() in self.listed and not failed:
            self.listed_passes.append(test.id())
            self.addUnexpectedSuccess(test)
        else:
            unittest.TextTestResult.addSuccess(self, test)

    def addSkip(self, test, reason):
        self._record(test, 'skip')
        unittest.TextTestResult.addSkip(self, test, reason)

    def addExpectedFailure(self, test, err):
        # Also called by @expectedFailure, which is not a pass: the test
        # failed, as it declares itself to.  (A listed test that fails
        # comes here from _bad, with 'fail' recorded already.)
        self.outcomes.setdefault(test.id(), 'xfail')
        unittest.TextTestResult.addExpectedFailure(self, test, err)

    def addUnexpectedSuccess(self, test):
        self.outcomes.setdefault(test.id(), 'pass')
        unittest.TextTestResult.addUnexpectedSuccess(self, test)

    def stopTest(self, test):
        if self.test_timeout:
            signal.alarm(0)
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
                    help='print "<class id> <test count>" lines for the tests '
                    'that would run (--skip-listed applies) and exit')
    ap.add_argument('--classes-file',
                    help='run only the classes listed in this file')
    ap.add_argument('--timings-out',
                    help='write "<class id> <seconds>" lines to this file')
    ap.add_argument('--failing-list', metavar='FILE',
                    help='ids of the tests that are expected to fail; the '
                    'exit status is 0 only if no other test failed and '
                    'none of them passed')
    ap.add_argument('--skip-listed', action='store_true',
                    help='do not run the tests of --failing-list')
    ap.add_argument('--outcomes-out', metavar='FILE',
                    help='write "<id>\\t<pass|fail|xfail|skip>" lines to '
                    'this file; xfail is a test that failed as its own '
                    '@expectedFailure says')
    ap.add_argument('--test-timeout', type=int, default=0, metavar='SECONDS',
                    help='end a test that takes longer than this with an '
                    'error (default 0: no limit)')
    args = ap.parse_args(argv)
    listed = read_list(args.failing_list) if args.failing_list else set()
    classes = None
    if args.classes_file:
        with open(args.classes_file) as fp:
            classes = set(l.strip() for l in fp if l.strip())
    suite = load(args.suite, args.substr, classes,
                 listed if args.skip_listed else ())
    if args.list_classes:
        counts = {}
        for t in _flatten(suite):
            counts[class_id(t)] = counts.get(class_id(t), 0) + 1
        for cid in sorted(counts):
            print('%s %d' % (cid, counts[cid]))
        return 0
    if suite.countTestCases() == 0:
        print('no tests in suite %s' % args.suite)
        if args.outcomes_out:
            open(args.outcomes_out, 'w').close()
        return 0
    result_class = TimingResult
    result_class.class_seconds = {}
    result_class.test_timeout = args.test_timeout
    result_class.listed = frozenset(listed)
    result_class.outcomes = {}
    result_class.listed_passes = []
    res = unittest.TextTestRunner(
        verbosity=2 if args.verbose else 1,
        resultclass=result_class).run(suite)
    if args.timings_out:
        with open(args.timings_out, 'w') as fp:
            for cid in sorted(result_class.class_seconds):
                fp.write('%s %.3f\n' % (cid, result_class.class_seconds[cid]))
    if args.outcomes_out:
        with open(args.outcomes_out, 'w') as fp:
            for ident in sorted(result_class.outcomes):
                fp.write('%s\t%s\n' % (ident, result_class.outcomes[ident]))
    for ident in result_class.listed_passes:
        print('passed, but in the failing list: %s' % ident)
    # Python 3: wasSuccessful ignores expected failures and fails on
    # unexpected successes; Python 2.7 ignores the latter, so the listed
    # tests that passed are counted here.
    ok = res.wasSuccessful() and not result_class.listed_passes
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
