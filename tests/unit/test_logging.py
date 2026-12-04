# -*- coding: utf-8 -*-
"""Mailman.Logging: Logger, StampedLogger, MultiLogger, Syslog and
LogStdErr(), the stderr tee every script and CGI sets up.

The log files are written in UTF-8 with 'backslashreplace'; byte strings
are decoded from UTF-8 first, with 'backslashreplace' too, so that a log
line never fails and what does not decode is shown as an escape.  An
existing log file is appended to without being read.  When the log file
cannot be opened a logger complains on sys.__stderr__ and writes there
instead (nofail), unless it was made with nofail=0.  The tests replace
sys.__stderr__ with an in-memory file, and time.strftime/os.getpid are
left alone: the stamp is matched with a regex.
"""
from __future__ import print_function

import io
import os
import re
import signal
import subprocess
import sys
import traceback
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

    def test_bytes_and_text_in_utf_8(self):
        log = self.logger('enc')
        # UTF-8 bytes
        log.write(b'caf\xc3\xa9 ')
        # text
        log.write(u'caf\xe9 ')
        log.writelines([u'\u20ac ', 'end\n'])
        log.flush()
        log.close()
        # a second close does nothing
        log.close()
        self.assertEqual(self.read('enc'),
                         b'caf\xc3\xa9 caf\xc3\xa9 \xe2\x82\xac end\n')

    def test_what_does_not_decode_or_encode_is_escaped(self):
        log = self.logger('esc')
        # not UTF-8
        log.write(b'caf\xe9 ')
        # the same byte, escaped
        log.write(u'caf\udce9 ')
        # a lone surrogate
        log.write(u'\ud800\n')
        log.close()
        self.assertEqual(self.read('esc'), b'caf\\xe9 caf\\xe9 \\ud800\n')

    def test_existing_contents_are_left_alone(self):
        path = os.path.join(env.VAR, 'logs', 'old')
        with io.open(path, 'wb') as fp:
            fp.write(b'Latin-1 \xe9\xff\n')
        log = self.logger('old')
        log.write(u'new \xe9\n')
        log.close()
        self.assertEqual(self.read('old'), b'Latin-1 \xe9\xff\nnew \xc3\xa9\n')

    def test_new_file_is_not_world_accessible(self):
        old = os.umask(0)
        try:
            log = self.logger('mode')
            log.write('x\n')
            log.close()
        finally:
            restored = os.umask(old)
        self.assertEqual(restored, 0)
        path = os.path.join(env.VAR, 'logs', 'mode')
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o660)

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
        self.assertRaises(LookupError, log.write, b'x')
        self.assertFalse(os.path.exists(os.path.join(env.VAR, 'logs',
                                                     'plain')))
        # Text opens the file: opening it with the encoding fails and it
        # is opened in ASCII instead.
        log.write(u'ok\n')
        log.close()
        self.assertEqual(self.read('plain'), b'ok\n')

    def test_signal_handler_logs_during_a_write(self):
        # bin/qrunner and bin/mailmanctl log from their signal handlers,
        # and a handler may run in the middle of a write to the same log.
        log = self.logger('signals')
        handled = []

        def handler(signum, frame):
            handled.append(1)
            log.write('handler\n')
        self.addCleanup(signal.signal, signal.SIGALRM,
                        signal.signal(signal.SIGALRM, handler))
        self.addCleanup(signal.setitimer, signal.ITIMER_REAL, 0)
        signal.setitimer(signal.ITIMER_REAL, 0.00005, 0.00005)
        for i in range(20000):
            log.write('main\n')
        signal.setitimer(signal.ITIMER_REAL, 0)
        log.close()
        self.assertTrue(handled)
        self.assertEqual(self.read('signals').count(b'\n'),
                         20000 + len(handled))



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

    def test_tracebacks_and_print(self):
        # What Python writes on sys.stderr: tracebacks, from the
        # traceback module and from the default excepthook, and print().
        self.log_std_err('err', 'script')
        try:
            raise ValueError(u'boom \xe9')
        except ValueError:
            traceback.print_exc()
            sys.__excepthook__(*sys.exc_info())
        print(u'printed', file=sys.stderr, flush=True)
        sys.stderr.close()
        err = self.stderr.text()
        log = self.read('err').decode('utf-8')
        for out in (err, log):
            self.assertEqual(out.count(u'ValueError: boom \xe9\n'), 2, out)
            self.assertEqual(out.count(u'Traceback (most recent call '
                                       u'last):\n'), 2, out)
        self.assertTrue(err.endswith(u'\nprinted\n'), err)
        # print() writes the newline on its own, which the log takes as
        # the end of the line written before.
        self.assertRegex(log, u'\\): printed\n$')

    def assert_stamped_lines(self, text, label):
        """Every line has the stamp and the label, followed by one space
        and what was written; lines written are indented by an even number
        of spaces, so an odd number shows a stray space."""
        self.assertTrue(text.endswith(u'\n'), text)
        rests = []
        for line in text.splitlines():
            m = re.match(u'^%s%s\\(\\d+\\): (.*)$' % (STAMP, label), line)
            self.assertTrue(m, line)
            self.assertTrue(re.match(u'^(  )*\\S', m.group(1)), line)
            rests.append(m.group(1))
        return rests

    def test_every_line_of_a_traceback_is_stamped(self):
        self.log_std_err('err', 'script', manual_reprime=0,
                         tee_to_real_stderr=0)
        try:
            raise ValueError(u'boom')
        except ValueError:
            expected = traceback.format_exc().splitlines()
            traceback.print_exc()
        print(u'and then', file=sys.stderr)
        sys.stderr.close()
        rests = self.assert_stamped_lines(
            self.read('err').decode('utf-8'), u'script')
        # print() writes its newline on its own, which ends the line
        self.assertEqual(rests, expected + [u'and then'])

    def test_a_line_written_in_pieces(self):
        # Python 3.12 writes the last line of the report of an uncaught
        # exception in pieces, and its source lines as the indent and the
        # text; print() writes its end on its own.  The log has each line
        # as if it had been written at once.
        self.log_std_err('err', 'script', manual_reprime=0,
                         tee_to_real_stderr=0)
        for piece in (u'ValueError', u': ', u'boom \xe9', u'\n',
                      u'    ', u'raise ValueError', u'\n',
                      u'whole\n', u'printed', u'\n'):
            sys.stderr.write(piece)
        sys.stderr.close()
        rests = self.assert_stamped_lines(
            self.read('err').decode('utf-8'), u'script')
        self.assertEqual(rests, [u'ValueError: boom \xe9',
                                 u'    raise ValueError', u'whole',
                                 u'printed'])

    def test_every_line_of_an_uncaught_exception_is_stamped(self):
        child = (u'import sys\n'
                 u'sys.path.insert(0, sys.argv[1])\n'
                 u'import paths\n'
                 u'from Mailman.Logging.Utils import LogStdErr\n'
                 u'LogStdErr("err", "child", manual_reprime=0,\n'
                 u'          tee_to_real_stderr=0)\n'
                 u'def f():\n'
                 u'    raise ValueError("boom")\n'
                 u'f()\n')
        # Run from a file, not with -c: tracebacks of code run from a
        # string show its source lines only since Python 3.13.
        script = os.path.join(env.VAR, 'child.py')
        with io.open(script, 'w', encoding='ascii') as fp:
            fp.write(child)
        proc = subprocess.Popen([env.PYTHON, script, env.bin_path('')],
                                stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE)
        out, err = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual((out, err), (b'', b''))
        rests = self.assert_stamped_lines(
            self.read('err').decode('utf-8'), u'child')
        self.assertEqual(rests[0], u'Traceback (most recent call last):')
        self.assertEqual(rests[-1], u'ValueError: boom')
        self.assertIn(u'    raise ValueError("boom")', rests)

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
        # The wording of the TypeError is Python's and changes between
        # versions; it also differs between a single argument and an
        # argument tuple, which is what the logger formats with.
        try:
            'x %d' % ('notanumber',)
        except TypeError as e:
            error = e
        self.assertTrue(lines[0].endswith(
            u'Bad format "x %%d": %r: %s' % (error, error)), lines[0])
        self.assertTrue(lines[1].endswith(
            u'''Bad format "%(missing)s": KeyError('missing'): 'missing\''''),
            lines[1])

    def test_mapping_values_are_interpolated_as_text(self):
        class Responses(object):
            # only what the % operator needs of a mapping
            def __getitem__(self, key):
                return {'code': 250, 'resp': b'2.0.0 Ok'}[key]

        self.syslog('k', '%(k)s', k=b'v')
        self.syslog.write_ex('k', 'code %(code)d %(resp)s', kws=Responses())
        lines = self.text('k').splitlines()
        self.assertTrue(lines[0].endswith(u' v'), lines)
        self.assertTrue(lines[1].endswith(u' code 250 2.0.0 Ok'), lines)

    def test_multi_line_message_is_prefixed_once(self):
        self.syslog('k', 'one\ntwo\n  three')
        lines = self.text('k').splitlines()
        self.assertEqual(len(lines), 3, lines)
        self.assertTrue(re.match(u'^%s\\(\\d+\\) one$' % STAMP, lines[0]),
                        lines)
        self.assertEqual(lines[1:], [u'two', u'  three'])

    def test_bytes_are_interpolated_as_text(self):
        self.syslog('k', 'a %s %r', b'caf\xc3\xa9', b'x')
        self.syslog('k', b'raw %s', 'y')
        lines = self.text('k').encode('iso-8859-1').decode('utf-8')
        lines = lines.splitlines()
        self.assertTrue(lines[0].endswith(u" a caf\xe9 'x'"), lines)
        self.assertTrue(lines[1].endswith(u' raw y'), lines)

    def test_text_that_stderr_cannot_take_is_quoted_printable(self):
        # A log file that cannot be opened falls back to sys.__stderr__;
        # one with an ASCII encoding cannot take non-ASCII text, and the
        # message is written again as quoted-printable Latin-1.
        self.unwritable_log_dir()
        self.stderr.ascii = True
        self.syslog('k', u'caf\xe9 \u20ac')
        out = self.stderr.text()
        self.assertTrue(out.endswith(u' caf=E9 ?\n'), out)
        # bytes are decoded from UTF-8 into text first, so they take the
        # same way
        self.stderr.parts = []
        self.syslog('k', b'caf\xc3\xa9')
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
