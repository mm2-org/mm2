# -*- coding: utf-8 -*-
"""Mailman.LockFile, the NFS-safe lock that guards every list.

A claim is a temporary file <lock>.<host>.<pid>.<counter> holding its
own name; the lock is held by the claim that has a hard link named
<lock>, so that the link count of both is 2 and <lock> contains the
claim's name.  The mtime of a claim is set to the time its lifetime
ends; a lock whose lifetime ended more than CLOCK_SLOP seconds ago is
broken by the next claimant.

The tests replace the module's time with a fake clock whose sleep()
only moves the clock forward, so that waiting, timing out and lock
breaking take no real time.  The file times the module sets come from
the same clock.
"""
from __future__ import print_function

import errno
import os
import re
import select
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest

from mmtest import env
from unit.base import UnitTestCase



class FakeTime(object):
    """Stands in for the time module of Mailman.LockFile."""

    def __init__(self):
        self.offset = 0
        self.slept = []

    def time(self):
        return time.time() + self.offset

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.offset += seconds



class FakeOS(object):
    """Stands in for the os module of Mailman.LockFile: everything is the
    real os, except the functions a test sets on the instance."""

    def __init__(self):
        self.__dict__['_real'] = os

    def __getattr__(self, name):
        return getattr(self._real, name)



def oserror(code, path='x'):
    return OSError(code, os.strerror(code), path)



class LockFileTestCase(UnitTestCase):
    def setUp(self):
        UnitTestCase.setUp(self)
        from Mailman import LockFile
        self.mod = LockFile
        self.clock = FakeTime()
        self.patch(LockFile, 'time', self.clock)
        # The module keeps its log file open; var/ was replaced, so let
        # it open var/logs/locks again.
        self.patch(LockFile, '_logfile', None)
        self.dir = os.path.join(env.VAR, 'locks')
        self.path = os.path.join(self.dir, 'mylock')
        self._made = []

    def tearDown(self):
        for lf in self._made:
            lf._disown()
        UnitTestCase.tearDown(self)

    def make(self, **kw):
        """A LockFile on self.path, not finalised by the garbage collector
        after the test (unlock explicitly to clean up)."""
        lf = self.mod.LockFile(self.path, **kw)
        self._made.append(lf)
        return lf

    def claim_name(self, lf):
        return lf._LockFile__tmpfname

    def read(self, path):
        with open(path) as fp:
            return fp.read()

    def files(self):
        return sorted(n for n in os.listdir(self.dir)
                      if n.startswith('mylock'))

    def nlink(self, path):
        return os.stat(path)[stat.ST_NLINK]

    def mtime(self, path):
        return os.stat(path)[stat.ST_MTIME]

    def log_messages(self):
        """The messages LockFile wrote to var/logs/locks, without the
        stack traces that follow each one."""
        path = os.path.join(env.VAR, 'logs', 'locks')
        if not os.path.exists(path):
            return []
        return re.findall(r'^.*?\(\d+\) mylock (.*)$', self.read(path), re.M)

    def log_text(self):
        path = os.path.join(env.VAR, 'logs', 'locks')
        if not os.path.exists(path):
            return ''
        return self.read(path)



