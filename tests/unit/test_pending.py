# -*- coding: utf-8 -*-
"""Mailman.Pending (the confirmation database) and Mailman.UserDesc.

The database is a pickle in the list directory.  Its strings are text;
the byte strings that Mailman 2.1 on Python 2 stored are decoded when
the database is read, and bytes that do not decode are kept as surrogate
escapes.
"""
from __future__ import print_function

import hashlib
import os
import pickle
import re
import shutil
import tarfile
import time
import unittest

from mmtest import env
from unit.base import UnitTestCase

JOERG_UTF8 = b'J\xc3\xb6rg'
JOERG_LATIN1 = b'J\xf6rg'
JOERG_TEXT = u'J\xf6rg'
# The bytes above as they are held when they did not decode.
JOERG_ESCAPED_UTF8 = JOERG_UTF8.decode('ascii', 'surrogateescape')
JOERG_ESCAPED_LATIN1 = JOERG_LATIN1.decode('ascii', 'surrogateescape')



class FakeTime(object):
    """Stands in for the time module of Mailman.Pending."""
    offset = 0

    def time(self):
        return time.time() + self.offset

    def process_time(self):
        return time.process_time()



class PendingTestCase(UnitTestCase):
    def setUp(self):
        UnitTestCase.setUp(self)
        from Mailman import Pending, UserDesc, mm_cfg
        self.Pending = Pending
        self.UserDesc = UserDesc
        self.mm_cfg = mm_cfg
        self.mlist = self.reopen_list(self.make_list())
        self.clock = FakeTime()
        self.patch(Pending, 'time', self.clock)

    def pending_file(self):
        return os.path.join(self.mlist.fullpath(), 'pending.pck')

    def load_db(self):
        with open(self.pending_file(), 'rb') as fp:
            return pickle.load(fp)



class RoundTripTest(PendingTestCase):
    def test_new_returns_a_hex_cookie(self):
        cookie = self.mlist.pend_new(self.Pending.SUBSCRIPTION, 'x')
        self.assertIsInstance(cookie, str)
        self.assertTrue(re.match('^[0-9a-f]{40}$', cookie), cookie)

    def test_cookies_are_unique(self):
        cookies = set(self.mlist.pend_new(self.Pending.HELD_MESSAGE, i)
                      for i in range(20))
        self.assertEqual(len(cookies), 20)

    def test_confirm_returns_the_operation_and_content(self):
        cookie = self.mlist.pend_new(self.Pending.HELD_MESSAGE, 42, 'abc')
        self.assertEqual(self.mlist.pend_confirm(cookie),
                         ('H', 42, 'abc'))

    def test_confirm_removes_the_record(self):
        cookie = self.mlist.pend_new(self.Pending.HELD_MESSAGE, 1)
        self.assertIsNotNone(self.mlist.pend_confirm(cookie))
        self.assertIsNone(self.mlist.pend_confirm(cookie))
        db = self.load_db()
        self.assertNotIn(cookie, db)
        self.assertNotIn(cookie, db['evictions'])

    def test_confirm_without_expunge_keeps_the_record(self):
        cookie = self.mlist.pend_new(self.Pending.RE_ENABLE, 'a@example.com')
        self.assertEqual(self.mlist.pend_confirm(cookie, expunge=False),
                         ('E', 'a@example.com'))
        self.assertEqual(self.mlist.pend_confirm(cookie),
                         ('E', 'a@example.com'))

    def test_unknown_cookie(self):
        self.assertIsNone(self.mlist.pend_confirm('0' * 40))
        self.assertIsNone(self.mlist.pend_confirm('0' * 40, expunge=False))

    def test_every_record_type(self):
        for op in 'SUCHEP':
            cookie = self.mlist.pend_new(op, 'v')
            self.assertEqual(self.mlist.pend_confirm(cookie), (op, 'v'))

    def test_unknown_record_type_is_refused(self):
        self.assertRaises(AssertionError, self.mlist.pend_new, 'Z', 'v')

    def test_the_list_must_be_locked_to_change_the_database(self):
        cookie = self.mlist.pend_new(self.Pending.HELD_MESSAGE, 1)
        self.mlist.Unlock()
        self.assertRaises(AssertionError, self.mlist.pend_new, 'H', 1)
        self.assertRaises(AssertionError, self.mlist.pend_confirm, cookie)
        # Reading without removing needs no lock.
        self.assertEqual(self.mlist.pend_confirm(cookie, expunge=False),
                         ('H', 1))

    def test_database_file_has_a_version_and_eviction_times(self):
        before = time.time()
        cookie = self.mlist.pend_new(self.Pending.HELD_MESSAGE, 1)
        db = self.load_db()
        self.assertEqual(db['version'],
                         self.mm_cfg.PENDING_FILE_SCHEMA_VERSION)
        life = self.mm_cfg.PENDING_REQUEST_LIFE
        self.assertTrue(before + life <= db['evictions'][cookie]
                        <= time.time() + life)
        self.assertEqual(oct(os.stat(self.pending_file()).st_mode & 0o777),
                         oct(0o660))



