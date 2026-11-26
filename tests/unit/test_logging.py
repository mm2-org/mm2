# -*- coding: utf-8 -*-
"""Mailman.Logging: Logger, StampedLogger, MultiLogger, Syslog and
LogStdErr(), the stderr tee every script and CGI sets up.

The log files are written in ISO-8859-1 with 'replace'; byte strings are
decoded from ISO-8859-1 first, so any bytes are kept, and text is
encoded, with '?' for what Latin-1 cannot hold.  When the log file
cannot be opened a logger complains on sys.__stderr__ and writes there
instead (nofail), unless it was made with nofail=0.  The tests replace
sys.__stderr__ with an in-memory file, and time.strftime/os.getpid are
left alone: the stamp is matched with a regex.
"""
from __future__ import print_function

import io
import os
import re
import sys
import unittest

from mmtest import env
from unit.base import UnitTestCase

STAMP = r'[A-Z][a-z]{2} \d\d \d\d:\d\d:\d\d \d{4} '



class FakeStderr(object):
    """Collects what is written, as sys.__stderr__ would; with ascii=True
    text that is not ASCII raises UnicodeEncodeError, as a real stream
    with an ASCII encoding does."""

    def __init__(self, ascii=False):
        self.parts = []
        self.ascii = ascii
        self.closed = False

    def write(self, s):
        if self.ascii and isinstance(s, type(u'')):
            s.encode('ascii')
        self.parts.append(s)

    def flush(self):
        pass

    def close(self):
        self.closed = True

    def text(self):
        return u''.join(p if isinstance(p, type(u'')) else
                        p.decode('iso-8859-1') for p in self.parts)



class Broken(object):
    """A logger whose every method raises."""

    def write(self, msg):
        raise RuntimeError('cannot write')

    def flush(self):
        raise RuntimeError('cannot flush')

    def close(self):
        raise RuntimeError('cannot close')

    def __repr__(self):
        return '<Broken>'



class Sink(object):
    def __init__(self):
        self.parts = []
        self.flushed = 0
        self.closed = 0
        self.reprimed = 0

    def write(self, msg):
        self.parts.append(msg)

    def flush(self):
        self.flushed += 1

    def close(self):
        self.closed += 1

    def reprime(self):
        self.reprimed += 1



class LoggingTestCase(UnitTestCase):
    def setUp(self):
        UnitTestCase.setUp(self)
        from Mailman import mm_cfg
        self.mm_cfg = mm_cfg
        self.stderr = FakeStderr()
        self.patch(sys, '__stderr__', self.stderr)

    def assertRegex(self, text, pattern):
        # Python 2.7's unittest calls it assertRegexpMatches
        if not re.search(pattern, text):
            self.fail('%r does not match %r' % (text, pattern))

    def read(self, name):
        path = os.path.join(env.VAR, 'logs', name)
        with io.open(path, 'rb') as fp:
            return fp.read()

    def unwritable_log_dir(self):
        """Point LOG_DIR at a regular file: nothing can be opened in it."""
        path = os.path.join(env.VAR, 'not-a-dir')
        with open(path, 'w'):
            pass
        self.patch(self.mm_cfg, 'LOG_DIR', path)



