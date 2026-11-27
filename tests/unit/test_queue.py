# -*- coding: utf-8 -*-
"""Mailman.Queue in process: the queue files of Switchboard, and how the
runners read, recover, requeue and give up on entries.

The mail flow tests (e2e/test_delivery_failures.py, test_bounces.py) cover
the normal paths through qrunner; these tests reach the error paths that
need a corrupt file, a failing shunt or a patched setting.  The queue
format is pinned where a change could go unnoticed: entries are two
pickles at protocol 4, the message object (or its text, as bytes) followed
by the metadata dictionary; entries written by Python 2 are read too."""
from __future__ import print_function

import email
import errno
import hashlib
import io
import os
import pickle
import shutil
import socket
import ssl
import time
import unittest

from mmtest import env
from unit.base import UnitTestCase

HOST = 'localhost.localdomain'
A = 'a@example.com'
B = 'b@example.com'
C = 'c@example.com'

TEXT = """\
From: a@example.com
To: u@localhost.localdomain
Subject: Hello
Message-ID: <q1@example.com>

Body.
"""



class QueueTestCase(UnitTestCase):
    def setUp(self):
        UnitTestCase.setUp(self)
        from Mailman import Errors, MailList, Message, Pending, mm_cfg
        from Mailman.Logging.Syslog import syslog
        from Mailman.Queue import Switchboard
        self.Errors = Errors
        self.MailList = MailList
        self.Message = Message
        self.Pending = Pending
        self.mm_cfg = mm_cfg
        self.Switchboard = Switchboard
        # Log files left open by an earlier test point into the var/
        # that setUp replaced.
        syslog.close()
        self.addCleanup(syslog.close)
        self.qdir = os.path.join(mm_cfg.QUEUE_DIR, 'unittest')

    def log(self, name):
        from Mailman.Logging.Syslog import syslog
        syslog.close()
        path = os.path.join(env.VAR, 'logs', name)
        if not os.path.exists(path):
            return u''
        with io.open(path, encoding='utf-8', errors='replace') as fp:
            return fp.read()

    def message(self, text=TEXT):
        return email.message_from_string(text, self.Message.Message)

    def list_with(self, name, *members):
        """A saved, unlocked list with these members."""
        mlist = self.make_list(name)
        for addr in members:
            mlist.addNewMember(addr, password='pw')
        mlist.Save()
        mlist.Unlock()
        return mlist

    def entries(self, path, ext=None):
        if not os.path.isdir(path):
            return []
        names = sorted(os.listdir(path))
        if ext:
            names = [n for n in names if n.endswith(ext)]
        return names

    def read_entry(self, path):
        """(message object or text, metadata, raw bytes) of a queue file."""
        with open(path, 'rb') as fp:
            raw = fp.read()
        with open(path, 'rb') as fp:
            msg = pickle.load(fp)
            pos = fp.tell()
            data = pickle.load(fp)
        return msg, data, raw, pos


# -- Switchboard --------------------------------------------------------------



class SwitchboardFormatTest(QueueTestCase):
    def test_entry_is_message_pickle_then_metadata_pickle(self):
        sw = self.Switchboard.Switchboard(self.qdir)
        msg = self.message()
        fb = sw.enqueue(msg, {'listname': 'u'}, received_time=1234567890.5,
                        tolist=1, _volatile='gone')
        # <received time>+<sha1 of the pickle, list name and time>
        when, digest = fb.split('+')
        self.assertEqual(when, '1234567890.5')
        self.assertEqual(len(digest), 40)
        int(digest, 16)
        path = os.path.join(self.qdir, fb + '.pck')
        self.assertEqual(self.entries(self.qdir), [fb + '.pck'])
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o660)
        stored, data, raw, pos = self.read_entry(path)
        # The message object itself, pickled with protocol 4, and the
        # metadata the same way.
        self.assertTrue(isinstance(stored, self.Message.Message))
        self.assertEqual(raw[:2], b'\x80\x04')
        self.assertEqual(raw[pos:pos + 2], b'\x80\x04')
        self.assertEqual(stored['message-id'], '<q1@example.com>')
        # Keys starting with "_" are dropped, the schema version is added
        # and _parsemsg says whether the message is text.
        self.assertEqual(data, {'listname': 'u', 'tolist': 1,
                                'received_time': 1234567890.5,
                                'version': 4, '_parsemsg': False})
        self.assertEqual([type(k) for k in data], [str] * len(data))

    def test_received_time_defaults_to_now(self):
        sw = self.Switchboard.Switchboard(self.qdir)
        before = time.time()
        fb = sw.enqueue(self.message(), listname='u')
        after = time.time()
        when = float(fb.split('+')[0])
        self.assertTrue(before <= when <= after)
        msg, data = sw.dequeue(fb)
        self.assertEqual(data['received_time'], when)

    def test_plaintext_entry_is_the_text_as_bytes(self):
        sw = self.Switchboard.Switchboard(self.qdir)
        fb = sw.enqueue(TEXT, listname='u', _plaintext=1)
        stored, data, raw, pos = self.read_entry(
            os.path.join(self.qdir, fb + '.pck'))
        self.assertEqual(stored, TEXT.encode())
        self.assertEqual(raw[:2], b'\x80\x04')
        self.assertEqual(raw[pos:pos + 2], b'\x80\x04')
        self.assertIs(data['_parsemsg'], True)
        self.assertEqual(data['version'], 4)
        self.assertNotIn('_plaintext', data)
        # dequeue() parses the text into a Mailman message.
        msg, data = sw.dequeue(fb)
        self.assertTrue(isinstance(msg, self.Message.Message))
        self.assertEqual(msg['subject'], 'Hello')
        self.assertEqual(msg.get_payload(), 'Body.\n')

    def test_message_object_with_plaintext_flag_is_stored_as_text(self):
        sw = self.Switchboard.Switchboard(self.qdir)
        msg = self.message()
        fb = sw.enqueue(msg, listname='u', _plaintext=1)
        stored, data, raw, pos = self.read_entry(
            os.path.join(self.qdir, fb + '.pck'))
        # The text as it is parsed back into the same message: without
        # an envelope header that the message does not have.
        self.assertEqual(stored, TEXT.encode())
        self.assertTrue(data['_parsemsg'])

    def test_dequeue_keeps_a_backup_until_finish(self):
        sw = self.Switchboard.Switchboard(self.qdir)
        fb = sw.enqueue(self.message(), listname='u')
        msg, data = sw.dequeue(fb)
        self.assertEqual(msg['subject'], 'Hello')
        self.assertEqual(self.entries(self.qdir), [fb + '.bak'])
        self.assertEqual(sw.files(), [])
        self.assertEqual(sw.files('.bak'), [fb])
        sw.finish(fb)
        self.assertEqual(self.entries(self.qdir), [])

    def test_finish_preserve_moves_the_backup_to_the_bad_queue(self):
        bad = self.mm_cfg.BADQUEUE_DIR
        if os.path.isdir(bad):
            shutil.rmtree(bad)
        sw = self.Switchboard.Switchboard(self.qdir)
        first = sw.enqueue(self.message(), listname='u')
        second = sw.enqueue(self.message(), listname='v')
        for fb in (first, second):
            sw.dequeue(fb)
            # The bad queue is made by the first one and reused.
            sw.finish(fb, preserve=True)
        self.assertEqual(self.entries(bad),
                         sorted([first + '.psv', second + '.psv']))
        self.assertEqual(os.stat(bad).st_mode & 0o777, 0o770)
        self.assertEqual(self.entries(self.qdir), [])
        msg, data, raw, pos = self.read_entry(
            os.path.join(bad, first + '.psv'))
        self.assertEqual(data['listname'], 'u')

    def test_finish_without_backup_is_logged(self):
        sw = self.Switchboard.Switchboard(self.qdir)
        sw.finish('1.0+' + '0' * 40)
        log = self.log('error')
        self.assertIn(u'Failed to unlink/preserve backup file: %s\n'
                      u'[Errno 2] No such file or directory'
                      % os.path.join(self.qdir, '1.0+' + '0' * 40 + '.bak'),
                      log)

    def test_dequeue_of_a_missing_entry_raises(self):
        sw = self.Switchboard.Switchboard(self.qdir)
        try:
            sw.dequeue('1.0+' + '0' * 40)
        except IOError as e:
            self.assertEqual(e.errno, errno.ENOENT)
        else:
            self.fail('no IOError')

    def test_queue_directory_is_made_group_writable(self):
        if os.path.isdir(self.qdir):
            shutil.rmtree(self.qdir)
        self.Switchboard.Switchboard(self.qdir)
        # (The set-group-ID bit comes from qfiles/.)
        self.assertEqual(os.stat(self.qdir).st_mode & 0o777, 0o770)
        # An existing directory is fine.
        self.Switchboard.Switchboard(self.qdir)



