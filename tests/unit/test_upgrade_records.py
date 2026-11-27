"""Reading list data in the formats of older Mailman releases.

Mailman.MailList.Load() still reads the marshal config.db of Mailman 2.0
and recovers from a corrupt config.pck, and ListAdmin._UpdateRecords()
(run by bin/update) converts the held requests database of 2.0 and of the
buggy 2.1.1-2.1.11 releases.  No release that can still be built writes
these files, so they are made once by tests/tools/mkoldfmt.py under
Python 2 and checked in under tests/fixtures/oldfmt/ (see MANIFEST.txt
there).  The tests copy them into a list directory; nothing here pickles
or marshals at run time, so on a port to Python 3 the files are still
the str-based data that Python 2 wrote.
"""
from __future__ import print_function

import hashlib
import io
import os
import shutil

from mmtest import env
from mmtest.compat import to_bytes
from unit.base import UnitTestCase

OLDFMT = os.path.join(env.SRC, 'tests', 'fixtures', 'oldfmt')

# The held requests of the fixtures (see mkoldfmt.py), in today's
# (op, info) form.  ListAdmin's op codes: 1 held message, 2 subscription,
# 3 unsubscription.
HELDMSG, SUBSCRIPTION, UNSUBSCRIPTION = 1, 2, 3
SUB_4_AS_NEW = (SUBSCRIPTION, (1012345678.25, 'dave@example.com', '',
                               'davepw', 0, 'en'))
SUB_5_AS_NEW = (SUBSCRIPTION, (1012345679.5, 'erin@example.com', '',
                               'erinpw', 1, 'de'))
SUB_6 = (SUBSCRIPTION, (1012345680.75, 'frank@example.com', 'Frank Old',
                        'frankpw', 0, 'fr'))
HELD_5_AS_NEW = (HELDMSG, (1012345681.0, 'gina@example.com',
                           'Old style hold',
                           'Post by non-member to a members-only list',
                           'heldmsg-oldlist-6.txt', {}))
HELD_6 = (HELDMSG, (1012345682.125, 'hank@example.com', 'Too big',
                    "Message body is too big: 50000 bytes but there's a"
                    " limit of 40 KB",
                    'heldmsg-oldlist-7.txt',
                    {'listname': 'oldlist', 'tolist': 1}))
UNSUB = (UNSUBSCRIPTION, 'ivan@example.com')



class OldFormatTestCase(UnitTestCase):
    def setUp(self):
        UnitTestCase.setUp(self)
        from Mailman import MailList, mm_cfg
        from Mailman.Logging.Syslog import syslog
        self.MailList = MailList
        self.mm_cfg = mm_cfg
        # Log files left open by an earlier test point into the var/
        # that setUp replaced.
        syslog.close()
        self.addCleanup(syslog.close)

    def listdir(self, name):
        return os.path.join(self.mm_cfg.LIST_DATA_DIR, name)

    def install(self, name, **files):
        """Copy fixtures into list name's directory: dest=fixture."""
        # A '_' in a keyword is a '.' in the file name: config_pck_last is
        # config.pck.last.
        path = self.listdir(name)
        if not os.path.isdir(path):
            os.makedirs(path)
        for dest, fixture in files.items():
            shutil.copy(os.path.join(OLDFMT, fixture),
                        os.path.join(path, dest.replace('_', '.')))

    def open_list(self, name):
        mlist = self.MailList.MailList(name)
        self._lists.append(mlist)
        return mlist

    def error_log(self):
        from Mailman.Logging.Syslog import syslog
        syslog.close()
        path = os.path.join(env.VAR, 'logs', 'error')
        if not os.path.exists(path):
            return u''
        with io.open(path, encoding='utf-8', errors='replace') as fp:
            return fp.read()

    def fixture_bytes(self, name):
        with open(os.path.join(OLDFMT, name), 'rb') as fp:
            return fp.read()

    def file_bytes(self, path):
        with open(path, 'rb') as fp:
            return fp.read()