class LoggerTest(LoggingTestCase):
    def logger(self, *args, **kw):
        from Mailman.Logging.Logger import Logger
        return Logger(*args, **kw)

    def test_file_is_made_on_first_write_only(self):
        log = self.logger('lazy')
        path = os.path.join(env.VAR, 'logs', 'lazy')
        self.assertFalse(os.path.exists(path))
        log.write('x\n')
        log.close()
        self.assertTrue(os.path.exists(path))
        self.logger('eager', immediate=1).close()
        self.assertTrue(os.path.exists(os.path.join(env.VAR, 'logs',
                                                    'eager')))

    def test_bytes_and_text_in_latin_1(self):
        log = self.logger('enc')
        log.write('caf\xc3\xa9 ')          # UTF-8 bytes, read as Latin-1
        log.write(u'caf\xe9 ')             # Latin-1 text
        log.writelines([u'\u20ac ', 'end\n'])   # not in Latin-1: '?'
        log.flush()
        log.close()
        # a second close does nothing
        log.close()
        self.assertEqual(self.read('enc'),
                         b'caf\xc3\xa9 caf\xe9 ? end\n')

    def test_repr(self):
        log = self.logger('name')
        self.assertEqual(repr(log), '<Logger to %r>' % os.path.join(
            self.mm_cfg.LOG_DIR, 'name'))

    def test_unopenable_file_falls_back_to_stderr(self):
        self.unwritable_log_dir()
        log = self.logger('x')
        log.write(u'to stderr\n')
        log.flush()
        out = self.stderr.text()
        self.assertTrue(out.startswith(u'Logging error: <Logger to '), out)
        self.assertIn(u'Original log message:\n[Errno 20] Not a directory',
                      out)
        self.assertTrue(out.endswith(u'to stderr\n'), out)
        # close() closes the stream it writes to, here the fallback
        log.close()
        self.assertTrue(self.stderr.closed)

    def test_nofail_off_raises(self):
        self.unwritable_log_dir()
        log = self.logger('x', nofail=0)
        self.assertRaises(IOError, log.write, 'x')
        self.assertRaises(IOError, self.logger, 'y', nofail=0, immediate=1)

    def test_write_error_is_reported(self):
        log = self.logger('full')

        class Full(object):
            def write(self, msg):
                raise IOError(28, 'No space left on device')

        log._Logger__fp = Full()
        log.write('lost\n')
        log._Logger__fp = None
        out = self.stderr.text()
        self.assertIn(u'Logging error: <Logger to ', out)
        self.assertIn(u'Original log message:\n[Errno 28] No space left on '
                      u'device', out)

    def test_unknown_encoding(self):
        from Mailman.Logging import Logger
        self.patch(Logger, 'LOG_ENCODING', 'no-such-codec')
        log = self.logger('plain')
        # Bytes are decoded with the encoding before the file is opened:
        # every byte string raises LookupError, and no file is made.
        self.assertRaises(LookupError, log.write, 'x')
        self.assertFalse(os.path.exists(os.path.join(env.VAR, 'logs',
                                                     'plain')))
        # Text opens the file: codecs.open() fails and a plain file is
        # opened instead, which takes ASCII text.
        log.write(u'ok\n')
        log.close()
        self.assertEqual(self.read('plain'), b'ok\n')



class StampedLoggerTest(LoggingTestCase):
    def logger(self, *args, **kw):
        from Mailman.Logging.StampedLogger import StampedLogger
        return StampedLogger(*args, **kw)

    def lines(self, name):
        return self.read(name).decode('iso-8859-1').splitlines(True)

    def test_label_and_pid(self):
        log = self.logger('s', label='lbl')
        log.write('one\n')
        log.close()
        log = self.logger('s')
        log.write('two\n')
        log.close()
        one, two = self.lines('s')
        pid = os.getpid()
        self.assertRegex(one, '^%slbl\\(%d\\): one\n$' % (STAMP, pid))
        self.assertRegex(two, '^%s\\(%d\\) two\n$' % (STAMP, pid))

    def test_prefix_only_at_the_start_of_a_line(self):
        log = self.logger('s', label='l')
        log.write('a')
        log.write('b\n')
        # An empty write at the start of a line writes the prefix and
        # leaves the line open, so the next write continues it.
        log.write('')
        log.write('c\n')
        log.close()
        lines = self.lines('s')
        self.assertEqual(len(lines), 2)
        self.assertRegex(lines[0], '^%sl\\(\\d+\\): a b\n$' % STAMP)
        self.assertRegex(lines[1], '^%sl\\(\\d+\\):  c\n$' % STAMP)

    def test_manual_reprime(self):
        log = self.logger('s', label='l', manual_reprime=1)
        log.write('first\n')
        log.write('second\n')
        log.reprime()
        log.write('third\n')
        log.close()
        first, second, third = self.lines('s')
        self.assertRegex(first, '^%sl\\(\\d+\\): first\n$' % STAMP)
        # no stamp, the label only, until reprime()
        self.assertRegex(second, '^l\\(\\d+\\): second\n$')
        self.assertRegex(third, '^%sl\\(\\d+\\): third\n$' % STAMP)

    def test_writelines_indents_continuation_lines(self):
        log = self.logger('s', label='l')
        log.writelines(['Traceback:\n', 'File x\n', '  line\n', '\n',
                        '\tTab\n'])
        log.close()
        lines = self.lines('s')
        self.assertRegex(lines[0], '^%sl\\(\\d+\\): Traceback:\n$' % STAMP)
        self.assertEqual(lines[1:], [u' File x\n', u'  line\n', u'\n',
                                     u'\tTab\n'])