class NonAsciiContentTest(PendingTestCase):
    def test_text_round_trips(self):
        content = (JOERG_TEXT, JOERG_ESCAPED_UTF8, JOERG_ESCAPED_LATIN1)
        cookie = self.mlist.pend_new(self.Pending.HELD_MESSAGE, *content)
        # Stored as it is.
        self.assertEqual(self.load_db()[cookie], ('H',) + content)
        self.assertEqual(self.mlist.pend_confirm(cookie), ('H',) + content)

    def test_a_user_description_round_trips(self):
        for name in (JOERG_TEXT, JOERG_ESCAPED_LATIN1):
            ud = self.UserDesc.UserDesc('j@example.com', name,
                                        u'p\xe4ss\udce4', 1, 'de')
            cookie = self.mlist.pend_new(self.Pending.SUBSCRIPTION, ud)
            op, back = self.mlist.pend_confirm(cookie)
            self.assertEqual(op, 'S')
            self.assertIs(type(back), self.UserDesc.UserDesc)
            self.assertEqual(vars(back), vars(ud))

    def test_non_ascii_content_survives_a_second_load(self):
        ud = self.UserDesc.UserDesc('j@example.com', JOERG_TEXT, 'pw', 0,
                                    'de')
        cookie = self.mlist.pend_new(self.Pending.SUBSCRIPTION, ud)
        other = self.mlist.pend_new(self.Pending.HELD_MESSAGE, JOERG_TEXT)
        # Saving for the second record rewrote the file: the first is
        # still readable, without removing it.
        op, back = self.mlist.pend_confirm(cookie, expunge=False)
        self.assertEqual(back.fullname, JOERG_TEXT)
        self.assertEqual(self.mlist.pend_confirm(other), ('H', JOERG_TEXT))

    def test_list_instance_reads_the_database_of_another(self):
        cookie = self.mlist.pend_new(self.Pending.HELD_MESSAGE, JOERG_TEXT)
        again = self.reopen_list(self.mlist)
        self.assertEqual(again.pend_confirm(cookie), ('H', JOERG_TEXT))