class LoadTest(OldFormatTestCase):
    """MailList.Load(): config.db of 2.0, a missing or corrupt config.pck."""

    def test_marshal_config_db_loads(self):
        from Mailman.MemberAdaptor import UNKNOWN
        self.install('oldlist', config_db='config.db')
        mlist = self.open_list('oldlist')
        mm_cfg = self.mm_cfg
        self.assertEqual(mlist.data_version, mm_cfg.DATA_FILE_VERSION)
        self.assertEqual(mlist.real_name, 'Oldlist')
        self.assertEqual(mlist.owner, ['owner@example.com'])
        # Members: the 2.0 keys are lowercased; a value that is not 0 is
        # the address as the member gave it.
        self.assertEqual(sorted(mlist.getRegularMemberKeys()),
                         ['alice@example.com', 'bob.smith@example.com'])
        self.assertEqual(mlist.getDigestMemberKeys(), ['carol@example.com'])
        self.assertEqual(mlist.getMemberCPAddress('bob.smith@example.com'),
                         'Bob.Smith@example.com')
        self.assertTrue(mlist.isMember('BOB.SMITH@EXAMPLE.COM'))
        self.assertEqual(mlist.getMemberPassword('alice@example.com'),
                         'alicepw')
        self.assertEqual(mlist.getMemberPassword('Bob.Smith@example.com'),
                         'bobpw')
        self.assertEqual(mlist.getMemberPassword('carol@example.com'),
                         'carolpw')
        # carol's DisableMime survives; alice's 2.0 DisableDelivery flag
        # becomes a delivery status of unknown reason.
        self.assertTrue(mlist.getMemberOption('carol@example.com',
                                              mm_cfg.DisableMime))
        self.assertFalse(mlist.getMemberOption('alice@example.com',
                                               mm_cfg.DisableDelivery))
        self.assertEqual(mlist.getDeliveryStatus('alice@example.com'),
                         UNKNOWN)
        # The 2.0 bounce records (lists, not _BounceInfo) are dropped.
        self.assertEqual(mlist.bounce_info, {})
        # Attributes of 2.0 that 2.1 dropped or renamed.
        for name in ('moderated', 'posters', 'member_posting_only',
                     'forbidden_posters', 'dont_respond_to_post_requests',
                     'filter_prog', 'clobber_date', 'archive_directory',
                     'public_archive_file_dir', 'private_archive_file_dir',
                     'minimum_removal_date', 'automatic_bounce_action',
                     'max_posts_between_bounces',
                     'minimum_post_count_before_bounce_action'):
            self.assertNotIn(name, mlist.__dict__)
        # member_posting_only with posters: members post freely, the
        # posters who are not members are accepted, other non-members
        # held; the forbidden poster is held.
        self.assertEqual(mlist.accept_these_nonmembers,
                         ['outsider@example.org'])
        self.assertEqual(mlist.hold_these_nonmembers, ['spammer@example.net'])
        self.assertEqual(mlist.generic_nonmember_action, 1)
        self.assertEqual(mlist.default_member_moderation, 0)
        self.assertFalse(mlist.getMemberOption('alice@example.com',
                                               mm_cfg.Moderate))
        self.assertEqual(mlist.respond_to_post_requests, 1)
        # Attributes that 2.0 did not have get today's defaults.
        self.assertEqual(mlist.preferred_language,
                         mm_cfg.DEFAULT_SERVER_LANGUAGE)
        self.assertEqual(mlist.ban_list, [])
        # A 2.0 description in ISO-8859-1 keeps its bytes.
        self.assertEqual(to_bytes(mlist.description, 'iso-8859-1'),
                         b'Liste f\xfcr alte Daten')
        # The upgraded state is saved as config.pck; config.db stays.
        self.assertTrue(os.path.exists(
            os.path.join(self.listdir('oldlist'), 'config.pck')))
        self.assertTrue(os.path.exists(
            os.path.join(self.listdir('oldlist'), 'config.db')))

    def test_marshal_config_db_crypt_password(self):
        """The 2.0 list password, a crypt() string, still authenticates.

        A correct password is accepted and the stored one is replaced by
        its SHA-1 hexdigest.  SecurityManager checks the old string with
        the system's crypt(3): the test is skipped on a system without
        one that does traditional DES.
        """
        from Mailman import SecurityManager
        result = SecurityManager._crypt('x', 'ab')
        if result is None or result.startswith('*'):
            self.skipTest('no crypt(3) with DES on this system')
        self.install('oldlist', config_db='config.db')
        mlist = self.open_list('oldlist')
        # crypt.crypt('listpw', 'mM'), written by mkoldfmt.py.
        self.assertEqual(mlist.password, 'mMN/jC5yhzHHo')
        self.assertEqual(
            mlist.Authenticate([self.mm_cfg.AuthListAdmin], 'wrong'),
            self.mm_cfg.UnAuthorized)
        self.assertEqual(mlist.password, 'mMN/jC5yhzHHo')
        self.assertEqual(
            mlist.Authenticate([self.mm_cfg.AuthListAdmin], 'listpw'),
            self.mm_cfg.AuthListAdmin)
        self.assertEqual(mlist.password,
                         hashlib.sha1(b'listpw').hexdigest())

    def test_marshal_config_db_reload_uses_config_pck(self):
        self.install('oldlist', config_db='config.db')
        mlist = self.open_list('oldlist')
        mlist.Unlock()
        again = self.open_list('oldlist')
        self.assertEqual(again.data_version, self.mm_cfg.DATA_FILE_VERSION)
        self.assertEqual(again.getMemberCPAddress('bob.smith@example.com'),
                         'Bob.Smith@example.com')

    def test_corrupt_pck_uses_last(self):
        self.install('broken', config_pck='config-corrupt.pck',
                     config_pck_last='config-good.pck.last')
        mlist = self.open_list('broken')
        path = self.listdir('broken')
        pfile = os.path.join(path, 'config.pck')
        self.assertEqual(mlist.data_version, self.mm_cfg.DATA_FILE_VERSION)
        self.assertEqual(sorted(mlist.getMembers()),
                         ['alice@example.com', 'bob.smith@example.com',
                          'carol@example.com'])
        self.assertEqual(mlist.getMemberName('alice@example.com'), 'Alice')
        # The corrupt file is kept aside, the good one copied in place.
        self.assertEqual(self.file_bytes(pfile + '.corrupt'),
                         self.fixture_bytes('config-corrupt.pck'))
        self.assertEqual(self.file_bytes(pfile + '.safety'),
                         self.fixture_bytes('config-good.pck.last'))
        log = self.error_log()
        self.assertIn("couldn't load config file %s\n" % pfile, log)
        self.assertIn('fixing corrupt config file, using: %s.last' % pfile,
                      log)

    def test_missing_pck_uses_last(self):
        self.install('nopck', config_pck_last='config-good.pck.last')
        mlist = self.open_list('nopck')
        pfile = os.path.join(self.listdir('nopck'), 'config.pck')
        self.assertEqual(len(mlist.getMembers()), 3)
        self.assertTrue(os.path.exists(pfile))
        self.assertFalse(os.path.exists(pfile + '.corrupt'))
        self.assertIn('fixing corrupt config file, using: %s.last' % pfile,
                      self.error_log())

    def test_corrupt_pck_without_last_fails(self):
        from Mailman import Errors
        self.install('lost', config_pck='config-corrupt.pck')
        self.assertRaises(Errors.MMCorruptListDatabaseError,
                          self.MailList.MailList, 'lost', lock=0)
        self.assertIn('All lost fallbacks were corrupt, giving up',
                      self.error_log())



