"""The list of tests that are expected to fail (tests/PY3-FAILING).

One id per line, compared as a plain string with test.id(); lines that
are blank or start with '#' are ignored.  The entry forms are:

  e2e.test_smoke.SmokeTest.test_list_lists    a test
  unittest.loader._FailedTest.unit.test_utils a module that does not import
  test_handlers.LoadError.test_load           a legacy test module that
                                              does not import; the form is
                                              test_<name>.LoadError.test_load
  setUpClass (unit.test_utils.WebsafeTest)    a class whose setUpClass fails
  build:newlist                               a build step of run.py

Tests that are decorated @expectedFailure or skipped are outside the list.
"""
from __future__ import print_function

import io



def read_list(path):
    """Return the set of entries of the file; a missing file is empty."""
    try:
        fp = io.open(path, encoding='utf-8')
    except (IOError, OSError):
        return set()
    entries = set()
    with fp:
        for line in fp:
            line = line.strip()
            if line and not line.startswith('#'):
                entries.add(line)
    return entries



def write_list(path, entries, header):
    """Write header (as comment lines) and the sorted entries."""
    with io.open(path, 'w', encoding='utf-8') as fp:
        for line in header.splitlines():
            fp.write(u'# %s\n' % line if line else u'#\n')
        for entry in sorted(entries):
            fp.write(u'%s\n' % entry)



def check(listed, outcomes, complete):
    """Return a message for each way the outcomes disagree with the list.

    outcomes maps a test id to 'pass', 'fail', 'xfail' (a test that failed
    as its own @expectedFailure says; it is treated like a pass) or
    'skip'.  A listed id that is missing from outcomes is a problem only
    when complete is true; a listed id that was skipped is never one.
    """
    messages = []
    for ident in sorted(outcomes):
        outcome = outcomes[ident]
        if outcome == 'fail' and ident not in listed:
            messages.append('failed, but not in the failing list: %s'
                            % ident)
        elif outcome in ('pass', 'xfail') and ident in listed:
            messages.append('passed, but in the failing list: %s' % ident)
    if complete:
        for ident in sorted(listed):
            if ident not in outcomes:
                messages.append('in the failing list, but not run: %s'
                                % ident)
    return messages