class MultiLoggerTest(LoggingTestCase):
    def multi(self, *loggers):
        from Mailman.Logging.MultiLogger import MultiLogger
        return MultiLogger(*loggers)

    def test_every_sink_gets_everything(self):
        a, b = Sink(), Sink()
        m = self.multi(a)
        m.add_logger(b)
        # already there: not added twice
        m.add_logger(a)
        m.write('x')
        m.writelines(['y', 'z'])
        m.flush()
        m.reprime()
        self.assertEqual(a.parts, ['x', 'y', 'z'])
        self.assertEqual(b.parts, ['x', 'y', 'z'])
        self.assertEqual((a.flushed, a.reprimed), (1, 1))
        m.del_logger(a)
        # not there any more: ignored
        m.del_logger(a)
        m.write('w')
        self.assertEqual(a.parts, ['x', 'y', 'z'])
        self.assertEqual(b.parts, ['x', 'y', 'z', 'w'])

    def test_a_failing_sink_does_not_stop_the_others(self):
        sink = Sink()
        m = self.multi(Broken(), sink)
        m.write('message')
        m.flush()
        m.close()
        self.assertEqual(sink.parts, ['message'])
        self.assertEqual((sink.flushed, sink.closed), (1, 1))
        out = self.stderr.text()
        self.assertEqual(out.count(u'Logging error: <Broken>\n'), 3)
        self.assertIn(u'RuntimeError: cannot write\nOriginal log message:\n'
                      u'message\n', out)
        self.assertIn(u'RuntimeError: cannot flush\nOriginal log message:\n'
                      u'\n', out)
        self.assertIn(u'RuntimeError: cannot close\n', out)

    def test_sinks_without_flush_or_reprime(self):
        class Bare(object):
            def __init__(self):
                self.parts = []

            def write(self, msg):
                self.parts.append(msg)

            def close(self):
                pass

        bare = Bare()
        m = self.multi(bare)
        m.write('x')
        m.flush()
        m.reprime()
        self.assertEqual(bare.parts, ['x'])
        self.assertEqual(self.stderr.text(), u'')

    def test_close_leaves_the_real_streams_open(self):
        sink = Sink()
        m = self.multi(sys.__stderr__, sys.__stdout__, sink)
        m.close()
        self.assertFalse(self.stderr.closed)
        self.assertEqual(sink.closed, 1)