class NamingTest(LockFileTestCase):
    def test_claim_file_name_and_contents(self):
        lf = self.make()
        lf.lock()
        name = self.claim_name(lf)
        self.assertEqual(
            name, '%s.%s.%d.%d' % (self.path, socket.gethostname(),
                                   os.getpid(), lf._LockFile__counter))
        # The claim holds its own name, as a native str, and the lock
        # file is the same file.
        self.assertEqual(self.read(name), name)
        self.assertIsInstance(self.read(self.path), str)
        self.assertEqual(self.read(self.path), name)
        self.assertEqual(os.stat(name).st_ino, os.stat(self.path).st_ino)
        self.assertEqual(self.nlink(self.path), 2)
        self.assertEqual(self.files(),
                         ['mylock', os.path.basename(name)])
        lf.unlock()

    def test_each_object_has_its_own_counter(self):
        a = self.make()
        b = self.make()
        self.assertEqual(b._LockFile__counter, a._LockFile__counter + 1)
        self.assertEqual(self.mod.LockFile.COUNTER,
                         b._LockFile__counter + 1)
        self.assertNotEqual(self.claim_name(a), self.claim_name(b))

    def test_claim_is_group_writable_whatever_the_umask(self):
        old = os.umask(0o077)
        try:
            lf = self.make()
            lf.lock()
        finally:
            restored = os.umask(old)
        # the umask is put back
        self.assertEqual(restored, 0o077)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o664)
        lf.unlock()

    def test_repr(self):
        lf = self.make(lifetime=7)
        pat = r'^<LockFile \d+: %s \[%s: 7sec\] pid=%d>$'
        self.assertTrue(re.match(pat % (re.escape(self.path), 'unlocked',
                                        os.getpid()), repr(lf)), repr(lf))
        lf.lock()
        self.assertTrue(re.match(pat % (re.escape(self.path), 'locked',
                                        os.getpid()), repr(lf)), repr(lf))
        lf.unlock()



class LockUnlockTest(LockFileTestCase):
    def test_lock_and_unlock(self):
        lf = self.make()
        self.assertFalse(lf.locked())
        lf.lock()
        self.assertTrue(lf.locked())
        lf.unlock()
        self.assertFalse(lf.locked())
        self.assertEqual(self.files(), [])
        # and again
        lf.lock()
        self.assertTrue(lf.locked())
        lf.unlock()
        self.assertEqual(self.files(), [])

    def test_lock_twice_raises_already_locked(self):
        lf = self.make()
        lf.lock()
        self.assertRaises(self.mod.AlreadyLockedError, lf.lock)
        # still locked, nothing slept
        self.assertTrue(lf.locked())
        self.assertEqual(self.clock.slept, [])
        lf.unlock()

    def test_exceptions_are_lock_errors(self):
        for name in ('AlreadyLockedError', 'NotLockedError',
                     'TimeOutError'):
            self.assertTrue(issubclass(getattr(self.mod, name),
                                       self.mod.LockError))
        self.assertTrue(issubclass(self.mod.LockError, Exception))

    def test_unlock_when_not_locked(self):
        lf = self.make()
        self.assertRaises(self.mod.NotLockedError, lf.unlock)
        # unconditionally, it is a no-op
        lf.unlock(unconditionally=True)
        self.assertEqual(self.files(), [])

    def test_unlock_twice(self):
        lf = self.make()
        lf.lock()
        lf.unlock()
        self.assertRaises(self.mod.NotLockedError, lf.unlock)

    def test_unlock_unconditionally_removes_a_stale_claim_only(self):
        a = self.make()
        b = self.make()
        a.lock()
        self.assertRaises(self.mod.TimeOutError, b.lock, timeout=1)
        b._LockFile__write()        # leave a claim of b's lying around
        b.unlock(unconditionally=True)
        self.assertTrue(a.locked())
        self.assertEqual(self.files(), ['mylock',
                                        os.path.basename(
                                            self.claim_name(a))])
        a.unlock()

    def test_lock_in_a_directory_with_a_utf_8_name(self):
        # The claim holds the bytes of its file name.
        self.dir = os.path.join(self.dir, u'caf\xe9')
        os.mkdir(self.dir)
        self.path = os.path.join(self.dir, 'mylock')
        lf = self.make()
        lf.lock()
        name = self.claim_name(lf)
        with open(self.path, 'rb') as fp:
            data = fp.read()
        self.assertEqual(data, os.fsencode(name))
        self.assertIn(b'/caf\xc3\xa9/mylock.', data)
        self.assertTrue(lf.locked())
        lf.unlock()
        self.assertEqual(self.files(), [])

    def test_unlock_tolerates_a_missing_claim(self):
        lf = self.make()
        lf.lock()
        os.unlink(self.claim_name(lf))
        # link count 1: no longer locked
        self.assertFalse(lf.locked())
        self.assertRaises(self.mod.NotLockedError, lf.unlock)
        lf.unlock(unconditionally=True)
        # the lock file of a claim that vanished is left behind
        self.assertEqual(self.files(), ['mylock'])

    def test_finalize_unlocks(self):
        lf = self.make()
        lf.lock()
        lf.finalize()
        self.assertEqual(self.files(), [])
        # finalize on an unlocked lock is harmless
        lf.finalize()

    def test_garbage_collection_unlocks(self):
        lf = self.mod.LockFile(self.path)
        lf.lock()
        del lf
        self.assertEqual(self.files(), [])

    def test_del_at_interpreter_exit(self):
        # At interpreter exit __del__ can run when the built-ins are
        # gone, and reading the lock file raises NameError for open().
        # That is not reported; at any other time it is.
        from unittest import mock
        lf = self.make()
        lf.lock()

        def gone(*args, **kw):
            raise NameError("name 'open' is not defined")
        self.mod.open = gone
        try:
            self.assertRaises(NameError, lf.__del__)
            with mock.patch('sys.is_finalizing', return_value=True):
                lf.__del__()
        finally:
            del self.mod.open
        lf.unlock()

    def test_disowned_lock_survives_garbage_collection(self):
        lf = self.mod.LockFile(self.path)
        lf.lock()
        name = self.claim_name(lf)
        lf._disown()
        del lf
        self.assertEqual(self.files(), ['mylock', os.path.basename(name)])