class SwitchboardFilesTest(QueueTestCase):
    def touch(self, name):
        if not os.path.isdir(self.qdir):
            os.mkdir(self.qdir)
        with open(os.path.join(self.qdir, name), 'wb'):
            pass

    def test_files_are_in_received_order(self):
        sw = self.Switchboard.Switchboard(self.qdir)
        late = sw.enqueue(self.message(), listname='a', received_time=300.0)
        early = sw.enqueue(self.message(), listname='b', received_time=1.5)
        middle = sw.enqueue(self.message(), listname='c',
                            received_time=20.25)
        # Other files in the directory are ignored.
        self.touch('5.0+' + 'a' * 40 + '.pck.tmp')
        self.touch('6.0+' + 'b' * 40 + '.bak')
        self.touch('7.0+' + 'c' * 40 + '.psv')
        self.assertEqual(sw.files(), [early, middle, late])
        self.assertEqual(sw.files('.bak'), ['6.0+' + 'b' * 40])

    def test_entries_with_the_same_time_are_all_listed(self):
        sw = self.Switchboard.Switchboard(self.qdir)
        one = sw.enqueue(self.message(), listname='a', received_time=10.0)
        two = sw.enqueue(self.message(), listname='b', received_time=10.0)
        three = sw.enqueue(self.message(), listname='c', received_time=9.0)
        files = sw.files()
        self.assertEqual(len(files), 3)
        self.assertEqual(files[0], three)
        self.assertEqual(sorted(files[1:]), sorted([one, two]))

    def test_slices_divide_the_hash_space(self):
        sw = self.Switchboard.Switchboard(self.qdir)
        allfiles = [sw.enqueue(self.message(), listname='l%d' % i,
                               received_time=float(i)) for i in range(30)]
        # The ends of the hash space.
        for digest in ('0' * 40, 'f' * 40, '8' + '0' * 39, '7' + 'f' * 39):
            self.touch('100.0+%s.pck' % digest)
            allfiles.append('100.0+' + digest)
        seen = []
        for i in range(3):
            part = self.Switchboard.Switchboard(self.qdir, i, 3).files()
            seen.extend(part)
            for fb in part:
                digest = int(fb.split('+')[1], 16)
                self.assertTrue(i * (2 ** 160) // 3 <= digest <
                                (i + 1) * (2 ** 160) // 3, (i, fb))
        self.assertEqual(sorted(seen), sorted(allfiles))
        # Two slices split at the middle of the hash space.
        low = self.Switchboard.Switchboard(self.qdir, 0, 2).files()
        high = self.Switchboard.Switchboard(self.qdir, 1, 2).files()
        self.assertIn('100.0+' + '7' + 'f' * 39, low)
        self.assertIn('100.0+' + '8' + '0' * 39, high)
        self.assertIn('100.0+' + '0' * 40, low)
        self.assertIn('100.0+' + 'f' * 40, high)



class SwitchboardRecoverTest(QueueTestCase):
    """An entry left as .bak (a runner died while it was being processed)
    is made a .pck again when a runner starts, at most twice: the third
    time it is moved to the bad queue as .psv."""

    def crash(self, sw, fb):
        """Leave fb as a backup, as a runner that dies does."""
        sw.dequeue(fb)
        self.assertEqual(self.entries(self.qdir), [fb + '.bak'])

    def test_backup_is_recovered_and_counted(self):
        sw = self.Switchboard.Switchboard(self.qdir)
        fb = sw.enqueue(self.message(), listname='u')
        bad = self.mm_cfg.BADQUEUE_DIR
        for count in (1, 2):
            self.crash(sw, fb)
            self.Switchboard.Switchboard(self.qdir, recover=True)
            self.assertEqual(self.entries(self.qdir), [fb + '.pck'])
            msg, data, raw, pos = self.read_entry(
                os.path.join(self.qdir, fb + '.pck'))
            self.assertEqual(data['_bak_count'], count)
            self.assertEqual(msg['subject'], 'Hello')
            self.assertEqual(raw[pos:pos + 2], b'\x80\x04')
        # dequeue() hands the count to the runner.
        msg, data = sw.dequeue(fb)
        self.assertEqual(data['_bak_count'], 2)
        self.Switchboard.Switchboard(self.qdir, recover=True)
        self.assertEqual(self.entries(self.qdir), [])
        self.assertEqual(self.entries(bad), [fb + '.psv'])
        self.assertIn(u'.bak file max count, preserving file: ' + fb,
                      self.log('error'))
        msg, data, raw, pos = self.read_entry(os.path.join(bad, fb + '.psv'))
        self.assertEqual(data['_bak_count'], 3)

    def test_plaintext_backup_stays_text(self):
        sw = self.Switchboard.Switchboard(self.qdir)
        fb = sw.enqueue(TEXT, listname='u', _plaintext=1)
        self.crash(sw, fb)
        self.Switchboard.Switchboard(self.qdir, recover=True)
        msg, data, raw, pos = self.read_entry(
            os.path.join(self.qdir, fb + '.pck'))
        self.assertEqual(msg, TEXT.encode())
        self.assertEqual(data['_bak_count'], 1)
        self.assertTrue(data['_parsemsg'])

    def test_unreadable_backup_is_preserved(self):
        os.mkdir(self.qdir)
        fb = '1000.0+' + '1' * 40
        with open(os.path.join(self.qdir, fb + '.bak'), 'wb') as fp:
            fp.write(b'not a pickle\n')
        self.Switchboard.Switchboard(self.qdir, recover=True)
        self.assertEqual(self.entries(self.qdir), [])
        self.assertEqual(self.entries(self.mm_cfg.BADQUEUE_DIR),
                         [fb + '.psv'])
        log = self.log('error')
        self.assertIn(u'Unpickling .bak exception: ', log)
        self.assertIn(u'preserving file: ' + fb, log)

    def test_backup_without_metadata_is_preserved(self):
        from Mailman import Storage
        os.mkdir(self.qdir)
        fb = '1000.0+' + '2' * 40
        with open(os.path.join(self.qdir, fb + '.bak'), 'wb') as fp:
            fp.write(Storage.dumps(self.message()))
        self.Switchboard.Switchboard(self.qdir, recover=True)
        self.assertEqual(self.entries(self.mm_cfg.BADQUEUE_DIR),
                         [fb + '.psv'])
        log = self.log('error')
        self.assertIn(u'Unpickling .bak exception: ', log)
        self.assertIn(u'\npreserving file: ' + fb, log)

    def test_only_the_own_slice_is_recovered(self):
        os.mkdir(self.qdir)
        sw = self.Switchboard.Switchboard(self.qdir)
        fbs = [sw.enqueue(self.message(), listname='l%d' % i)
               for i in range(8)]
        for fb in fbs:
            sw.dequeue(fb)
        self.Switchboard.Switchboard(self.qdir, 0, 2, recover=True)
        low = set(self.Switchboard.Switchboard(self.qdir, 0, 2).files())
        self.assertEqual(sorted(low), sorted(
            fb for fb in fbs if int(fb.split('+')[1], 16) < 2 ** 159))
        self.assertEqual(
            sorted(self.entries(self.qdir, '.bak')),
            sorted(fb + '.bak' for fb in fbs if fb not in low))


# -- Stored data -------------------------------------------------------------

# A message with an envelope header, a From_ line in the body and raw
# 8-bit bytes in a header and the body.
TEXT8 = (b'From probe@example.org  Wed Nov 25 12:00:00 2026\n'
         b'From: a@example.com\nTo: u@localhost.localdomain\n'
         b'Subject: Gr\xfc\xdfe\nMessage-ID: <q8@example.com>\n\n'
         b'From the body\n8-bit \xe9\n')



class SwitchboardStoredDataTest(QueueTestCase):
    """Entries come back as they were queued, and entries written by
    Python 2 in either form read as the message and metadata 2.1.39
    finds in them."""

    def setUp(self):
        QueueTestCase.setUp(self)
        from Mailman import Storage
        self.Storage = Storage

    def message8(self):
        return self.Message.message_from_bytes(TEXT8)

    def raw_entry(self, path):
        """(raw message, raw metadata, bytes, offset of the metadata)."""
        Storage = self.Storage
        with open(path, 'rb') as fp:
            raw = fp.read()
        fp = io.BytesIO(raw)
        msg = Storage.load_pickle(fp)
        pos = fp.tell()
        data = Storage.load_pickle(fp)
        self.assertEqual(fp.tell(), len(raw))
        return msg, data, raw, pos

    def test_file_name(self):
        # <received time>+<sha1 of the message pickle, the list name and
        # the time>.
        now = 1764072000.125
        self.patch(time, 'time', lambda: now)
        sw = self.Switchboard.Switchboard(self.qdir)
        fb = sw.enqueue(self.message8(), listname='u')
        msg, data, raw, pos = self.raw_entry(
            os.path.join(self.qdir, fb + '.pck'))
        self.assertEqual(fb, '1764072000.125+' + hashlib.sha1(
            raw[:pos] + b'u' + b'1764072000.125').hexdigest())
        fb = sw.enqueue(self.message8(), received_time=17.5)
        msg, data, raw, pos = self.raw_entry(
            os.path.join(self.qdir, fb + '.pck'))
        self.assertEqual(fb, '17.5+' + hashlib.sha1(
            raw[:pos] + b'--nolist--' + b'1764072000.125').hexdigest())

    def test_enqueue_then_dequeue_gives_the_same(self):
        from email.header import Header
        subject = Header('[u] Gr\xfc\xdfe', 'iso-8859-1',
                         header_name='Subject')
        sw = self.Switchboard.Switchboard(self.qdir)
        metadata = {
            'listname': 'u', 'tolist': 1, 'approved': True,
            'isdigest': False, 'received_time': 1234567890.5,
            'deliver_until': 1234567999.25, 'last_recip_count': 2,
            'recips': ['a@example.com', 'b\udce9@example.com'],
            'undelivered': [['a@example.com'], ['b@example.com']],
            'pipeline': ['CookHeaders', 'ToOutgoing'],
            'add-dup-header': {'a@example.com': True},
            'rejection_notice': 'Gr\udcfc\udcdfe', 'realname': 'Grüße',
            'whichq': self.qdir,
            'origsubj': subject, 'stripped_subject': Header('Hi'),
            'add_header': {'From': Header('Ann', 'utf-8'),
                           'Cc': 'c@example.com'},
        }
        notice = self.Message.UserNotification(
            ['a@example.com'], 'u-bounces@example.com', 'Gr\xfc\xdfe',
            'Text \xfc\n', 'de')
        for msg, plaintext in ((self.message8(), 0), (self.message8(), 1),
                               (self.message(), 0), (notice, 0),
                               (TEXT, 1), (TEXT8, 1),
                               (TEXT8.decode('ascii', 'surrogateescape'), 1)):
            with self.subTest(msg=msg, plaintext=plaintext):
                fb = sw.enqueue(msg, metadata, _plaintext=plaintext)
                got, data = sw.dequeue(fb)
                sw.finish(fb)
                if isinstance(msg, bytes):
                    want = msg
                elif isinstance(msg, str):
                    want = msg.encode('ascii', 'surrogateescape')
                else:
                    want = msg.as_stored_bytes()
                    self.assertIs(type(got), type(msg))
                self.assertTrue(isinstance(got, self.Message.Message))
                self.assertEqual(got.as_stored_bytes(), want)
                self.assertEqual(data, dict(
                    metadata, version=4, _parsemsg=bool(
                        plaintext or isinstance(msg, (str, bytes)))))
                # Header values come back as Header objects.
                self.assertIs(type(data['origsubj']), Header)
                self.assertEqual(data['origsubj'].encode(),
                                 '=?iso-8859-1?q?=5Bu=5D_Gr=FC=DFe?=')
                self.assertIs(data['approved'], True)
                self.assertIs(data['tolist'], 1)
        self.assertEqual(notice.recips, ['a@example.com'])

    def install(self, label, data, ext='.pck'):
        if not os.path.isdir(self.qdir):
            os.mkdir(self.qdir)
        fb = os.path.basename(label)[:-4]
        with open(os.path.join(self.qdir, fb + ext), 'wb') as fp:
            fp.write(data)
        return fb

    def test_entries_of_the_fixtures(self):
        from unit import test_storage
        entries = 0
        for label, data in test_storage.queue_fixtures():
            if label not in test_storage.QUEUE_METADATA or \
                    label.endswith('.db'):
                continue
            with self.subTest(label):
                fb = self.install(label, data)
                sw = self.Switchboard.Switchboard(self.qdir)
                msg, metadata = sw.dequeue(fb)
                self.assertEqual(
                    msg.as_stored_bytes(),
                    test_storage.queue_message_reference(label))
                self.assertEqual(metadata, test_storage.QUEUE_METADATA[label])
                for k, v in metadata.items():
                    self.assertIs(type(v),
                                  type(test_storage.QUEUE_METADATA[label][k]))
                sw.finish(fb)
                entries += 1
        self.assertEqual(entries, 15)

    def py2_entry(self):
        with open(os.path.join(env.SRC, 'tests', 'fixtures', 'py2',
                               'qfile.pck'), 'rb') as fp:
            return fp.read()

    def py2_text(self):
        with open(os.path.join(env.SRC, 'tests', 'fixtures', 'py2',
                               'qfile.eml'), 'rb') as fp:
            return fp.read()

    def test_python2_entry_is_unshunted_with_the_same_bytes(self):
        # What bin/unshunt does with an entry Python 2 left in the shunt
        # queue: the entry made of it holds the same message, now in
        # the format of this version.
        shunt = self.Switchboard.Switchboard(self.qdir)
        inq = self.Switchboard.Switchboard(self.qdir + '-in')
        fb = self.install('1764072000.5+' + '6' * 40 + '.pck',
                          self.py2_entry())
        msg, data = shunt.dequeue(fb)
        self.assertEqual(msg.as_stored_bytes(), self.py2_text())
        self.assertEqual(data['version'], 3)
        self.assertIs(data['_parsemsg'], False)
        new = inq.enqueue(msg, data)
        shunt.finish(fb)
        stored, meta, raw, pos = self.raw_entry(
            os.path.join(self.qdir + '-in', new + '.pck'))
        self.assertEqual(raw[:2], b'\x80\x04')
        self.assertEqual(meta['version'], 4)
        self.assertEqual(new.split('+')[0], '1764072000.5')
        msg, data = inq.dequeue(new)
        self.assertEqual(msg.as_stored_bytes(), self.py2_text())
        self.assertEqual(data, {
            'listname': 'test', 'tolist': 1, 'version': 4,
            'received_time': 1764072000.5, '_parsemsg': False,
            'rejection_notice': 'Gr\udcfc\udcdfe', 'realname': 'Grüße'})

    def test_unreadable_entries_are_kept(self):
        # dequeue() raises for an entry it cannot read, leaving it as
        # .bak, which the runner moves to the bad queue.
        from unit import test_storage
        for label, data in (
                # Up to 2.1.4 the .pck file held the message only.
                ('2.1.3/qfiles/shunt/1795539663.024691+'
                 'da74b9981e929eacc9fac1bc084a1adc71ea04e3.pck', None),
                ('1000.0+' + '4' * 40 + '.pck', b"S'truncated\\n"),
                ('1001.0+' + '5' * 40 + '.pck', b'(lp0\n.' * 2)):
            with self.subTest(label):
                if data is None:
                    data = test_storage.queue_fixture(label)
                fb = self.install(label, data)
                sw = self.Switchboard.Switchboard(self.qdir)
                self.assertRaises(self.Storage.CorruptDataError,
                                  sw.dequeue, fb)
                self.assertEqual(self.entries(self.qdir), [fb + '.bak'])
                with open(os.path.join(self.qdir, fb + '.bak'), 'rb') as fp:
                    self.assertEqual(fp.read(), data)
                sw.finish(fb, preserve=True)

    def test_values_that_cannot_be_stored(self):
        import email.policy
        sw = self.Switchboard.Switchboard(self.qdir)
        self.assertRaises(TypeError, sw.enqueue, self.message(),
                          listname='u', odd=object())
        self.assertRaises(TypeError, sw.enqueue, email.message_from_string(
            TEXT, policy=email.policy.default), listname='u')
        # Nothing is written.
        self.assertEqual(self.entries(self.qdir), [])

    def test_message_text_keeps_its_bytes(self):
        # A message given as text, decoded from UTF-8 with surrogate
        # escapes as the mail scripts decode their input, is stored as
        # those bytes.
        raw = (b'From: a@example.com\nSubject: caf\xc3\xa9 \xff\n\n'
               b'Gr\xc3\xbc\xc3\x9fe \xe5\xb1\xb1\n')
        sw = self.Switchboard.Switchboard(self.qdir)
        fb = sw.enqueue(raw.decode('utf-8', 'surrogateescape'),
                        listname='u', _plaintext=1)
        msg, data, stored, pos = self.raw_entry(
            os.path.join(self.qdir, fb + '.pck'))
        self.assertEqual(msg, raw)
        msg, data = sw.dequeue(fb)
        sw.finish(fb)
        self.assertEqual(msg.as_stored_bytes(), raw)

    def test_python2_entry_is_recovered_with_its_message(self):
        # The message stays as Python 2 wrote it; only the metadata is
        # written again, with the count.
        data = self.py2_entry()
        fb = self.install('1764072000.5+' + '6' * 40 + '.pck', data, '.bak')
        self.Switchboard.Switchboard(self.qdir, recover=True)
        msg, meta, raw, pos = self.raw_entry(
            os.path.join(self.qdir, fb + '.pck'))
        self.assertEqual(raw[:pos], data[:pos])
        self.assertEqual(raw[pos:pos + 2], b'\x80\x04')
        self.assertEqual(meta['_bak_count'], 1)
        self.assertEqual(meta['version'], 3)
        msg, metadata = self.Switchboard.Switchboard(self.qdir).dequeue(fb)
        self.assertEqual(msg.as_stored_bytes(), self.py2_text())
        self.assertEqual(metadata['_bak_count'], 1)
        self.assertEqual(metadata['rejection_notice'], 'Gr\udcfc\udcdfe')

    def test_unreadable_metadata_of_a_backup_is_preserved(self):
        for n, meta in enumerate((b'(lp0\n.', b"(dp0\nS'_bak_count'\n"
                                  b"p1\nS'x'\np2\ns.")):
            with self.subTest(meta=meta):
                fb = '100%d.0+%s' % (n, str(n) * 40)
                self.install(fb + '.bak', self.Storage.dumps(
                    self.message()) + meta, '.bak')
                self.Switchboard.Switchboard(self.qdir, recover=True)
                self.assertIn(fb + '.psv',
                              self.entries(self.mm_cfg.BADQUEUE_DIR))
                self.assertIn(u'preserving file: ' + fb, self.log('error'))


# -- Runner -------------------------------------------------------------------



class RunnerTestCase(QueueTestCase):
    def setUp(self):
        QueueTestCase.setUp(self)
        from Mailman.Queue.Runner import Runner
        self.Runner = Runner
        self.list_with('u', A)
        test = self

        class TestRunner(Runner):
            QDIR = self.qdir
            disposed = []

            def _dispose(self, mlist, msg, msgdata):
                self.disposed.append((mlist.internal_name(), msg['subject'],
                                      dict(msgdata)))
                return test.dispose(self, mlist, msg, msgdata)

        self.TestRunner = TestRunner

    def dispose(self, runner, mlist, msg, msgdata):
        return False

    def runner(self):
        r = self.TestRunner()
        self.addCleanup(r._cleanup)
        return r

    def enqueue(self, **kws):
        kws.setdefault('listname', 'u')
        sw = self.Switchboard.Switchboard(self.qdir)
        return sw.enqueue(self.message(), **kws)

    def shunted(self):
        sw = self.Switchboard.Switchboard(self.mm_cfg.SHUNTQUEUE_DIR)
        return [(fb,) + sw.dequeue(fb) for fb in sw.files()]



class RunnerTest(RunnerTestCase):
    def test_entry_is_disposed_and_removed(self):
        self.enqueue(tolist=1)
        r = self.runner()
        self.assertEqual(r._oneloop(), 1)
        self.assertEqual(len(r.disposed), 1)
        name, subject, data = r.disposed[0]
        self.assertEqual((name, subject), ('u', 'Hello'))
        # The runner sets the language of the message.
        self.assertEqual(data['lang'], 'en')
        self.assertEqual(data['tolist'], 1)
        self.assertEqual(self.entries(self.qdir), [])

    def test_exception_in_dispose_shunts_the_message(self):
        def dispose(runner, mlist, msg, msgdata):
            raise RuntimeError('boom')
        self.dispose = dispose
        self.enqueue(tolist=1)
        r = self.runner()
        r._oneloop()
        self.assertEqual(self.entries(self.qdir), [])
        shunted = self.shunted()
        self.assertEqual(len(shunted), 1)
        fb, msg, data = shunted[0]
        self.assertEqual(msg['subject'], 'Hello')
        # whichq tells bin/unshunt where the message came from.
        self.assertEqual(data['whichq'], self.qdir)
        self.assertEqual(data['listname'], 'u')
        self.assertEqual(data['tolist'], 1)
        log = self.log('error')
        self.assertIn(u'Uncaught runner exception: boom', log)
        self.assertIn(u'RuntimeError: boom', log)
        self.assertIn(u'SHUNTING: ' + fb, log)

    def test_failed_shunt_preserves_the_entry(self):
        def dispose(runner, mlist, msg, msgdata):
            raise RuntimeError('boom')
        self.dispose = dispose

        def enqueue(*args, **kws):
            raise IOError(errno.ENOSPC, 'No space left on device')
        fb = self.enqueue()
        r = self.runner()
        r._shunt.enqueue = enqueue
        r._oneloop()
        self.assertEqual(self.entries(self.qdir), [])
        self.assertEqual(self.entries(self.mm_cfg.BADQUEUE_DIR),
                         [fb + '.psv'])
        self.assertEqual(self.shunted(), [])
        log = self.log('error')
        self.assertIn(u'Uncaught runner exception: boom', log)
        self.assertIn(u'Uncaught runner exception: [Errno 28] No space left '
                      u'on device', log)
        self.assertIn(u'SHUNTING FAILED, preserving original entry: ' + fb,
                      log)

    def test_message_that_cannot_be_written_is_shunted_as_it_came(self):
        # A message that a handler left unable to be written: Python 2
        # shunted it; the original entry goes to the shunt queue, and is
        # kept in the bad queue as well.
        def dispose(runner, mlist, msg, msgdata):
            msg['Subject'] = 'changed'
            msg._payload = object()
            msgdata['seen'] = 1
            raise RuntimeError('boom')
        self.dispose = dispose
        fb = self.enqueue(tolist=1)
        r = self.runner()
        r._oneloop()
        self.assertEqual(self.entries(self.qdir), [])
        self.assertEqual(self.entries(self.mm_cfg.BADQUEUE_DIR),
                         [fb + '.psv'])
        shunted = self.shunted()
        self.assertEqual(len(shunted), 1)
        sfb, msg, data = shunted[0]
        self.assertEqual(msg['subject'], 'Hello')
        self.assertEqual(msg.as_bytes(), self.message().as_bytes())
        self.assertEqual(data['whichq'], self.qdir)
        self.assertEqual(data['tolist'], 1)
        self.assertEqual(data['seen'], 1)
        log = self.log('error')
        self.assertIn(u'SHUNTING FAILED, preserving original entry: ' + fb,
                      log)
        self.assertIn(u'SHUNTING: ' + sfb, log)

    def write_truncated(self):
        # The message without the metadata.
        from Mailman import Storage
        if not os.path.isdir(self.qdir):
            os.mkdir(self.qdir)
        fb = '1000.0+' + '3' * 40
        with open(os.path.join(self.qdir, fb + '.pck'), 'wb') as fp:
            fp.write(Storage.dumps(self.message()))
        return fb

    def test_truncated_entry_is_preserved(self):
        fb = self.write_truncated()
        good = self.enqueue()
        r = self.runner()
        self.assertEqual(r._oneloop(), 2)
        # The runner goes on with the next entry.
        self.assertEqual(len(r.disposed), 1)
        self.assertEqual(self.entries(self.mm_cfg.BADQUEUE_DIR),
                         [fb + '.psv'])
        log = self.log('error')
        self.assertIn(u'Uncaught runner exception: ', log)
        self.assertIn(u'CorruptDataError', log)
        self.assertIn(u'Skipping and preserving unparseable message: ' + fb,
                      log)
        self.assertNotIn(good, log)

    def test_unparseable_entry_is_dropped_when_bad_messages_are_not_kept(self):
        self.patch(self.mm_cfg, 'QRUNNER_SAVE_BAD_MESSAGES', 0)
        fb = self.write_truncated()
        r = self.runner()
        r._oneloop()
        self.assertEqual(self.entries(self.qdir), [])
        self.assertEqual(self.entries(self.mm_cfg.BADQUEUE_DIR), [])
        self.assertIn(u'Ignoring unparseable message: ' + fb,
                      self.log('error'))

    def test_message_for_a_missing_list_is_shunted(self):
        self.enqueue(listname='nosuch')
        r = self.runner()
        r._oneloop()
        self.assertEqual(r.disposed, [])
        fb, msg, data = self.shunted()[0]
        self.assertEqual(data['listname'], 'nosuch')
        self.assertNotIn('whichq', data)
        log = self.log('error')
        self.assertIn(u'error opening list: nosuch', log)
        self.assertIn(u'Dequeuing message destined for missing list: nosuch',
                      log)

    def test_entry_without_list_goes_to_the_site_list(self):
        # The test install has the site list "mailman".
        sw = self.Switchboard.Switchboard(self.qdir)
        sw.enqueue(self.message())
        r = self.runner()
        r._oneloop()
        self.assertEqual(r.disposed[0][0], 'mailman')

    def test_dispose_returning_true_requeues_the_message(self):
        def dispose(runner, mlist, msg, msgdata):
            msgdata['seen'] = msgdata.get('seen', 0) + 1
            return True
        self.dispose = dispose
        self.enqueue(received_time=1000.0)
        r = self.runner()
        r._oneloop()
        sw = self.Switchboard.Switchboard(self.qdir)
        files = sw.files()
        self.assertEqual(len(files), 1)
        # The received time, and so the place in the queue, is kept.
        self.assertTrue(files[0].startswith('1000.0+'))
        msg, data = sw.dequeue(files[0])
        self.assertEqual(data['seen'], 1)
        self.assertEqual(data['lang'], 'en')

    def test_child_processes_are_reaped(self):
        def dispose(runner, mlist, msg, msgdata):
            pid = os.fork()
            if pid == 0:
                os._exit(0)
            msgdata['_kids'] = {pid: 'child'}
            return False
        self.dispose = dispose
        self.enqueue()
        r = self.runner()
        r._oneloop()
        r._cleanup()
        self.assertEqual(r._kids, {})

    def test_base_dispose_is_abstract(self):
        r = self.runner()
        self.assertRaises(NotImplementedError, self.Runner._dispose, r,
                          None, None, None)

    def test_keyboard_interrupt_ends_the_loop(self):
        r = self.runner()
        calls = []

        def oneloop():
            raise KeyboardInterrupt
        r._oneloop = oneloop
        r._cleanup = lambda: calls.append('cleanup')
        r.run()
        self.assertEqual(calls, ['cleanup'])

    def test_idle_runner_sleeps(self):
        r = self.runner()
        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            r.stop()
        self.patch(time, 'sleep', sleep)
        r.run()
        self.assertEqual(sleeps, [self.mm_cfg.QRUNNER_SLEEP_TIME])

    def test_long_sleep_ends_when_the_runner_is_stopped(self):
        # On Python 2 the SIGTERM or SIGINT that stopped a runner also
        # ended the sleep it was in (time.sleep() returned after the
        # handler); the retry runner sleeps for 15 minutes, which
        # mailmanctl stop must not wait for.
        from Mailman.Queue.RetryRunner import RetryRunner
        r = RetryRunner()
        self.addCleanup(r._cleanup)
        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) == 3:
                r.stop()
        self.patch(time, 'sleep', sleep)
        r._snooze(0)
        self.assertEqual(sleeps, [1, 1, 1])

    def test_busy_runner_does_not_sleep(self):
        self.enqueue()
        r = self.runner()
        sleeps = []
        self.patch(time, 'sleep', sleeps.append)
        r._snooze(r._oneloop())
        self.assertEqual(sleeps, [])
        r.SLEEPTIME = 0
        r._snooze(0)
        self.assertEqual(sleeps, [])

    def test_stop_ends_the_slice_early(self):
        def dispose(runner, mlist, msg, msgdata):
            runner.stop()
            return False
        self.dispose = dispose
        self.enqueue(received_time=1.0)
        self.enqueue(received_time=2.0)
        r = self.runner()
        self.assertEqual(r._oneloop(), 2)
        self.assertEqual(len(r.disposed), 1)
        self.assertEqual(len(self.Switchboard.Switchboard(self.qdir).files()),
                         1)

    def test_backups_are_recovered_when_the_runner_starts(self):
        sw = self.Switchboard.Switchboard(self.qdir)
        fb = self.enqueue()
        sw.dequeue(fb)
        r = self.runner()
        self.assertEqual(r._switchboard.files(), [fb])
        r._oneloop()
        self.assertEqual(r.disposed[0][2]['_bak_count'], 1)