class LogStdErrTest(LoggingTestCase):
    def setUp(self):
        LoggingTestCase.setUp(self)
        self.patch(sys, 'stderr', sys.stderr)

    def log_std_err(self, *args, **kw):
        from Mailman.Logging.Utils import LogStdErr
        return LogStdErr(*args, **kw)

    def test_tee_to_the_log_and_the_real_stderr(self):
        res = self.log_std_err('err', 'script')
        self.assertIs(res, sys.stderr)
        sys.stderr.write('first\n')
        sys.stderr.write('second\n')
        sys.stderr.reprime()
        sys.stderr.write('third\n')
        sys.stderr.close()
        self.assertEqual(self.stderr.text(), u'first\nsecond\nthird\n')
        lines = self.read('err').decode('iso-8859-1').splitlines(True)
        # manual reprime (the default): the stamp only after reprime()
        self.assertRegex(lines[0], '^%sscript\\(\\d+\\): first\n$' % STAMP)
        self.assertRegex(lines[1], '^script\\(\\d+\\): second\n$')
        self.assertRegex(lines[2], '^%sscript\\(\\d+\\): third\n$' % STAMP)

    def test_without_tee_and_with_automatic_stamps(self):
        self.log_std_err('err', 'cgi', manual_reprime=0,
                         tee_to_real_stderr=0)
        from Mailman.Logging.StampedLogger import StampedLogger
        self.assertIsInstance(sys.stderr, StampedLogger)
        sys.stderr.write('one\n')
        sys.stderr.write('two\n')
        sys.stderr.close()
        self.assertEqual(self.stderr.text(), u'')
        for line in self.read('err').decode('iso-8859-1').splitlines(True):
            self.assertRegex(line, '^%scgi\\(\\d+\\): ' % STAMP)

    def test_without_sys_dunder_stderr_the_current_stderr_is_used(self):
        current = FakeStderr()
        sys.stderr = current
        delattr(sys, '__stderr__')
        try:
            self.log_std_err('err', 'x')
            sys.stderr.write('hi\n')
        finally:
            sys.__stderr__ = self.stderr
        sys.stderr.close()
        self.assertEqual(current.text(), u'hi\n')

    def test_log_that_cannot_be_opened(self):
        self.unwritable_log_dir()
        before = sys.stderr
        self.assertIsNone(self.log_std_err('err', 'x'))
        self.assertIs(sys.stderr, before)



class SyslogTest(LoggingTestCase):
    def setUp(self):
        LoggingTestCase.setUp(self)
        from Mailman.Logging.Syslog import _Syslog
        self.syslog = _Syslog()
        self.addCleanup(self.syslog.close)

    def text(self, name):
        self.syslog.close()
        return self.read(name).decode('iso-8859-1')

    def test_arguments(self):
        self.syslog('k', 'a %s b %d', 'x', 3)
        self.syslog.write_ex('k', 'named %(n)s', kws={'n': 'v'})
        self.syslog('k', 'no args %s')
        lines = self.text('k').splitlines()
        self.assertTrue(lines[0].endswith(u' a x b 3'), lines)
        self.assertTrue(lines[1].endswith(u' named v'), lines)
        self.assertTrue(lines[2].endswith(u' no args %s'), lines)

    def test_bad_format_is_logged_not_raised(self):
        self.syslog('k', 'x %d', 'notanumber')
        self.syslog('k', '%(missing)s', a=1)
        lines = self.text('k').splitlines()
        self.assertTrue(lines[0].endswith(
            u"""Bad format "x %d": TypeError('%d format: a number is """
            u"""required, not str',): %d format: a number is required, """
            u"""not str"""), lines[0])
        self.assertTrue(lines[1].endswith(
            u'''Bad format "%(missing)s": KeyError('missing',): 'missing\''''),
            lines[1])

    def test_text_that_stderr_cannot_take_is_quoted_printable(self):
        # A log file that cannot be opened falls back to sys.__stderr__;
        # one with an ASCII encoding cannot take non-ASCII text, and the
        # message is written again as quoted-printable Latin-1.
        self.unwritable_log_dir()
        self.stderr.ascii = True
        self.syslog('k', u'caf\xe9 \u20ac')
        out = self.stderr.text()
        self.assertTrue(out.endswith(u' caf=E9 ?\n'), out)
        # bytes are decoded from Latin-1 into text first, so they take the
        # same way
        self.stderr.parts = []
        self.syslog('k', 'caf\xe9')
        self.assertTrue(self.stderr.text().endswith(u' caf=E9\n'),
                        self.stderr.text())

    def test_close_and_reopen(self):
        self.syslog('a', 'one')
        self.syslog.close()
        self.syslog('a', 'two')
        lines = self.text('a').splitlines()
        self.assertEqual([l.split(u' ')[-1] for l in lines], [u'one',
                                                               u'two'])


if __name__ == '__main__':
    unittest.main()