class LifetimeTest(LockFileTestCase):
    def test_default_lifetime(self):
        self.assertEqual(self.mod.DEFAULT_LOCK_LIFETIME, 15)
        self.assertEqual(self.mod.CLOCK_SLOP, 10)
        self.assertEqual(self.make().get_lifetime(), 15)

    def test_set_lifetime(self):
        lf = self.make(lifetime=3)
        self.assertEqual(lf.get_lifetime(), 3)
        lf.set_lifetime(30)
        self.assertEqual(lf.get_lifetime(), 30)

    def test_lock_sets_mtime_to_end_of_lifetime(self):
        lf = self.make(lifetime=1000)
        lf.lock()
        expected = int(self.clock.time() + 1000)
        self.assertTrue(abs(self.mtime(self.path) - expected) <= 1,
                        (self.mtime(self.path), expected))
        lf.unlock()

    def test_set_lifetime_does_not_refresh(self):
        lf = self.make(lifetime=1000)
        lf.lock()
        before = self.mtime(self.path)
        lf.set_lifetime(5000)
        self.assertEqual(self.mtime(self.path), before)
        lf.unlock()

    def test_locked_refreshes(self):
        lf = self.make(lifetime=1000)
        lf.lock()
        before = self.mtime(self.path)
        self.clock.offset += 500
        self.assertTrue(lf.locked())
        self.assertTrue(abs(self.mtime(self.path) - (before + 500)) <= 1)
        lf.unlock()

    def test_refresh_with_new_lifetime(self):
        lf = self.make(lifetime=10)
        lf.lock()
        lf.refresh(2000)
        self.assertEqual(lf.get_lifetime(), 2000)
        expected = int(self.clock.time() + 2000)
        self.assertTrue(abs(self.mtime(self.path) - expected) <= 1)
        lf.refresh()
        self.assertEqual(lf.get_lifetime(), 2000)
        lf.unlock()

    def test_refresh_when_not_locked(self):
        lf = self.make()
        try:
            lf.refresh()
        except self.mod.NotLockedError as e:
            # the repr and the contents of the lock file (none here)
            self.assertTrue(re.match(
                r'^<LockFile \d+: .*mylock \[unlocked: 15sec\] pid=\d+>: '
                r'None$', str(e)), str(e))
        else:
            self.fail('NotLockedError not raised')
        # the new lifetime is set even so
        self.assertRaises(self.mod.NotLockedError, lf.refresh, 99)
        self.assertEqual(lf.get_lifetime(), 99)
        lf.refresh(unconditionally=True)

    def test_refresh_names_the_holder(self):
        a = self.make()
        b = self.make()
        a.lock()
        try:
            b.refresh()
        except self.mod.NotLockedError as e:
            self.assertTrue(str(e).endswith(': ' + self.claim_name(a)),
                            str(e))
        else:
            self.fail('NotLockedError not raised')
        a.unlock()