class ExpiryTest(PendingTestCase):
    def test_entry_of_negative_lifetime_is_gone_at_once(self):
        cookie = self.mlist.pend_new(self.Pending.HELD_MESSAGE, 1,
                                     lifetime=-1)
        self.assertIsNone(self.mlist.pend_confirm(cookie))

    def test_stale_entries_are_dropped_on_the_next_save(self):
        old = self.mlist.pend_new(self.Pending.HELD_MESSAGE, 'old',
                                  lifetime=60)
        fresh = self.mlist.pend_new(self.Pending.HELD_MESSAGE, 'fresh',
                                    lifetime=3600)
        self.assertIn(old, self.load_db())
        self.clock.offset = 120
        # Not removed by reading, only when the database is saved again.
        self.assertEqual(self.mlist.pend_confirm(old, expunge=False),
                         ('H', 'old'))
        newest = self.mlist.pend_new(self.Pending.HELD_MESSAGE, 'newest')
        db = self.load_db()
        self.assertNotIn(old, db)
        self.assertNotIn(old, db['evictions'])
        self.assertIn(fresh, db)
        self.assertIn(newest, db)
        self.assertIsNone(self.mlist.pend_confirm(old))

    def test_default_lifetime_is_the_configured_one(self):
        self.patch(self.mm_cfg, 'PENDING_REQUEST_LIFE', 100)
        cookie = self.mlist.pend_new(self.Pending.HELD_MESSAGE, 1)
        self.clock.offset = 50
        self.mlist.pend_new(self.Pending.HELD_MESSAGE, 2)
        self.assertIn(cookie, self.load_db())
        self.clock.offset = 150
        self.mlist.pend_new(self.Pending.HELD_MESSAGE, 3)
        self.assertNotIn(cookie, self.load_db())

    def test_repend_replaces_the_data_and_the_lifetime(self):
        cookie = self.mlist.pend_new(self.Pending.HELD_MESSAGE, 1,
                                     lifetime=60)
        self.mlist.pend_repend(cookie, ('H', JOERG_TEXT), lifetime=3600)
        self.clock.offset = 120
        self.mlist.pend_new(self.Pending.HELD_MESSAGE, 2)
        self.assertEqual(self.mlist.pend_confirm(cookie),
                         ('H', JOERG_TEXT))

    def test_repend_refuses_a_record_that_is_not_a_tuple(self):
        # It would be written, and then no load could read the database.
        cookie = self.mlist.pend_new(self.Pending.HELD_MESSAGE, 1)
        self.assertRaises(AssertionError, self.mlist.pend_repend, cookie,
                          ['H', 2])
        self.assertEqual(self.mlist.pend_confirm(cookie), ('H', 1))