# -- OutgoingRunner -----------------------------------------------------------



class OutgoingRunnerTest(QueueTestCase):
    def setUp(self):
        QueueTestCase.setUp(self)
        from Mailman.Queue.OutgoingRunner import OutgoingRunner
        self.mlist = self.list_with('u', A, B)
        self.r = OutgoingRunner()
        self.addCleanup(self.r._cleanup)
        self.calls = []
        self.snoozes = []
        self.r._snooze = self.snoozes.append

    def fail_with(self, exc):
        def func(mlist, msg, msgdata):
            self.calls.append(msgdata.get('recips'))
            if exc is not None:
                raise exc
        self.r._func = func

    def dispose(self, **msgdata):
        mlist = self.MailList.MailList('u', lock=0)
        msgdata.setdefault('recips', [A, B])
        return self.r._dispose(mlist, self.message(), msgdata)

    def test_delivery_module_is_looked_up_once(self):
        from Mailman.Handlers import SMTPDirect
        self.assertTrue(self.r._func is SMTPDirect.process)

    def test_message_not_due_yet_stays(self):
        self.fail_with(None)
        self.assertTrue(self.dispose(deliver_after=time.time() + 3600))
        self.assertEqual(self.calls, [])
        self.assertFalse(self.dispose(deliver_after=time.time() - 1))
        self.assertEqual(self.calls, [[A, B]])

    def test_socket_error_is_logged_once_and_the_message_kept(self):
        # A socket.error escaping the delivery module (SMTPDirect catches
        # its own) means the SMTP server cannot be reached: the message
        # stays in the queue, the runner sleeps, and the error is logged
        # only until a delivery succeeds again.
        self.fail_with(socket.error(errno.ECONNREFUSED, 'Connection refused'))
        self.assertTrue(self.dispose())
        self.assertTrue(self.dispose())
        self.assertEqual(self.snoozes, [0, 0])
        port = self.mm_cfg.SMTPPORT
        line = u'Cannot connect to SMTP server 127.0.0.1 on port %s' % port
        self.assertEqual(self.log('error').count(line), 1)
        self.fail_with(None)
        self.assertFalse(self.dispose())
        self.patch(self.mm_cfg, 'SMTPPORT', 0)
        self.fail_with(socket.error(errno.ECONNREFUSED, 'Connection refused'))
        self.assertTrue(self.dispose())
        self.assertIn(u'Cannot connect to SMTP server 127.0.0.1 on port smtp',
                      self.log('error'))

    def test_other_environment_errors_are_not_connection_errors(self):
        # On Python 2 socket.error is a subclass of IOError, not the other
        # way round: an IOError from the delivery module is not taken for
        # a connection problem and reaches the runner (which shunts the
        # message).  On Python 3 socket.error is OSError itself.
        self.fail_with(IOError(errno.EACCES, 'Permission denied'))
        self.assertRaises(IOError, self.dispose)
        self.fail_with(OSError(errno.EACCES, 'Permission denied'))
        self.assertRaises(OSError, self.dispose)
        self.assertEqual(self.snoozes, [])
        self.assertNotIn(u'Cannot connect', self.log('error'))

    def test_ssl_errors_are_connection_errors(self):
        # On Python 2 ssl.SSLError was a socket.error: a TLS failure with
        # the SMTP server keeps the message queued like a refused
        # connection.
        self.fail_with(ssl.SSLError(1, 'handshake failure'))
        self.assertTrue(self.dispose())
        self.assertEqual(self.snoozes, [0])
        self.assertIn(u'Cannot connect to SMTP server', self.log('error'))

    def test_broken_pipe_is_not_a_connection_error(self):
        # A broken pipe to the sendmail program was an IOError on Python 2,
        # not a socket.error: it reaches the runner, which shunts the
        # message, instead of retrying it for ever.
        self.fail_with(IOError(errno.EPIPE, 'Broken pipe'))
        self.assertRaises(BrokenPipeError, self.dispose)
        self.assertEqual(self.snoozes, [])
        self.assertNotIn(u'Cannot connect', self.log('error'))

    def test_temporary_failures_go_to_the_retry_queue(self):
        self.patch(self.mm_cfg, 'DELIVERY_RETRY_WAIT', 100)
        self.patch(self.mm_cfg, 'DELIVERY_RETRY_PERIOD', 1000)
        self.fail_with(self.Errors.SomeRecipientsFailed([B], []))
        before = time.time()
        self.assertFalse(self.dispose())
        retry = self.Switchboard.Switchboard(self.mm_cfg.RETRYQUEUE_DIR)
        files = retry.files()
        self.assertEqual(len(files), 1)
        msg, data = retry.dequeue(files[0])
        retry.finish(files[0])
        self.assertEqual(data['recips'], [B])
        self.assertEqual(data['last_recip_count'], 1)
        self.assertTrue(before + 100 <= data['deliver_after'] <=
                        time.time() + 100)
        self.assertTrue(before + 1000 <= data['deliver_until'] <=
                        time.time() + 1000)
        # Another try that makes no progress keeps the deadline; once it
        # has passed, the message is dropped.
        until = data['deliver_until']
        self.assertFalse(self.dispose(recips=[B], last_recip_count=1,
                                      deliver_until=until))
        msg, data = retry.dequeue(retry.files()[0])
        self.assertEqual(data['deliver_until'], until)
        self.assertFalse(self.dispose(recips=[B], last_recip_count=1,
                                      deliver_until=time.time() - 1))
        self.assertEqual(retry.files(), [])

    def test_permanent_failures_are_queued_as_bounces(self):
        self.fail_with(self.Errors.SomeRecipientsFailed([], [A]))
        self.assertFalse(self.dispose())
        self.assertEqual(self.r._bouncecnt, 1)
        self.assertEqual(
            self.Switchboard.Switchboard(self.mm_cfg.RETRYQUEUE_DIR).files(),
            [])
        self.r._cleanup()
        self.assertEqual(self.r._bouncecnt, 0)
        mlist = self.MailList.MailList('u', lock=0)
        self.assertEqual(mlist.getBounceInfo(A).score, 1.0)

    def pend_probe(self, member):
        mlist = self.MailList.MailList('u')
        try:
            token = mlist.pend_new(self.Pending.PROBE_BOUNCE, member,
                                   self.message())
            mlist.Save()
        finally:
            mlist.Unlock()
        return token

    def test_probe_refused_at_smtp_time_disables_the_member(self):
        token = self.pend_probe(A)
        self.fail_with(self.Errors.SomeRecipientsFailed([], [A]))
        self.assertFalse(self.dispose(recips=[A], probe_token=token))
        # No bounce is queued: the member is disabled at once.
        self.assertEqual(self.r._bouncecnt, 0)
        mlist = self.MailList.MailList('u', lock=0)
        from Mailman import MemberAdaptor
        self.assertEqual(mlist.getDeliveryStatus(A), MemberAdaptor.BYBOUNCE)
        # The probe's pending entry is used up.
        self.assertEqual(mlist.pend_confirm(token, expunge=False), None)

    def test_probe_with_temporary_failure_is_retried(self):
        token = self.pend_probe(A)
        self.fail_with(self.Errors.SomeRecipientsFailed([A], []))
        self.assertFalse(self.dispose(recips=[A], probe_token=token))
        retry = self.Switchboard.Switchboard(self.mm_cfg.RETRYQUEUE_DIR)
        msg, data = retry.dequeue(retry.files()[0])
        self.assertEqual(data['probe_token'], token)