class CheckVersionTest(OldFormatTestCase):
    def setUp(self):
        OldFormatTestCase.setUp(self)
        from Mailman import versions
        self.calls = []

        def recorder(mlist, stored_state):
            self.calls.append(stored_state['data_version'])
        self.patch(versions, 'Update', recorder)

    def test_check_version_runs_update_only_when_older(self):
        self.install('oldlist', config_db='config.db')
        mlist = self.open_list('oldlist')
        # Update gets the state as stored, not the defaults of InitVars.
        self.assertEqual(self.calls, [21])
        self.assertEqual(mlist.data_version, self.mm_cfg.DATA_FILE_VERSION)
        mlist.Unlock()
        self.open_list('oldlist')
        self.assertEqual(self.calls, [21])
        self.reopen_list(self.make_list('current'))
        self.assertEqual(self.calls, [21])

    def test_check_version_skips_newer_data(self):
        mlist = self.make_list('newer')
        mlist.data_version = self.mm_cfg.DATA_FILE_VERSION + 1
        mlist.Save()
        again = self.reopen_list(mlist)
        self.assertEqual(self.calls, [])
        self.assertEqual(again.data_version,
                         self.mm_cfg.DATA_FILE_VERSION + 1)



class UpdateRecordsTest(OldFormatTestCase):
    """ListAdmin._UpdateRecords(), as bin/update runs it."""

    def setUp(self):
        OldFormatTestCase.setUp(self)
        self.mlist = self.reopen_list(self.make_list('oldlist'))
        self.path = self.listdir('oldlist')

    def records(self):
        ids = (self.mlist.GetSubscriptionIds() +
               self.mlist.GetHeldMessageIds() +
               self.mlist.GetUnsubscriptionIds())
        return dict((i, (self.mlist.GetRecordType(i),
                         self.mlist.GetRecord(i))) for i in ids)

    def test_request_db_records(self):
        self.install('oldlist', request_db='request.db')
        self.mlist._UpdateRecords()
        self.assertFalse(os.path.exists(os.path.join(self.path,
                                                     'request.db')))
        self.assertTrue(os.path.exists(os.path.join(self.path,
                                                    'request.pck')))
        self.assertEqual(self.records(), {
            3: SUB_4_AS_NEW, 4: SUB_5_AS_NEW, 5: SUB_6,
            6: HELD_5_AS_NEW, 7: HELD_6})
        self.assertEqual(self.mlist.NumRequestsPending(), 5)

    def test_request_db_kept_until_request_pck_is_written(self):
        from Mailman import Storage
        self.install('oldlist', request_db='request.db')

        def dumps(value):
            raise OSError('cannot save')
        real, Storage.dumps = Storage.dumps, dumps
        try:
            self.assertRaises(OSError, self.mlist._UpdateRecords)
        finally:
            Storage.dumps = real
        self.assertTrue(os.path.exists(os.path.join(self.path,
                                                    'request.db')))
        self.assertFalse(os.path.exists(os.path.join(self.path,
                                                     'request.pck')))

    def test_request_db_default_language_is_the_lists(self):
        # A 2.0 subscription record has no language; it gets the list's.
        self.mlist.preferred_language = 'de'
        self.install('oldlist', request_db='request.db')
        self.mlist._UpdateRecords()
        self.assertEqual(self.mlist.GetRecord(3)[5], 'de')

    def test_buggy_six_tuples(self):
        self.install('oldlist', request_pck='request-buggy.pck')
        self.mlist._UpdateRecords()
        # A bare 6-tuple whose fifth item is 0 or 1 (the digest flag) is a
        # subscription, any other one a held message.
        self.assertEqual(self.records(), {
            3: SUB_4_AS_NEW, 4: SUB_5_AS_NEW, 5: SUB_6,
            6: HELD_5_AS_NEW, 7: HELD_6})
        self.assertEqual(self.mlist.GetSubscriptionIds(), [3, 4, 5])
        self.assertEqual(self.mlist.GetHeldMessageIds(), [6, 7])

    def test_new_format_request_pck_untouched(self):
        self.install('oldlist', request_pck='request-new.pck')
        self.mlist._UpdateRecords()
        self.assertFalse(os.path.exists(os.path.join(self.path,
                                                     'request.db')))
        self.assertEqual(self.records(), {5: SUB_6, 7: HELD_6, 8: UNSUB})
        # Running it again changes nothing.
        self.mlist._UpdateRecords()
        self.assertEqual(self.records(), {5: SUB_6, 7: HELD_6, 8: UNSUB})

    def test_no_requests_database(self):
        self.mlist._UpdateRecords()
        self.assertEqual(self.records(), {})
        self.assertEqual(self.mlist.NumRequestsPending(), 0)