class StoredDataTest(PendingTestCase):
    def storage(self):
        from Mailman import Storage
        return Storage

    def install(self, *fixture):
        shutil.copy(os.path.join(env.SRC, 'tests', 'fixtures', *fixture),
                    self.pending_file())

    def test_cookie_is_the_sha1_of_the_seed(self):
        class Fixed(object):
            def time(self):
                return 1000.5

            def process_time(self):
                return 3.125

        class Random(object):
            def random(self):
                return 0.25

        self.patch(self.Pending, 'time', Fixed())
        self.patch(self.Pending, 'random', Random())
        cookie = self.mlist.pend_new(self.Pending.HELD_MESSAGE, 1)
        # 0.25 + 1000.5 % 1.0 + 3.125 % 1.0
        self.assertEqual(cookie, hashlib.sha1(b'0.875').hexdigest())

    def test_database_of_python2_is_read(self):
        self.install('oldfmt', 'pending.pck')
        op, ud = self.mlist.pend_confirm(
            '63281777d895fb2afb06a66f789a8f64dee36786', expunge=False)
        self.assertEqual(op, 'S')
        self.assertIs(type(ud), self.UserDesc.UserDesc)
        self.assertEqual(vars(ud), {
            'address': 'alice@example.com', 'fullname': 'Alice Old',
            'password': 'alicepw', 'digest': 1, 'language': 'en'})
        # Reading does not rewrite the file.
        with open(self.pending_file(), 'rb') as fp:
            self.assertEqual(fp.read(3), b'(dp')
        # The next save does, here after the stale records (all of them,
        # from 2004) are gone.
        cookie = self.mlist.pend_new(self.Pending.UNSUBSCRIPTION,
                                     'a@example.com')
        db = self.load_db()
        self.assertEqual(sorted(db), sorted([cookie, 'evictions', 'version']))
        self.assertEqual(db['version'], 3)

    def test_database_of_python2_is_converted_by_a_save(self):
        self.install('oldfmt', 'pending.pck')
        # nothing is stale
        self.clock.offset = -40 * 365 * 86400
        self.mlist.pend_new(self.Pending.HELD_MESSAGE, 5)
        self.clock.offset = 0
        db = self.load_db()
        self.assertEqual(db['version'], 3)
        self.assertEqual(len(db), 12)
        self.assertEqual(db['98a22a3238daf513b64b7a7738ffb17fbac3346c'],
                         ('C', 'alice@example.com', 'alice@example.net', 0))
        ud = db['63281777d895fb2afb06a66f789a8f64dee36786'][1]
        self.assertEqual(vars(ud), {
            'address': 'alice@example.com', 'fullname': 'Alice Old',
            'password': 'alicepw', 'digest': 1, 'language': 'en'})

    def test_fullname_bytes_are_text_in_the_charset_of_the_list(self):
        self.mlist.preferred_language = 'de'
        cookie = '1' * 40
        # as Python 2 pickled it
        with open(self.pending_file(), 'wb') as fp:
            fp.write(b"(dp0\nS'" + cookie.encode() + b"'\np1\n(S'S'\np2\n"
                     b"(iMailman.UserDesc\nUserDesc\np3\n(dp4\n"
                     b"S'fullname'\np5\nS'J\\xf6rg'\np6\n"
                     b"sS'password'\np7\nS'p\\xe4ss'\np8\nsbtp9\n"
                     b"sS'evictions'\np10\n(dp11\ng1\nF9999999999.0\ns"
                     b"sS'version'\np12\nI2\ns.")
        op, ud = self.mlist.pend_confirm(cookie, expunge=False)
        self.assertEqual(vars(ud), {'fullname': JOERG_TEXT,
                                    'password': u'p\udce4ss'})

    def test_latin1_fullname_of_python2(self):
        # Decoded in the charset of the list's language; what does not
        # decode in it is kept as surrogate escapes.
        cookie = 'c0ffee' + '0' * 34
        for language, fullname in (('de', u'Ren\xe9 M\xfcller'),
                                   ('ja', u'Ren\udce9 M\udcfcller')):
            with self.subTest(language):
                self.install('py2', 'pending-latin1.pck')
                self.mlist.preferred_language = language
                op, ud = self.mlist.pend_confirm(cookie, expunge=False)
                self.assertEqual(vars(ud), {
                    'address': 'rene@example.com', 'fullname': fullname,
                    'password': 'renepw', 'digest': 0, 'language': 'de'})

    def test_written_as_a_python3_pickle(self):
        Storage = self.storage()
        ud = self.UserDesc.UserDesc('j@example.com', JOERG_TEXT, 'secret', 0,
                                    'de')
        cookie = self.mlist.pend_new(self.Pending.SUBSCRIPTION, ud)
        with open(self.pending_file(), 'rb') as fp:
            data = fp.read()
        self.assertEqual(data[:2], b'\x80\x04')
        raw = Storage.loads_pickle(data)
        self.assertEqual(raw[cookie][0], 'S')
        self.assertEqual(raw[cookie][1].state, {
            'address': 'j@example.com', 'fullname': JOERG_TEXT,
            'password': 'secret', 'digest': 0, 'language': 'de'})
        self.assertEqual(raw['version'], 3)
        self.assertEqual(self.mm_cfg.PENDING_FILE_SCHEMA_VERSION, 3)

    def test_message_of_a_probe(self):
        from Mailman import Message
        text = (b'From: MAILER-DAEMON@example.com\n'
                b'Subject: Gr\xfc\xdfe\n\nFrom the body\n\xff\n')
        cookie = self.mlist.pend_new(
            self.Pending.PROBE_BOUNCE, 'a@example.com',
            Message.message_from_bytes(text))
        # The file holds the text of the message.
        self.assertEqual(self.load_db()[cookie], ('P', 'a@example.com', text))
        for expunge in (False, True):
            op, addr, msg = self.mlist.pend_confirm(cookie, expunge=expunge)
            self.assertEqual((op, addr), ('P', 'a@example.com'))
            self.assertIs(type(msg), Message.Message)
            self.assertEqual(msg.as_stored_bytes(), text)
        self.assertIsNone(self.mlist.pend_confirm(cookie))

    def test_probe_of_python2_survives_a_save(self):
        name = 'lists/rich/pending.pck'
        with tarfile.open(os.path.join(env.SRC, 'tests', 'fixtures',
                                       'upgrade', '2.1.39.tar.gz')) as tar:
            data = tar.extractfile(name).read()
        with open(self.pending_file(), 'wb') as fp:
            fp.write(data)
        cookie = 'bcc53f1a3cee200e7556baec6313add3b71de821'
        # nothing is stale
        self.clock.offset = -40 * 365 * 86400
        before = self.mlist.pend_confirm(cookie, expunge=False)
        self.mlist.pend_new(self.Pending.HELD_MESSAGE, 5)
        self.assertEqual(self.load_db()['version'], 3)
        after = self.mlist.pend_confirm(cookie)
        self.assertEqual(after[:2], ('P', 'grace@example.com'))
        self.assertEqual(after[2].as_stored_bytes(),
                         before[2].as_stored_bytes())
        with open(os.path.join(env.SRC, 'tests', 'fixtures', 'py2msg',
                               '2.1.39-pending-rich.txt'), 'rb') as fp:
            self.assertEqual(after[2].as_stored_bytes(), fp.read())

    def test_record_that_cannot_be_stored_leaves_the_database_alone(self):
        cookie = self.mlist.pend_new(self.Pending.HELD_MESSAGE, 1)
        with open(self.pending_file(), 'rb') as fp:
            before = fp.read()
        self.assertRaises(TypeError, self.mlist.pend_new,
                          self.Pending.HELD_MESSAGE, object())
        # It would be written, but not read back.
        self.assertRaises(AttributeError, self.mlist.pend_new,
                          self.Pending.PROBE_BOUNCE, 'a@example.com', 'text')
        with open(self.pending_file(), 'rb') as fp:
            self.assertEqual(fp.read(), before)
        self.assertEqual([n for n in os.listdir(self.mlist.fullpath())
                          if '.tmp.' in n], [])
        self.assertEqual(self.mlist.pend_confirm(cookie), ('H', 1))

    def test_corrupt_database_raises(self):
        Storage = self.storage()
        with open(self.pending_file(), 'wb') as fp:
            fp.write(b'(dp0\nS\'trunc')
        self.assertRaises(Storage.CorruptDataError, self.mlist.pend_confirm,
                          '0' * 40, expunge=False)
        self.assertRaises(Storage.CorruptDataError, self.mlist.pend_new,
                          self.Pending.HELD_MESSAGE, 1)