# -- BounceMixin: the bounce events file --------------------------------------



class BounceEventsTest(QueueTestCase):
    def setUp(self):
        QueueTestCase.setUp(self)
        from Mailman.Queue.BounceRunner import BounceRunner
        self.list_with('u', A, B)
        self.list_with('v', C)
        self.r = BounceRunner()
        self.events = os.path.join(self.mm_cfg.DATA_DIR,
                                   'bounce-events-%05d.pck' % os.getpid())

    def info(self, listname, addr):
        info = self.MailList.MailList(listname, lock=0).getBounceInfo(addr)
        return info and (info.score, info.date)

    def test_events_are_pickled_records(self):
        msg = self.message()
        self.r._queue_bounces('u', [A, B], msg)
        self.assertEqual(self.r._bouncecnt, 2)
        self.assertEqual(os.stat(self.events).st_mode & 0o777, 0o660)
        today = time.localtime()[:3]
        records = []
        with open(self.events, 'rb') as fp:
            self.assertEqual(fp.read(2), b'\x80\x04')
            fp.seek(0)
            while True:
                try:
                    records.append(pickle.load(fp))
                except EOFError:
                    break
        self.assertEqual([r[:3] for r in records],
                         [('u', A, today), ('u', B, today)])
        self.assertTrue(isinstance(records[0][3], self.Message.Message))
        self.r._cleanup()

    def test_events_of_several_lists_are_registered_together(self):
        msg = self.message()
        self.r._queue_bounces('u', [A], msg)
        self.r._queue_bounces('v', [C], msg)
        self.r._queue_bounces('u', [B], msg)
        self.r._register_bounces()
        today = time.localtime()[:3]
        self.assertEqual(self.info('u', A), (1.0, today))
        self.assertEqual(self.info('u', B), (1.0, today))
        self.assertEqual(self.info('v', C), (1.0, today))
        self.assertFalse(os.path.exists(self.events))
        self.assertEqual(self.r._bouncecnt, 0)
        self.assertIn(u'processing 3 queued bounces', self.log('bounce'))

    def test_events_wait_for_the_next_registration(self):
        self.r._queue_bounces('u', [A], self.message())
        self.r._doperiodic()
        self.assertEqual(self.info('u', A), None)
        self.assertTrue(os.path.exists(self.events))
        self.r._nextaction = time.time() - 1
        before = time.time()
        self.r._doperiodic()
        self.assertEqual(self.info('u', A)[0], 1.0)
        self.assertTrue(self.r._nextaction >=
                        before + self.mm_cfg.REGISTER_BOUNCES_EVERY)
        # Nothing to do: nothing happens.
        self.r._nextaction = 0
        self.r._doperiodic()
        self.assertEqual(self.r._nextaction, 0)

    def write_events(self, *records):
        from Mailman import Storage
        with open(self.events, 'wb') as fp:
            for rec in records:
                if isinstance(rec, bytes):
                    fp.write(rec)
                else:
                    Storage.dump(rec, fp)
        self.r._bounce_events_fp = open(self.events, 'a+b')
        self.r._bouncecnt = len(records)

    def test_unreadable_event_after_a_good_one(self):
        # See KNOWN-BUGS: "A corrupt bounce event loses the events after
        # it".  The event that cannot be read is logged and ends the
        # reading: the event before it is registered, the one after it
        # is lost with the file.
        today = time.localtime()[:3]
        msg = self.message()
        self.write_events(('u', A, today, msg), b"S'broken\n",
                          ('v', C, today, msg))
        calls = []
        orig = self.MailList.MailList.registerBounce

        def register(mlist, addr, msg, *args, **kws):
            calls.append((mlist.internal_name(), addr))
            return orig(mlist, addr, msg, *args, **kws)
        self.patch(self.MailList.MailList, 'registerBounce', register)
        self.r._register_bounces()
        self.assertIn(u'Error reading bounce events: cannot read the pickle',
                      self.log('bounce'))
        self.assertEqual(calls, [('u', A)])
        self.assertEqual(self.info('u', A), (1.0, today))
        self.assertEqual(self.info('v', C), None)
        self.assertFalse(os.path.exists(self.events))

    def test_events_of_python2_are_registered(self):
        # A runner of Python 2 left its events behind; they are read
        # together with those appended since.
        self.list_with('test', A)
        shutil.copy(os.path.join(env.SRC, 'tests', 'fixtures', 'py2',
                                 'bounce-events.pck'), self.events)
        self.r._queue_bounces('u', [B], self.message())
        seen = []
        orig = self.MailList.MailList.registerBounce

        def register(mlist, addr, msg, *args, **kws):
            seen.append((mlist.internal_name(), addr, msg['message-id'],
                         kws['day']))
            return orig(mlist, addr, msg, *args, **kws)
        self.patch(self.MailList.MailList, 'registerBounce', register)
        self.r._register_bounces()
        self.assertEqual(sorted(seen), [
            ('test', A, '<py2-qfile@example.com>', (2026, 11, 25)),
            ('u', B, '<q1@example.com>', time.localtime()[:3])])
        self.assertEqual(self.info('test', A), (1.0, (2026, 11, 25)))
        self.assertFalse(os.path.exists(self.events))

    def test_unreadable_first_event_stops_the_registration(self):
        # See KNOWN-BUGS: the first event cannot be read, so none is
        # registered, and the file is removed.
        today = time.localtime()[:3]
        self.write_events(b"S'broken\n", ('u', A, today, self.message()))
        self.r._register_bounces()
        self.assertIn(u'Error reading bounce events: ', self.log('bounce'))
        self.assertEqual(self.info('u', A), None)
        self.assertFalse(os.path.exists(self.events))
        self.assertEqual(self.r._bouncecnt, 0)

    @unittest.expectedFailure
    def test_unreadable_event_is_skipped(self):
        # See KNOWN-BUGS: "A corrupt bounce event loses the events after
        # it".
        today = time.localtime()[:3]
        self.write_events(b"S'broken\n", ('u', A, today, self.message()))
        try:
            self.r._register_bounces()
        finally:
            if self.r._bounce_events_fp:
                self.r._bounce_events_fp.close()
        self.assertEqual(self.info('u', A), (1.0, today))