class ContentionTest(LockFileTestCase):
    def test_timeout(self):
        a = self.make()
        b = self.make()
        a.lock()
        self.assertRaises(self.mod.TimeOutError, b.lock, timeout=5)
        # b waited (in steps of 0.01 to 2.01 seconds) for more than the
        # timeout, and removed its claim
        self.assertTrue(sum(self.clock.slept) >= 5 - 2.01)
        for s in self.clock.slept:
            self.assertTrue(0.01 <= s <= 2.01, s)
        self.assertFalse(b.locked())
        self.assertTrue(a.locked())
        self.assertEqual(self.files(), ['mylock',
                                        os.path.basename(
                                            self.claim_name(a))])
        self.assertRaises(self.mod.NotLockedError, b.unlock)
        a.unlock()
        b.lock()
        self.assertTrue(b.locked())
        b.unlock()

    def test_lock_not_broken_within_lifetime_and_slop(self):
        a = self.make(lifetime=5)
        b = self.make()
        a.lock()
        # 5 seconds of lifetime and 10 of slop; b gives up after 8
        self.clock.offset += 6
        self.assertRaises(self.mod.TimeOutError, b.lock, timeout=1)
        self.assertTrue(a.locked())
        a.unlock()

    def test_expired_lock_is_broken(self):
        a = self.make(lifetime=5)
        b = self.make()
        a.lock()
        self.clock.offset += 5 + 10 + 2
        b.lock(timeout=100)
        self.assertTrue(b.locked())
        self.assertFalse(a.locked())
        # the old winner's claim is gone
        self.assertEqual(self.files(), ['mylock',
                                        os.path.basename(
                                            self.claim_name(b))])
        self.assertRaises(self.mod.NotLockedError, a.unlock)
        # breaking is logged even without logging turned on
        self.assertEqual(self.log_messages(),
                         ['lifetime has expired, breaking'])
        self.assertIn('in lock\n', self.log_text())
        b.unlock()

    def test_foreign_lock_file(self):
        # A file at the lock's path that is not a claim's link: its link
        # count is 1.  It is waited for until its mtime is CLOCK_SLOP
        # seconds old, then removed.
        with open(self.path, 'w') as fp:
            fp.write('junk')
        lf = self.make()
        self.assertRaises(self.mod.TimeOutError, lf.lock, timeout=3)
        self.assertTrue(os.path.exists(self.path))
        msgs = self.log_messages()
        self.assertTrue(msgs, msgs)
        self.assertEqual(set(msgs), set(['unexpected linkcount: 1']))
        self.clock.offset += 20
        lf.lock(timeout=100)
        self.assertTrue(lf.locked())
        self.assertEqual(self.log_messages()[-1],
                         'lifetime has expired, breaking')
        lf.unlock()
        self.assertEqual(self.files(), [])


    def test_foreign_lock_file_that_is_not_ascii(self):
        # Its contents are read without error, and it is broken like any
        # other.
        with open(self.path, 'wb') as fp:
            fp.write(b'junk \xff\xe9')
        lf = self.make()
        self.clock.offset += 20
        lf.lock(timeout=100)
        self.assertTrue(lf.locked())
        lf.unlock()
        self.assertEqual(self.files(), [])