class UserDescTest(UnitTestCase):
    def setUp(self):
        UnitTestCase.setUp(self)
        from Mailman.UserDesc import UserDesc
        self.UserDesc = UserDesc

    def test_only_given_attributes_are_set(self):
        ud = self.UserDesc(address='a@example.com', lang='de')
        self.assertEqual(ud.address, 'a@example.com')
        self.assertEqual(ud.language, 'de')
        for attr in ('fullname', 'password', 'digest'):
            self.assertFalse(hasattr(ud, attr), attr)

    def test_digest_zero_is_kept(self):
        self.assertEqual(self.UserDesc(digest=0).digest, 0)

    def test_inplace_add_overrides_with_the_attributes_that_are_set(self):
        ud = self.UserDesc('a@example.com', JOERG_TEXT, 'pw', 0, 'en')
        ud += self.UserDesc(fullname='Joerg', lang='ja')
        self.assertEqual(ud.address, 'a@example.com')
        self.assertEqual(ud.fullname, 'Joerg')
        self.assertEqual((ud.password, ud.digest, ud.language),
                         ('pw', 0, 'ja'))

    def test_repr_is_ascii_for_text_names(self):
        ud = self.UserDesc('a@example.com', JOERG_TEXT, u'p\xe4ss', 1, 'de')
        res = repr(ud)
        self.assertEqual(
            res, '<UserDesc a@example.com (J?rg) [p?ss] [digest? yes] [de]>')
        self.assertIsInstance(res, str)

    def test_repr_shows_bytes_that_did_not_decode_as_ascii(self):
        ud = self.UserDesc('a@example.com', JOERG_ESCAPED_UTF8,
                           u'p\udce4ss', 0, 'de')
        self.assertEqual(
            repr(ud),
            '<UserDesc a@example.com (J??rg) [p?ss] [digest? no] [de]>')

    def test_repr_of_an_empty_description(self):
        self.assertEqual(
            repr(self.UserDesc()),
            '<UserDesc n/a (n/a) [n/a] [digest? n/a] [n/a]>')


if __name__ == '__main__':
    unittest.main()
