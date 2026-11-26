# -*- coding: utf-8 -*-
"""Mailman.Pending (the confirmation database) and Mailman.UserDesc.

The database is a pickle in the list directory.  Records go through
pickle, so strings must come back with the type they went in with; the
tests store text, UTF-8 bytes and ISO-8859-1 bytes.
"""
from __future__ import print_function

import os
import pickle
import re
import time
import unittest

from mmtest.compat import text_type
from unit.base import UnitTestCase

JOERG_UTF8 = b'J\xc3\xb6rg'
JOERG_LATIN1 = b'J\xf6rg'
JOERG_TEXT = u'J\xf6rg'



class FakeTime(object):
    """Stands in for the time module of Mailman.Pending."""
    offset = 0

    def time(self):
        return time.time() + self.offset

    def clock(self):
        return time.clock()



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
    def test_text_and_bytes_keep_their_type(self):
        content = (JOERG_TEXT, JOERG_UTF8, JOERG_LATIN1)
        cookie = self.mlist.pend_new(self.Pending.HELD_MESSAGE, *content)
        res = self.mlist.pend_confirm(cookie)
        self.assertEqual(res, ('H',) + content)
        self.assertIsInstance(res[1], text_type)
        self.assertIsInstance(res[2], bytes)
        self.assertIsInstance(res[3], bytes)

    def test_a_user_description_round_trips(self):
        for name in (JOERG_TEXT, JOERG_UTF8, JOERG_LATIN1):
            ud = self.UserDesc.UserDesc('j@example.com', name, 'secret', 1,
                                        'de')
            cookie = self.mlist.pend_new(self.Pending.SUBSCRIPTION, ud)
            op, back = self.mlist.pend_confirm(cookie)
            self.assertEqual(op, 'S')
            self.assertEqual(back.address, 'j@example.com')
            self.assertEqual(back.fullname, name)
            self.assertIs(type(back.fullname), type(name))
            self.assertEqual((back.password, back.digest, back.language),
                             ('secret', 1, 'de'))

    def test_non_ascii_content_survives_a_second_load(self):
        cookie = self.mlist.pend_new(self.Pending.HELD_MESSAGE, JOERG_TEXT)
        other = self.mlist.pend_new(self.Pending.HELD_MESSAGE, JOERG_UTF8)
        # Saving for the second record rewrote the file: the first is
        # still readable, without removing it.
        self.assertEqual(self.mlist.pend_confirm(cookie, expunge=False),
                         ('H', JOERG_TEXT))
        self.assertEqual(self.mlist.pend_confirm(other), ('H', JOERG_UTF8))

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
        ud += self.UserDesc(fullname=JOERG_UTF8, lang='ja')
        self.assertEqual(ud.address, 'a@example.com')
        self.assertEqual(ud.fullname, JOERG_UTF8)
        self.assertEqual((ud.password, ud.digest, ud.language),
                         ('pw', 0, 'ja'))

    def test_repr_is_ascii_for_text_names(self):
        ud = self.UserDesc('a@example.com', JOERG_TEXT, u'p\xe4ss', 1, 'de')
        res = repr(ud)
        self.assertEqual(
            res, '<UserDesc a@example.com (J?rg) [p?ss] [digest? yes] [de]>')
        self.assertIsInstance(res, str)

    def test_repr_passes_byte_names_through(self):
        ud = self.UserDesc('a@example.com', JOERG_UTF8, 'pw', 0, 'de')
        self.assertEqual(
            repr(ud),
            b'<UserDesc a@example.com (J\xc3\xb6rg) [pw] [digest? no] [de]>')

    def test_repr_of_an_empty_description(self):
        self.assertEqual(
            repr(self.UserDesc()),
            '<UserDesc n/a (n/a) [n/a] [digest? n/a] [n/a]>')


if __name__ == '__main__':
    unittest.main()