class ProbeBounceTest(QueueTestCase):
    def setUp(self):
        QueueTestCase.setUp(self)
        from Mailman.Queue.BounceRunner import BounceRunner
        from Mailman import MemberAdaptor
        self.MemberAdaptor = MemberAdaptor
        self.list_with('u', A, B)
        self.r = BounceRunner()
        self.addCleanup(self.r._cleanup)

    def pend(self, member):
        mlist = self.MailList.MailList('u')
        try:
            token = mlist.pend_new(self.Pending.PROBE_BOUNCE, member,
                                   self.message())
            mlist.Save()
        finally:
            mlist.Unlock()
        return token

    def test_probe_without_bounce_info_disables_the_member(self):
        token = self.pend(A)
        self.r._probe_bounce(self.MailList.MailList('u', lock=0), token)
        mlist = self.MailList.MailList('u', lock=0)
        self.assertFalse(mlist.Locked())
        self.assertEqual(mlist.getDeliveryStatus(A),
                         self.MemberAdaptor.BYBOUNCE)
        info = mlist.getBounceInfo(A)
        self.assertEqual(info.score, 0.0)
        self.assertEqual(info.date, time.localtime()[:3])
        # The notice of the disabling has been sent, so one less is left.
        self.assertEqual(info.noticesleft,
                         mlist.bounce_you_are_disabled_warnings - 1)

    def test_probe_for_a_removed_member_is_ignored(self):
        token = self.pend(A)
        mlist = self.MailList.MailList('u')
        mlist.ApprovedDeleteMember(A, admin_notif=0, userack=0)
        mlist.Save()
        mlist.Unlock()
        self.r._probe_bounce(self.MailList.MailList('u', lock=0), token)
        mlist = self.MailList.MailList('u', lock=0)
        self.assertFalse(mlist.isMember(A))
        self.assertEqual(mlist.pend_confirm(token, expunge=False), None)

    def test_probe_on_a_locked_list_leaves_the_saving_to_the_caller(self):
        token = self.pend(A)
        mlist = self.MailList.MailList('u')
        self._lists.append(mlist)
        self.r._probe_bounce(mlist, token)
        self.assertTrue(mlist.Locked())
        self.assertEqual(mlist.getDeliveryStatus(A),
                         self.MemberAdaptor.BYBOUNCE)
        # Not saved yet.
        other = self.MailList.MailList('u', lock=0)
        self.assertEqual(other.getDeliveryStatus(A),
                         self.MemberAdaptor.ENABLED)
        mlist.Save()
        mlist.Unlock()