class LinkErrorTest(LockFileTestCase):
    def setUp(self):
        LockFileTestCase.setUp(self)
        self.fakeos = FakeOS()
        self.patch(self.mod, 'os', self.fakeos)

    def test_enoent_from_link_is_retried(self):
        calls = []

        def link(src, dst):
            calls.append((src, dst))
            if len(calls) == 1:
                raise oserror(errno.ENOENT, src)
            return os.link(src, dst)
        self.fakeos.link = link
        lf = self.make()
        lf.lock()
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(self.clock.slept), 1)
        self.assertTrue(lf.locked())
        lf.unlock()

    def test_other_link_errors_are_raised(self):
        def link(src, dst):
            raise oserror(errno.EXDEV, src)
        self.fakeos.link = link
        lf = self.make()
        try:
            lf.lock()
        except OSError as e:
            self.assertEqual(e.errno, errno.EXDEV)
        else:
            self.fail('OSError not raised')
        # the claim is removed and the error logged
        self.assertEqual(self.files(), [])
        msgs = self.log_messages()
        self.assertEqual(len(msgs), 1)
        self.assertTrue(msgs[0].startswith('unexpected link error: '),
                        msgs[0])
        self.assertIn('Invalid cross-device link', msgs[0])

    def test_locked_is_false_when_touch_is_not_permitted(self):
        lf = self.make()
        lf.lock()

        def utime(path, times):
            raise oserror(errno.EPERM, path)
        self.fakeos.utime = utime
        self.assertFalse(lf.locked())
        del self.fakeos.utime
        self.assertTrue(lf.locked())
        lf.unlock()

    def test_locked_raises_other_touch_errors(self):
        lf = self.make()
        lf.lock()

        def utime(path, times):
            raise oserror(errno.EACCES, path)
        self.fakeos.utime = utime
        self.assertRaises(OSError, lf.locked)
        del self.fakeos.utime
        lf.unlock()

    def test_breaking_a_lock_that_cannot_be_touched(self):
        # A lock owned by another user: touching it fails with EPERM,
        # breaking goes on.
        a = self.make(lifetime=5)
        b = self.make()
        a.lock()
        self.clock.offset += 20

        def utime(path, times):
            if path == self.path:
                raise oserror(errno.EPERM, path)
            return os.utime(path, times)
        self.fakeos.utime = utime
        b.lock(timeout=100)
        del self.fakeos.utime
        self.assertTrue(b.locked())
        self.assertFalse(os.path.exists(self.claim_name(a)))
        b.unlock()