class VerpTest(QueueTestCase):
    def setUp(self):
        QueueTestCase.setUp(self)
        from Mailman.Queue import BounceRunner
        self.BounceRunner = BounceRunner
        self.mlist = self.list_with('u', A)

    def bounce(self, *headers):
        text = ''.join('%s: %s\n' % h for h in headers)
        return self.message(text + 'From: MAILER-DAEMON@example.com\n\nx\n')

    def test_verp_bounce_skips_empty_and_foreign_addresses(self):
        msg = self.bounce(('To', ''), ('Delivered-To', '<>'),
                          ('Delivered-To',
                           'other-bounces+a=example.com@' + HOST),
                          ('Envelope-To', 'u-bounces+b=example.org@' + HOST))
        self.assertEqual(self.BounceRunner.verp_bounce(self.mlist, msg),
                         ['b@example.org'])
        msg = self.bounce(('To', ''),
                          ('Delivered-To',
                           'other-bounces+a=example.com@' + HOST))
        self.assertEqual(self.BounceRunner.verp_bounce(self.mlist, msg),
                         None)

    def test_verp_regexp_without_the_groups_is_logged(self):
        self.patch(self.mm_cfg, 'VERP_REGEXP',
                   r'^(?P<bounces>[^+]+?)\+(?P<who>.+)@.*$')
        msg = self.bounce(('To', 'u-bounces+a=example.com@' + HOST))
        self.assertEqual(self.BounceRunner.verp_bounce(self.mlist, msg), [])
        self.assertIn(u"VERP_REGEXP doesn't yield the right match groups: "
                      u"^(?P<bounces>[^+]+?)\\+(?P<who>.+)@.*$",
                      self.log('error'))

    def pend(self):
        mlist = self.MailList.MailList('u')
        try:
            token = mlist.pend_new(self.Pending.PROBE_BOUNCE, A,
                                   self.message())
            mlist.Save()
        finally:
            mlist.Unlock()
        return token

    def test_verp_probe_skips_empty_foreign_and_unknown_tokens(self):
        token = self.pend()
        msg = self.bounce(('To', ''),
                          ('Delivered-To', 'other-bounces+%s@%s'
                           % (token, HOST)),
                          ('Delivered-To', 'u-bounces+%s@%s'
                           % ('0' * 40, HOST)),
                          ('Envelope-To', 'u-bounces+%s@%s' % (token, HOST)))
        mlist = self.MailList.MailList('u', lock=0)
        self.assertEqual(self.BounceRunner.verp_probe(mlist, msg), token)
        msg = self.bounce(('To', ''))
        self.assertEqual(self.BounceRunner.verp_probe(mlist, msg), None)

    def test_verp_probe_regexp_without_the_groups_is_logged(self):
        token = self.pend()
        self.patch(self.mm_cfg, 'VERP_PROBE_REGEXP',
                   r'^(?P<bounces>[^+]+?)\+(?P<cookie>[^@]+)@.*$')
        msg = self.bounce(('To', 'u-bounces+%s@%s' % (token, HOST)),
                          ('Delivered-To', 'u-bounces+%s@%s' % (token, HOST)))
        mlist = self.MailList.MailList('u', lock=0)
        self.assertEqual(self.BounceRunner.verp_probe(mlist, msg), None)
        # Logged for every header; the loop goes on.
        self.assertEqual(self.log('error').count(
            u"VERP_PROBE_REGEXP doesn't yield the right match groups"), 2)


# -- The list lock: the runners try again later -------------------------------



class LockedListTest(QueueTestCase):
    def setUp(self):
        QueueTestCase.setUp(self)
        self.patch(self.mm_cfg, 'LIST_LOCK_TIMEOUT', 0.05)
        self.list_with('u', A)
        # The test holds the list lock.
        self.holder = self.MailList.MailList('u')
        self._lists.append(self.holder)

    def mlist(self):
        return self.MailList.MailList('u', lock=0)

    def test_incoming_runner_keeps_the_message(self):
        from Mailman.Queue.IncomingRunner import IncomingRunner
        r = IncomingRunner()
        msgdata = {'listname': 'u', 'lang': 'en'}
        self.assertEqual(r._dispose(self.mlist(), self.message(), msgdata), 1)
        self.assertNotIn('pipeline', msgdata)

    def test_command_runner_keeps_the_message(self):
        from Mailman.Queue.CommandRunner import CommandRunner
        r = CommandRunner()
        msgdata = {'listname': 'u', 'lang': 'en', 'torequest': 1}
        self.assertEqual(r._dispose(self.mlist(), self.message(), msgdata),
                         True)
        self.assertEqual(self.entries(self.mm_cfg.VIRGINQUEUE_DIR, '.pck'),
                         [])

    def test_arch_runner_keeps_the_message(self):
        from Mailman.Queue.ArchRunner import ArchRunner
        r = ArchRunner()
        msgdata = {'listname': 'u', 'received_time': time.time()}
        self.assertEqual(r._dispose(self.mlist(), self.message(), msgdata), 1)



class ArchRunnerDateTest(QueueTestCase):
    """ARCHIVER_CLOBBER_DATE_POLICY 2: the arrival time replaces a Date:
    that cannot be parsed or is too far from now."""

    def setUp(self):
        QueueTestCase.setUp(self)
        from Mailman.Queue.ArchRunner import ArchRunner
        self.patch(self.mm_cfg, 'ARCHIVER_CLOBBER_DATE_POLICY', 2)
        self.list_with('u', A)
        self.r = ArchRunner()
        self.archived = []
        self.patch(self.MailList.MailList, 'ArchiveMail',
                   lambda mlist, msg: self.archived.append(msg))

    def archive(self, date):
        from email.utils import formatdate
        text = TEXT
        if date is not None:
            text = 'Date: %s\n' % date + text
        msg = self.message(text)
        received = 1700000000.0
        self.r._dispose(self.MailList.MailList('u', lock=0), msg,
                        {'received_time': received})
        self.assertEqual(self.archived, [msg])
        del self.archived[:]
        return msg, formatdate(received)

    def assert_clobbered(self, date):
        msg, received = self.archive(date)
        self.assertEqual(msg['date'], received)
        self.assertEqual(msg['x-original-date'], date)
        self.assertEqual(msg['x-list-received-date'], received)

    def test_unparseable_date_is_replaced(self):
        self.assert_clobbered('not a date')

    def test_date_far_from_now_is_replaced(self):
        self.assert_clobbered('Tue, 18 Jun 2002 05:12:09 +0500')

    def test_impossible_year_is_replaced(self):
        self.assert_clobbered('Tue, 18 Jun 99999999999 05:12:09 +0500')

    def test_recent_date_is_kept(self):
        from email.utils import formatdate
        now = formatdate(time.time())
        msg, received = self.archive(now)
        self.assertEqual(msg['date'], now)
        self.assertEqual(msg['x-original-date'], None)
        self.assertEqual(msg['x-list-received-date'], received)


# -- CommandRunner leftovers --------------------------------------------------