class LoggingTest(LockFileTestCase):
    def test_log_of_lock_and_unlock(self):
        lf = self.make(withlogging=True)
        lf.lock()
        lf.unlock()
        self.assertEqual(self.log_messages(),
                         ['laying claim', 'got the lock', 'unlocked'])
        # each message is followed by the stack that led to it
        text = self.log_text()
        self.assertIn('test_log_of_lock_and_unlock\n', text)
        self.assertIn('in __writelog\n', text)

    def test_every_line_of_the_stack_is_stamped(self):
        lf = self.make(withlogging=True)
        lf.lock()
        lf.unlock()
        lines = self.log_text().splitlines()
        self.assertTrue(len(lines) > 6, lines)
        for line in lines:
            self.assertTrue(re.match(r'^[A-Z][a-z]{2} \d\d \d\d:\d\d:\d\d '
                                     r'\d{4} \(\d+\) ', line), line)

    def test_log_of_contention(self):
        a = self.make()
        b = self.make(withlogging=True)
        a.lock()
        self.assertRaises(self.mod.TimeOutError, b.lock, timeout=3)
        msgs = self.log_messages()
        self.assertEqual(msgs[:2], ['laying claim', 'waiting for claim'])
        self.assertEqual(msgs[-1], 'timed out')
        # "waiting for claim" is logged once every 100 attempts
        self.assertEqual(msgs.count('waiting for claim'),
                         (len(self.clock.slept) - 1) // 100 + 1)
        a.unlock()

    def test_log_of_already_locked(self):
        lf = self.make(withlogging=True)
        lf.lock()
        self.assertRaises(self.mod.AlreadyLockedError, lf.lock)
        self.assertEqual(self.log_messages(),
                         ['laying claim', 'got the lock', 'laying claim',
                          'already locked'])
        lf.unlock()

    def test_no_log_without_logging(self):
        lf = self.make()
        lf.lock()
        lf.unlock()
        self.assertEqual(self.log_messages(), [])

    def test_log_outside_mailman(self):
        # Without Mailman's logger the log is LockFile.log in the
        # directory of tempfile.mktemp(), each line prefixed with the pid
        # and the time.
        tmpdir = os.path.join(env.VAR, 'tmp-lockfile')
        os.mkdir(tmpdir)
        self.patch(tempfile, 'tempdir', tmpdir)
        name = 'Mailman.Logging.StampedLogger'
        saved = sys.modules.get(name)
        sys.modules[name] = None
        try:
            lf = self.make(withlogging=True)
            lf.lock()
            lf.unlock()
        finally:
            if saved is None:
                del sys.modules[name]
            else:
                sys.modules[name] = saved
        text = self.read(os.path.join(tmpdir, 'LockFile.log'))
        msgs = re.findall(r'^\(%d\) \d+\.\d{3} mylock (.*)$' % os.getpid(),
                          text, re.M)
        self.assertEqual(msgs, ['laying claim', 'got the lock', 'unlocked'])
        self.assertFalse(os.path.exists(os.path.join(env.VAR, 'logs',
                                                     'locks')))


CHILD = r'''
import os, sys
sys.path.insert(0, sys.argv[1])
import paths
from Mailman.LockFile import LockFile
lf = LockFile(sys.argv[2], lifetime=int(sys.argv[3]))
lf.lock()
sys.stdout.write(lf._LockFile__tmpfname + '\n')
sys.stdout.flush()
if sys.argv[4] == 'die':
    os._exit(0)
sys.stdin.readline()
lf.unlock()
'''



class CrossProcessTest(LockFileTestCase):
    def child(self, how, lifetime=60):
        proc = subprocess.Popen(
            [env.PYTHON, '-c', CHILD, env.bin_path(''), self.path,
             str(lifetime), how],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        claim = proc.stdout.readline().decode('ascii').rstrip('\n')
        return proc, claim

    def test_lock_held_by_another_process(self):
        proc, claim = self.child('hold')
        try:
            self.assertEqual(claim, '%s.%s.%d.0' % (
                self.path, socket.gethostname(), proc.pid))
            self.assertEqual(self.read(self.path), claim)
            lf = self.make()
            self.assertFalse(lf.locked())
            self.assertRaises(self.mod.TimeOutError, lf.lock, timeout=5)
        finally:
            proc.communicate(b'\n')
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(self.files(), [])
        lf.lock()
        self.assertTrue(lf.locked())
        lf.unlock()

    def test_lock_of_a_dead_process_is_broken(self):
        proc, claim = self.child('die', lifetime=30)
        proc.wait()
        self.assertEqual(self.files(),
                         ['mylock', os.path.basename(claim)])
        lf = self.make()
        self.assertRaises(self.mod.TimeOutError, lf.lock, timeout=5)
        self.clock.offset += 30 + 10 + 2
        lf.lock(timeout=100)
        self.assertTrue(lf.locked())
        self.assertEqual(self.files(), ['mylock',
                                        os.path.basename(
                                            self.claim_name(lf))])
        lf.unlock()

    def test_transfer_to_a_child(self):
        # mailmanctl's way of handing a lock to a forked child.
        lf = self.make()
        lf.lock()
        old = self.claim_name(lf)
        rfd, wfd = os.pipe()
        pid = os.fork()
        if pid == 0:
            status = 1
            try:
                os.close(rfd)
                mine = self.mod.LockFile(self.path)
                mine._take_possession()
                ok = mine.locked()
                os.write(wfd, ('%s %s' % (ok, mine._LockFile__tmpfname))
                         .encode('ascii'))
                mine.unlock()
                status = 0
            finally:
                os._exit(status)
        os.close(wfd)
        lf._transfer_to(pid)
        new = '%s.%s.%d' % (self.path, socket.gethostname(), pid)
        self.assertEqual(self.claim_name(lf), new)
        self.assertFalse(os.path.exists(old))
        chunks = []
        while True:
            data = os.read(rfd, 1024)
            if not data:
                break
            chunks.append(data)
        os.close(rfd)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(status, 0)
        self.assertEqual(b''.join(chunks).decode('ascii'), 'True ' + new)
        # the child unlocked; the parent no longer owns the lock
        self.assertEqual(self.files(), [])
        self.assertFalse(lf._LockFile__owned)


PYTHON2 = '/usr/bin/python2'
# Mailman 2.1.39's LockFile.py, which PYTHON2 runs.
PY2_LOCKFILE = os.path.join(env.SRC, 'tests', 'fixtures', 'py2', 'LockFile.py')

# The Mailman.Logging.StampedLogger the Mailman 2.1 LockFile imports, a
# stub that appends to the file named in the environment.
PY2_LOGGER = r'''
import os
class StampedLogger:
    def __init__(self, category):
        self.fp = open(os.environ['PY2_LOCK_LOG'], 'a')
    def write(self, msg):
        self.fp.write(msg)
        self.fp.flush()
'''

# Runs under Python 2 with the Mailman 2.1 LockFile on sys.path.
PY2_CHILD = r'''
import os, sys
sys.path.insert(0, sys.argv[1])
from LockFile import LockFile, TimeOutError, NotLockedError
path, how, arg = sys.argv[2], sys.argv[3], int(sys.argv[4])
out = sys.stdout
if how == 'hold':
    lf = LockFile(path, lifetime=arg)
    lf.lock()
    out.write(lf._LockFile__tmpfname + '\n')
    out.flush()
    sys.stdin.readline()
    try:
        lf.unlock()
        out.write('unlocked\n')
    except NotLockedError:
        out.write('not locked\n')
elif how == 'die':
    lf = LockFile(path, lifetime=arg)
    lf.lock()
    out.write(lf._LockFile__tmpfname + '\n')
    out.flush()
    os._exit(0)
elif how == 'probe':
    lf = LockFile(path)
    out.write('locked=%s\n' % lf.locked())
    try:
        lf.lock(timeout=arg)
        out.write('got the lock\n')
        lf.unlock()
    except TimeOutError:
        out.write('timed out\n')
out.flush()
'''



@unittest.skipUnless(os.path.exists(PYTHON2), 'no %s' % PYTHON2)
class Python2CompatibilityTest(LockFileTestCase):
    """The lock files of Mailman 2.1 running under Python 2 and of this
    code: during an upgrade both can use the same lock directory."""

    def setUp(self):
        LockFileTestCase.setUp(self)
        with open(PY2_LOCKFILE, 'rb') as fp:
            source = fp.read()
        self.py2dir = os.path.join(env.VAR, 'py2lock')
        logging = os.path.join(self.py2dir, 'Mailman', 'Logging')
        os.makedirs(logging)
        with open(os.path.join(self.py2dir, 'LockFile.py'), 'wb') as fp:
            fp.write(source)
        for d in (os.path.dirname(logging), logging):
            with open(os.path.join(d, '__init__.py'), 'w'):
                pass
        with open(os.path.join(logging, 'StampedLogger.py'), 'w') as fp:
            fp.write(PY2_LOGGER)
        self.py2log = os.path.join(self.py2dir, 'locks.log')

    def py2(self, how, arg):
        environ = dict(os.environ, PY2_LOCK_LOG=self.py2log)
        environ.pop('PYTHONPATH', None)
        return subprocess.Popen(
            [PYTHON2, '-c', PY2_CHILD, self.py2dir, self.path, how,
             str(arg)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=environ)

    def readline(self, proc):
        """The claim name the child writes, or a failure after a minute."""
        ready, _, _ = select.select([proc.stdout], [], [], 60)
        if not ready:
            proc.kill()
            proc.wait()
            self.fail('no claim name from python2')
        return os.fsdecode(proc.stdout.readline().rstrip(b'\n'))

    def utf_8_dir(self):
        self.dir = os.path.join(self.dir, u'caf\xe9')
        os.mkdir(self.dir)
        self.path = os.path.join(self.dir, 'mylock')

    def claim_pattern(self, pid):
        return r'^%s\.%s\.%d\.\d+$' % (re.escape(self.path),
                                     re.escape(socket.gethostname()), pid)

    def test_lock_of_python_2(self):
        proc = self.py2('hold', 60)
        try:
            claim = self.readline(proc)
            # the claim and the lock file: same name pattern, contents and
            # link count as this code makes
            self.assertTrue(re.match(self.claim_pattern(proc.pid), claim),
                            claim)
            with open(self.path, 'rb') as fp:
                self.assertEqual(fp.read(), claim.encode('ascii'))
            self.assertEqual(self.nlink(self.path), 2)
            self.assertEqual(os.stat(claim).st_ino,
                             os.stat(self.path).st_ino)
            self.assertTrue(abs(self.mtime(self.path)
                                - (time.time() + 60)) <= 2)
            lf = self.make()
            self.assertFalse(lf.locked())
            # held: not broken before its lifetime and CLOCK_SLOP end
            self.clock.offset += 60 + 10 - 5
            self.assertRaises(self.mod.TimeOutError, lf.lock, timeout=3)
            self.assertEqual(self.files(), ['mylock',
                                            os.path.basename(claim)])
            self.assertEqual(self.read(self.path), claim)
            # then broken
            self.clock.offset += 10
            lf.lock(timeout=100)
            self.assertTrue(lf.locked())
            self.assertFalse(os.path.exists(claim))
            mine = self.claim_name(lf)
            self.assertTrue(re.match(self.claim_pattern(os.getpid()), mine),
                            mine)
            with open(self.path, 'rb') as fp:
                self.assertEqual(fp.read(), mine.encode('ascii'))
        finally:
            out, _ = proc.communicate(b'\n', timeout=60)
        self.assertEqual(proc.returncode, 0)
        # Python 2 finds its lock broken, as it would by its own kind
        self.assertEqual(out, b'not locked\n')
        self.assertTrue(lf.locked())
        lf.unlock()
        self.assertEqual(self.files(), [])

    def test_lock_seen_by_python_2(self):
        lf = self.make(lifetime=60)
        lf.lock()
        claim = self.claim_name(lf)
        proc = self.py2('probe', 1)
        out, _ = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(out, b'locked=False\ntimed out\n')
        self.assertTrue(lf.locked())
        self.assertEqual(self.files(), ['mylock', os.path.basename(claim)])
        # A lifetime that ended more than CLOCK_SLOP seconds ago: Python 2
        # breaks the lock, removes our claim, and takes the lock.
        lf.set_lifetime(-20)
        self.assertTrue(lf.locked())
        proc = self.py2('probe', 30)
        out, _ = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(out, b'locked=False\ngot the lock\n')
        self.assertFalse(lf.locked())
        self.assertEqual(self.files(), [])
        with open(self.py2log) as fp:
            self.assertIn('mylock lifetime has expired, breaking\n',
                          fp.read())
        lf.unlock(unconditionally=True)


    def test_dead_lock_of_python_2_in_a_utf_8_directory(self):
        self.utf_8_dir()
        proc = self.py2('die', 60)
        claim = self.readline(proc)
        proc.wait()
        self.assertEqual(proc.returncode, 0)
        self.assertTrue(re.match(self.claim_pattern(proc.pid), claim),
                        claim)
        with open(self.path, 'rb') as fp:
            self.assertEqual(fp.read(), os.fsencode(claim))
        lf = self.make()
        self.assertFalse(lf.locked())
        self.clock.offset += 60 + 10 - 5
        self.assertRaises(self.mod.TimeOutError, lf.lock, timeout=3)
        self.clock.offset += 10
        lf.lock(timeout=100)
        self.assertTrue(lf.locked())
        self.assertEqual(self.files(), ['mylock',
                                        os.path.basename(
                                            self.claim_name(lf))])
        lf.unlock()
        self.assertEqual(self.files(), [])

    def test_dead_lock_broken_by_python_2_in_a_utf_8_directory(self):
        self.utf_8_dir()
        lf = self.make(lifetime=60)
        lf.lock()
        claim = self.claim_name(lf)
        with open(self.path, 'rb') as fp:
            self.assertEqual(fp.read(), os.fsencode(claim))
        proc = self.py2('probe', 1)
        out, _ = proc.communicate(timeout=60)
        self.assertEqual(out, b'locked=False\ntimed out\n')
        self.assertEqual(self.files(), ['mylock', os.path.basename(claim)])
        # this process "dies": its lifetime ended 20 seconds ago
        lf.set_lifetime(-20)
        self.assertTrue(lf.locked())
        lf._disown()
        proc = self.py2('probe', 30)
        out, _ = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(out, b'locked=False\ngot the lock\n')
        self.assertEqual(self.files(), [])


if __name__ == '__main__':
    unittest.main()