class CommandRunnerTest(QueueTestCase):
    def setUp(self):
        QueueTestCase.setUp(self)
        from Mailman.Queue.CommandRunner import CommandRunner
        self.list_with('u', A)
        self.r = CommandRunner()
        self.addCleanup(self.r._cleanup)

    def command(self, subject, body='', sender=A):
        text = ('From: %s\nTo: u-request@%s\nSubject: %s\n'
                'Message-ID: <c1@example.com>\n\n%s'
                % (sender, HOST, subject, body))
        return self.run_command(text)

    def run_command(self, text):
        """Queue the message text (str or bytes), run the runner once and
        return the messages it sent."""
        sw = self.Switchboard.Switchboard(self.mm_cfg.CMDQUEUE_DIR)
        sw.enqueue(text, listname='u', torequest=1, _plaintext=1)
        self.r._oneloop()
        sent = []
        virgin = self.Switchboard.Switchboard(self.mm_cfg.VIRGINQUEUE_DIR)
        for fb in virgin.files():
            msg, data = virgin.dequeue(fb)
            virgin.finish(fb)
            sent.append(msg)
        return sent

    def parts(self, msg):
        return [p for p in msg.get_payload()]

    def test_command_after_a_reply_prefix_without_space(self):
        sent = self.command('Re:help')
        self.assertEqual(len(sent), 1)
        # The word before the colon is dropped and the command retried.
        results = self.parts(sent[0])[0].get_payload(decode=True)
        self.assertNotIn(b'Re:', results)
        self.assertIn(b'\n    help\n    Help for U mailing list:', results)

    def raw_command(self, body, headers=b'', subject=b''):
        """Run a command message whose body is the bytes body."""
        return self.run_command(
            b'From: a@example.com\nTo: u-request@' + HOST.encode('ascii') +
            b'\nSubject: ' + subject + b'\nMessage-ID: <c2@example.com>\n' +
            headers + b'\n' + body)

    def results(self, sent):
        """The text of the results of the commands, in what was sent."""
        found = [m for m in sent if m.get_content_type() == 'multipart/mixed']
        self.assertEqual(len(found), 1)
        return self.parts(found[0])[0].get_payload(decode=True)

    def password(self, addr=A):
        mlist = self.MailList.MailList('u', lock=0)
        return mlist.getMemberPassword(addr)

    def test_typed_password_is_stored_as_its_bytes(self):
        # A body without a charset: the bytes are taken as they are, in
        # the list's charset (us-ascii here), and the password is stored
        # as those bytes, as Python 2 stored it.
        results = self.results(self.raw_command(b'password pw caf\xe9\n'))
        self.assertIn(b'Password successfully changed.', results)
        self.assertEqual(self.password(), 'caf\udce9')
        # The same bytes authenticate.
        results = self.results(self.raw_command(b'password caf\xe9 new\n'))
        self.assertIn(b'Password successfully changed.', results)
        self.assertEqual(self.password(), 'new')
        # Other bytes do not.
        results = self.results(self.raw_command(b'password caf\xc3\xa9 x\n'))
        self.assertIn(b'You did not give the correct old password', results)
        self.assertEqual(self.password(), 'new')

    def test_password_the_list_charset_cannot_hold(self):
        # A latin-1 body in an English (us-ascii) list: what us-ascii
        # cannot hold is replaced, as Python 2 did.
        results = self.results(self.raw_command(
            b'password pw caf\xe9\n',
            b'Content-Type: text/plain; charset=iso-8859-1\n'))
        self.assertIn(b'Password successfully changed.', results)
        self.assertEqual(self.password(), 'caf?')

    def test_unsubscribe_compares_the_typed_bytes(self):
        mlist = self.MailList.MailList('u')
        self._lists.append(mlist)
        mlist.setMemberPassword(A, 'caf\udce9')
        mlist.Save()
        mlist.Unlock()
        results = self.results(self.raw_command(b'unsubscribe caf\xe9\n'))
        self.assertIn(b'Unsubscription request succeeded.', results)
        mlist = self.MailList.MailList('u', lock=0)
        self.assertFalse(mlist.isMember(A))

    def test_only_ascii_whitespace_separates_arguments(self):
        # A no-break space (0xa0 in iso-8859-1) is part of the word, as
        # in Python 2's byte strings.
        mlist = self.MailList.MailList('u')
        self._lists.append(mlist)
        mlist.preferred_language = 'de'
        mlist.available_languages = ['de', 'en']
        mlist.setMemberLanguage(A, 'de')
        mlist.Save()
        mlist.Unlock()
        results = self.results(self.raw_command(
            b'echo a\xa0b  c\x85d\n',
            b'Content-Type: text/plain; charset=iso-8859-1\n'))
        self.assertIn(u'\n    echo a\xa0b c\x85d\n'.encode('utf-8'), results)

    def test_subject_with_raw_bytes_is_ignored(self):
        # Python 2 could not decode it as ASCII and ignored it.
        results = self.results(self.raw_command(b'echo x\n',
                                                subject=b'help \xe9'))
        self.assertIn(b'echo x', results)
        self.assertNotIn(b'Help for U mailing list:', results)

    def test_subject_in_an_unknown_charset_is_ignored(self):
        sent = self.command('=?x-unknown?q?help?=', 'help\n')
        results = self.parts(sent[0])[0].get_payload(decode=True)
        self.assertNotIn(b'x-unknown', results)
        # Only the help command of the body is run.
        self.assertEqual(results.count(b'Help for U mailing list:'), 1)
        # Control: a readable subject is run too.
        sent = self.command('=?us-ascii?q?help?=', 'help\n')
        results = self.parts(sent[0])[0].get_payload(decode=True)
        self.assertEqual(results.count(b'Help for U mailing list:'), 2)

    def original(self, msg):
        return self.parts(msg)[-1]

    def test_response_includes_the_whole_message(self):
        sent = self.command('help', 'secret words\n')
        orig = self.original(sent[0])
        self.assertEqual(orig.get_content_type(), 'message/rfc822')
        self.assertIn('secret words', orig.as_string())

    def test_response_without_the_body(self):
        self.patch(self.mm_cfg, 'RESPONSE_INCLUDE_LEVEL', 1)
        sent = self.command('help', 'secret words\n')
        orig = self.original(sent[0])
        self.assertEqual(orig.get_content_type(), 'message/rfc822')
        text = orig.as_string()
        self.assertNotIn('secret words', text)
        self.assertIn('Message body suppressed by Mailman site '
                      'configuration', text)
        self.assertIn('Subject: help', text)

    def test_response_without_the_message(self):
        self.patch(self.mm_cfg, 'RESPONSE_INCLUDE_LEVEL', 0)
        sent = self.command('help', 'secret words\n')
        orig = self.original(sent[0])
        self.assertEqual(orig.get_content_type(), 'text/plain')
        text = orig.get_payload(decode=True)
        self.assertEqual(text, b'Original message suppressed by Mailman '
                         b'site configuration\n')

    def test_no_response_over_the_daily_limit(self):
        self.patch(self.mm_cfg, 'MAX_AUTORESPONSES_PER_DAY', 1)
        first = self.command('help')
        second = self.command('help')
        third = self.command('help')
        self.assertEqual(len(first), 1)
        # The second is answered with a notice that there will be no more
        # answers today, the third is not answered at all.
        self.assertEqual(len(second), 1)
        self.assertIn('Last autoresponse notification for today',
                      str(second[0]['subject']))
        self.assertEqual(third, [])



class NewsRunnerTest(QueueTestCase):
    """NewsRunner against the fake NNTP server of the e2e tests."""

    def setUp(self):
        QueueTestCase.setUp(self)
        from mmtest.nntpsink import NNTPSink
        from Mailman.Queue.NewsRunner import NewsRunner
        self.nntp = NNTPSink()
        self.nntp.start()
        self.addCleanup(self.nntp.stop)
        self.setenv('HOME', env.VAR)
        mlist = self.make_list('u')
        mlist.gateway_to_news = 1
        mlist.nntp_host = '127.0.0.1:%d' % self.nntp.port
        mlist.linked_newsgroup = 'comp.test'
        mlist.Save()
        mlist.Unlock()
        self.r = NewsRunner()
        self.addCleanup(self.r._cleanup)

    def post(self, raw):
        sw = self.Switchboard.Switchboard(self.mm_cfg.NEWSQUEUE_DIR)
        sw.enqueue(self.Message.message_from_bytes(raw), listname='u')
        self.r._oneloop()

    RAW = (b'From: a@example.com\n'
           b'To: u@localhost.localdomain\n'
           b'Subject: Gr\xfc\xdfe\n'
           b'Message-ID: <n1@example.com>\n'
           b'\n'
           b'.leading dot\n'
           b'From the start\n'
           b'Gr\xfc\xdfe\n')

    def test_article_bytes(self):
        self.post(self.RAW)
        self.assertEqual(len(self.nntp.posted), 1)
        article = self.nntp.posted[0]
        head, body = article.split(b'\n\n', 1)
        # The raw bytes go out as they came, a From_ line is mangled as
        # Python 2's as_string() did, the leading dot is unstuffed again.
        self.assertEqual(body, b'.leading dot\n>From the start\nGr\xfc\xdfe\n')
        self.assertIn(b'\nSubject: Gr\xfc\xdfe\n', head)
        self.assertIn(b'\nNewsgroups: comp.test\n', head)
        self.assertIn(b'\nX-Mailman-Original-Message-ID: <n1@example.com>\n',
                      head)
        self.assertTrue(head.endswith(b'\nLines: 3'), head)
        self.assertEqual(self.nntp.commands[:2], ['mode reader', 'POST'])
        self.assertEqual(self.nntp.commands[-1], 'QUIT')
        self.assertEqual(self.entries(
            os.path.join(self.mm_cfg.QUEUE_DIR, 'news')), [])

    def test_temporary_error_is_logged(self):
        self.nntp.post_start = (440, 'posting not allowed')
        self.post(self.RAW)
        self.assertEqual(self.nntp.posted, [])
        self.assertIn('(NNTPDirect) NNTP error for list "u": '
                      '440 posting not allowed', self.log('error'))
