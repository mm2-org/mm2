# -*- coding: utf-8 -*-
"""versions.Update(): the conversion of old list data.

MailList.CheckVersion() calls versions.Update(mlist, stored_state) when
a list's data_version is older than today's: the list object then holds
the InitVars() defaults overlaid with the stored attributes, and
stored_state is the dict that was loaded.  These tests build that state
by hand -- a fresh list whose __dict__ is updated with a stored_state
dict, as MailList.Load() does -- and call versions.Update() on it.  The
old attribute names and values are those of the releases that stored
them: Mailman 1.0 (mailman-1.0.tar.gz from ftp.gnu.org, the oldest
release there; its versions.py already converted the 1.0b5 and older
attributes tested here), 2.0.13 and the 2.1 releases in this
repository's history.  Nothing is unpickled, so the stored values are
built here (as native strings); the tests of the recoding of old
charsets make them as Load() does, from byte strings that they pickle
in the old charset.

Some 1.x conversions run in an order that loses data or fails; those
are in tests/KNOWN-BUGS ("versions.py ...") with an expectedFailure test
each.
"""
from __future__ import print_function

import io
import os
import pickle
import time
import unittest

from mmtest import env
from unit.base import UnitTestCase

# Text in the charsets Russian and Romanian had before 2.1.19.
RU_INFO = u'Список рассылки для проверки'
RU_DESC = u'Проверка'
RU_NAME = u'Иван Петров'
RU_TOPIC = u'Велосипеды'
RU_TEXTS = (RU_INFO, RU_DESC, RU_NAME, RU_TOPIC)
RO_TEXTS = (u'Discuţii despre listă', u'Listă de test', u'Ştefan Ţăran',
            u'Biciclete')



class VersionsTestCase(UnitTestCase):
    def setUp(self):
        UnitTestCase.setUp(self)
        from Mailman import mm_cfg
        from Mailman.Logging.Syslog import syslog
        self.mm_cfg = mm_cfg
        # Log files left open by an earlier test point into the var/
        # that setUp replaced.
        syslog.close()
        self.addCleanup(syslog.close)

    def update(self, state, name='u', missing=(), mlist=None):
        """Run versions.Update() on a fresh list (or ``mlist``) loaded
        with ``state``; the attributes in ``missing`` are removed first,
        as if InitVars() had not set them.  Return the list."""
        from Mailman import versions
        if mlist is None:
            mlist = self.reopen_list(self.make_list(name))
        for attr in missing:
            mlist.__dict__.pop(attr, None)
        mlist.__dict__.update(state)
        versions.Update(mlist, state)
        return mlist

    def error_log(self):
        from Mailman.Logging.Syslog import syslog
        syslog.close()
        path = os.path.join(env.VAR, 'logs', 'error')
        if not os.path.exists(path):
            return u''
        with io.open(path, encoding='utf-8', errors='replace') as fp:
            return fp.read()

    def moderated(self, mlist, addr):
        return bool(mlist.getMemberOption(addr, self.mm_cfg.Moderate))



class UpdateOldVarsTest(VersionsTestCase):
    """UpdateOldVars() (and ZapOldVars(), which runs first)."""

    def test_posters_data_version_10(self):
        # A list from before 1.0b6 (data_version 10 or lower) without the
        # posters_includes_members of some 1.0 betas: a non-empty posters
        # meant that only those addresses could post, so 1.0 reset
        # member_posting_only (1.0 versions.py did so for every such
        # list; today only for data_version <= 10).  Nothing converts
        # posters further when the list has no `moderated' (see
        # test_posters_with_moderated_fails for a list that has it): both
        # attributes stay on the list, unused.
        state = {'data_version': 10, 'posters': ['outsider@example.org'],
                 'member_posting_only': 1}
        mlist = self.update(state)
        self.assertEqual(mlist.member_posting_only, 0)
        self.assertEqual(mlist.posters, ['outsider@example.org'])
        self.assertEqual(mlist.accept_these_nonmembers, [])
        # Above data_version 10 member_posting_only is left alone.
        state = {'data_version': 11, 'posters': ['outsider@example.org'],
                 'member_posting_only': 1}
        mlist = self.update(state, name='u11')
        self.assertEqual(mlist.member_posting_only, 1)
        # posters_includes_members (added and dropped again in the 1.0
        # betas) decides instead, and goes away.
        for flag, expected in ((1, 1), (0, 0)):
            state = {'data_version': 10, 'posters': ['outsider@example.org'],
                     'member_posting_only': 2,
                     'posters_includes_members': flag}
            mlist = self.update(state, name='pim%d' % flag)
            self.assertEqual(mlist.member_posting_only, expected)
            self.assertNotIn('posters_includes_members', mlist.__dict__)

    # Mailman 1.0's MailList.InitVars() posting settings: every list
    # stored them together.
    STATE_10 = {'moderated': 0, 'member_posting_only': 0,
                'posters': ['outsider@example.org'],
                'forbidden_posters': []}

    def test_posters_with_moderated_fails(self):
        # See KNOWN-BUGS, "versions.py fails on old lists that have
        # posters".  The `moderated' conversion (2.1b3) deletes posters
        # before the 1.0 conversions read it.
        state = dict(self.STATE_10, data_version=10)
        with self.assertRaises(AttributeError) as cm:
            self.update(state)
        self.assertEqual(str(cm.exception), 'posters')
        state = dict(self.STATE_10, data_version=12,
                     posters_includes_members=1)
        with self.assertRaises(AttributeError) as cm:
            self.update(state, name='pim')
        self.assertEqual(str(cm.exception), 'posters')

    @unittest.expectedFailure
    def test_posters_with_moderated(self):
        # See KNOWN-BUGS, "versions.py fails on old lists that have
        # posters".  Only the addresses on posters could post without
        # approval.
        state = dict(self.STATE_10, data_version=10)
        mlist = self.update(state)
        self.assertEqual(mlist.accept_these_nonmembers,
                         ['outsider@example.org'])
        self.assertEqual(mlist.generic_nonmember_action, 1)
        for attr in ('posters', 'moderated', 'member_posting_only'):
            self.assertNotIn(attr, mlist.__dict__)

    def test_members_list_to_dict(self):
        # Before data file version 11 the members were lists.  Keys become
        # lower case; an address with upper case letters keeps its case
        # (domain lowercased) as the value.
        state = {'data_version': 10, 'posters': [],
                 'members': ['alice@example.com', 'Bob.Smith@Example.COM'],
                 'digest_members': ['Carol@Example.com']}
        mlist = self.update(state)
        self.assertEqual(mlist.members,
                         {'alice@example.com': 0,
                          'bob.smith@example.com': 'Bob.Smith@example.com'})
        self.assertEqual(mlist.digest_members,
                         {'carol@example.com': 'Carol@example.com'})
        self.assertTrue(mlist.isMember('BOB.SMITH@example.com'))
        self.assertEqual(mlist.getMemberCPAddress('bob.smith@example.com'),
                         'Bob.Smith@example.com')

    def test_moderated_and_posters(self):
        # The four cases of the 2.0 posting settings (versions.py
        # comments), with members alice and bob.
        members = {'alice@example.com': 0, 'bob@example.com': 0}
        cases = [
            # moderated: posters may post, members not on it are held.
            ('mod', 1, 0, ['alice@example.com', 'outsider@example.org'],
             ['outsider@example.org'], {'alice': 0, 'bob': 1}, 1, 1),
            # member_posting_only: members and posters may post.
            ('mpo', 0, 1, ['outsider@example.org'],
             ['outsider@example.org'], {'alice': 0, 'bob': 0}, 1, 0),
            # Neither, posters empty: anybody may post.
            ('open', 0, 0, [], [], {'alice': 0, 'bob': 0}, 0, 0),
            # Neither, posters not empty: only posters may post.
            ('only', 0, 0, ['alice@example.com', 'outsider@example.org'],
             ['outsider@example.org'], {'alice': 0, 'bob': 1}, 1, 1),
        ]
        for (name, moderated, mpo, posters, accept, flags, generic,
             default) in cases:
            state = {'data_version': 21, 'members': dict(members),
                     'moderated': moderated, 'member_posting_only': mpo,
                     'posters': list(posters), 'forbidden_posters': []}
            mlist = self.update(state, name=name)
            self.assertEqual(mlist.accept_these_nonmembers, accept, name)
            for who, flag in flags.items():
                self.assertEqual(
                    self.moderated(mlist, who + '@example.com'), bool(flag),
                    (name, who))
            self.assertEqual(mlist.generic_nonmember_action, generic, name)
            self.assertEqual(mlist.default_member_moderation, default, name)
            for attr in ('moderated', 'member_posting_only', 'posters',
                         'forbidden_posters'):
                self.assertNotIn(attr, mlist.__dict__, (name, attr))

    def test_posters_case_differs_from_member(self):
        # See KNOWN-BUGS, "versions.py compares 2.0 posters with members
        # case-sensitively".  With only posters allowed to post (not
        # moderated), 2.0 let Bob post (Hold.py lowercased the posters);
        # the conversion compares the member key with the address as
        # written on posters and sets his Moderate flag.
        state = {'data_version': 21,
                 'members': {'bob@example.com': 'Bob@example.com'},
                 'moderated': 0, 'member_posting_only': 0,
                 'posters': ['Bob@Example.com'], 'forbidden_posters': []}
        mlist = self.update(state)
        self.assertTrue(self.moderated(mlist, 'bob@example.com'))

    @unittest.expectedFailure
    def test_posters_case_differs_from_member_not_moderated(self):
        # See KNOWN-BUGS, "versions.py compares 2.0 posters with members
        # case-sensitively".
        state = {'data_version': 21,
                 'members': {'bob@example.com': 'Bob@example.com'},
                 'moderated': 0, 'member_posting_only': 0,
                 'posters': ['Bob@Example.com'], 'forbidden_posters': []}
        mlist = self.update(state)
        self.assertFalse(self.moderated(mlist, 'bob@example.com'))

    def test_forbidden_posters(self):
        # 2.0: a forbidden member is moderated, a forbidden non-member's
        # posts are held.
        state = {'data_version': 21,
                 'members': {'alice@example.com': 0, 'bob@example.com': 0},
                 'forbidden_posters': ['Bob@Example.com',
                                       'spammer@example.net']}
        mlist = self.update(state)
        self.assertTrue(self.moderated(mlist, 'bob@example.com'))
        self.assertFalse(self.moderated(mlist, 'alice@example.com'))
        self.assertEqual(mlist.hold_these_nonmembers,
                         ['spammer@example.net'])
        self.assertNotIn('forbidden_posters', mlist.__dict__)

    def test_bounce_settings(self):
        # The bounce settings of 2.0.13 (Bouncer.InitVars()) are removed
        # by ZapOldVars(); 2.1's bounce settings get their defaults.  The
        # 1.0b5 name mimimum_post_count_before_removal (sic) is renamed
        # to mimimum_post_count_before_bounce_action (sic), which nothing
        # uses or removes.
        mm_cfg = self.mm_cfg
        state = {'data_version': 21, 'minimum_removal_date': 5,
                 'minimum_post_count_before_bounce_action': 3,
                 'automatic_bounce_action': 1,
                 'max_posts_between_bounces': 5,
                 'mimimum_post_count_before_removal': 4,
                 'bounce_processing': 0}
        missing = ('bounce_score_threshold', 'bounce_info_stale_after',
                   'bounce_you_are_disabled_warnings',
                   'bounce_you_are_disabled_warnings_interval',
                   'bounce_unrecognized_goes_to_list_owner',
                   'bounce_notify_owner_on_bounce_increment',
                   'bounce_notify_owner_on_disable',
                   'bounce_notify_owner_on_removal')
        mlist = self.update(state, missing=missing)
        for attr in ('minimum_removal_date',
                     'minimum_post_count_before_bounce_action',
                     'automatic_bounce_action', 'max_posts_between_bounces',
                     'mimimum_post_count_before_removal'):
            self.assertNotIn(attr, mlist.__dict__, attr)
        self.assertEqual(mlist.mimimum_post_count_before_bounce_action, 4)
        self.assertEqual(mlist.bounce_processing, 0)
        for attr in missing:
            self.assertEqual(getattr(mlist, attr),
                             getattr(mm_cfg, 'DEFAULT_' + attr.upper()), attr)

    def test_automatically_remove(self):
        # 1.0b5's automatically_remove becomes automatic_bounce_action,
        # unless that was stored too.  ZapOldVars(), which removes
        # automatic_bounce_action, has run before, so it stays on the
        # list (unused) until the next upgrade.
        state = {'data_version': 15, 'automatically_remove': 2}
        mlist = self.update(state)
        self.assertNotIn('automatically_remove', mlist.__dict__)
        self.assertEqual(mlist.automatic_bounce_action, 2)
        state = {'data_version': 15, 'automatically_remove': 2,
                 'automatic_bounce_action': 3}
        mlist = self.update(state, name='both')
        self.assertNotIn('automatically_remove', mlist.__dict__)
        self.assertNotIn('automatic_bounce_action', mlist.__dict__)

    def test_bad_posters(self):
        # See KNOWN-BUGS, "versions.py does not hold the bad_posters of a
        # 1.0b5 list".  bad_posters is renamed to forbidden_posters after
        # forbidden_posters has been converted, so the addresses end up
        # in an attribute nothing reads.
        state = {'data_version': 15,
                 'members': {'bob@example.com': 0},
                 'bad_posters': ['bob@example.com', 'spammer@example.net']}
        mlist = self.update(state)
        self.assertNotIn('bad_posters', mlist.__dict__)
        self.assertEqual(mlist.forbidden_posters,
                         ['bob@example.com', 'spammer@example.net'])
        self.assertEqual(mlist.hold_these_nonmembers, [])
        self.assertFalse(self.moderated(mlist, 'bob@example.com'))

    @unittest.expectedFailure
    def test_bad_posters_are_held(self):
        # See KNOWN-BUGS, "versions.py does not hold the bad_posters of a
        # 1.0b5 list".
        state = {'data_version': 15,
                 'members': {'bob@example.com': 0},
                 'bad_posters': ['bob@example.com', 'spammer@example.net']}
        mlist = self.update(state)
        self.assertEqual(mlist.hold_these_nonmembers,
                         ['spammer@example.net'])
        self.assertTrue(self.moderated(mlist, 'bob@example.com'))
        self.assertNotIn('forbidden_posters', mlist.__dict__)

    def test_1_0b5_renames(self):
        # reminders_to_admins -> umbrella_list (1.0b6), closed ->
        # private_roster, auto_subscribe -> subscribe_policy (via
        # open_subscribe): 0 (open) only with ALLOW_OPEN_SUBSCRIBE, else
        # 1 (confirm); 2 (approval) for auto_subscribe 0.
        state = {'data_version': 15, 'reminders_to_admins': 1,
                 'closed': 0, 'auto_subscribe': 1}
        mlist = self.update(state)
        self.assertEqual(mlist.umbrella_list, 1)
        self.assertEqual(mlist.private_roster, 0)
        self.assertEqual(mlist.subscribe_policy, 1)
        for attr in ('reminders_to_admins', 'closed', 'auto_subscribe',
                     'open_subscribe'):
            self.assertNotIn(attr, mlist.__dict__, attr)
        self.patch(self.mm_cfg, 'ALLOW_OPEN_SUBSCRIBE', 1)
        mlist = self.update(state, name='open')
        self.assertEqual(mlist.subscribe_policy, 0)
        state = {'data_version': 15, 'auto_subscribe': 0}
        mlist = self.update(state, name='approve')
        self.assertEqual(mlist.subscribe_policy, 2)
        # A value stored under the new name wins.
        state = {'data_version': 15, 'reminders_to_admins': 1,
                 'umbrella_list': 0, 'closed': 0, 'private_roster': 1}
        mlist = self.update(state, name='both')
        self.assertEqual(mlist.umbrella_list, 0)
        self.assertEqual(mlist.private_roster, 1)
        self.assertNotIn('reminders_to_admins', mlist.__dict__)
        self.assertNotIn('closed', mlist.__dict__)
        # Without the old names, missing settings get their defaults.
        mlist = self.update({'data_version': 15}, name='none',
                            missing=('umbrella_list', 'administrivia',
                                     'admin_member_chunksize',
                                     'admin_notify_mchanges'))
        self.assertEqual(mlist.umbrella_list,
                         self.mm_cfg.DEFAULT_UMBRELLA_LIST)
        self.assertEqual(mlist.administrivia,
                         self.mm_cfg.DEFAULT_ADMINISTRIVIA)
        self.assertEqual(mlist.admin_member_chunksize,
                         self.mm_cfg.DEFAULT_ADMIN_MEMBER_CHUNKSIZE)
        self.assertEqual(mlist.admin_notify_mchanges,
                         self.mm_cfg.DEFAULT_ADMIN_NOTIFY_MCHANGES)

    def test_2_1_renames(self):
        # dont_respond_to_post_requests (2.0) -> respond_to_post_requests
        # (2.1b3); author_is_list (2.1.16rc2 only) -> from_is_list.
        state = {'data_version': 21, 'dont_respond_to_post_requests': 1}
        mlist = self.update(state, missing=('respond_to_post_requests',))
        self.assertEqual(mlist.respond_to_post_requests, False)
        self.assertNotIn('dont_respond_to_post_requests', mlist.__dict__)
        state = {'data_version': 104, 'author_is_list': 1}
        mlist = self.update(state, name='rc2')
        self.assertEqual(mlist.from_is_list, 1)
        self.assertNotIn('author_is_list', mlist.__dict__)
        mlist = self.update({'data_version': 104}, name='none',
                            missing=('from_is_list',))
        self.assertEqual(mlist.from_is_list,
                         self.mm_cfg.DEFAULT_FROM_IS_LIST)

    def test_topics_below_106(self):
        # Topic patterns were compiled with re.VERBOSE before 2.1.20
        # (data_version 106): white space and comments are stripped.
        topics = [('bikes', 'bicycle   # two wheels\n | tandem', 'Bikes', 0)]
        mlist = self.update({'data_version': 105, 'topics': topics})
        self.assertEqual(mlist.topics,
                         [('bikes', 'bicycle|tandem', 'Bikes', 0)])
        mlist = self.update({'data_version': 106, 'topics': list(topics)},
                            name='new')
        self.assertEqual(mlist.topics, topics)

    def test_ru_recode_below_108(self):
        # Russian was KOI8-R until 2.1.18; data from before 2.1.19
        # (data_version below 108) is read as today's charset where it
        # is valid in it and else as KOI8-R, also inside lists, tuples
        # and dict values.
        from Mailman import Utils
        self.assertEqual(Utils.GetCharSet('ru'), 'utf-8')
        mlist = self.update(self.old_state('ru', 107, 'koi8-r', RU_TEXTS))
        self.check_texts(mlist, RU_TEXTS)
        # From data_version 108 on the strings are UTF-8, so these do
        # not decode.
        mlist = self.update(self.old_state('ru', 108, 'koi8-r', RU_TEXTS),
                            name='v108')
        self.check_texts(mlist, self.misread(RU_TEXTS, 'koi8-r', 'utf-8'))
        # Only Russian and Romanian lists are recoded.
        mlist = self.update(self.old_state('en', 107, 'koi8-r', RU_TEXTS),
                            name='en')
        self.check_texts(mlist,
                         self.misread(RU_TEXTS, 'koi8-r', 'iso-8859-1'))

    def test_ro_recode_below_108(self):
        # Romanian was ISO-8859-2 until 2.1.18.
        from Mailman import Utils
        self.assertEqual(Utils.GetCharSet('ro'), 'utf-8')
        mlist = self.update(self.old_state('ro', 107, 'iso-8859-2',
                                           RO_TEXTS))
        self.check_texts(mlist, RO_TEXTS)
        mlist = self.update(self.old_state('ro', 108, 'iso-8859-2',
                                           RO_TEXTS), name='v108')
        self.check_texts(mlist, self.misread(RO_TEXTS, 'iso-8859-2', 'utf-8'))

    def misread(self, texts, stored, read):
        return [t.encode(stored).decode(read, 'surrogateescape')
                for t in texts]

    def old_state(self, lang, version, charset, texts):
        """The state that MailList.Load() reads from a config.pck in which
        Python 2 stored ``texts`` as byte strings in ``charset`` (pickle
        protocol 3 writes bytes as the reader gives a Python 2 str)."""
        from Mailman import Storage
        info, desc, name, topic = [t.encode(charset) for t in texts]
        stored = {
            b'data_version': version, b'preferred_language': lang.encode(),
            b'info': info, b'description': desc,
            b'members': {b'member@example.org': 0},
            b'usernames': {b'member@example.org': name},
            b'topics': [(b'bikes', b'bike', topic, 0)],
            b'subject_prefix': b'[test] ',
        }
        return Storage.load_config(io.BytesIO(pickle.dumps(stored, 3)))

    def check_texts(self, mlist, texts):
        info, desc, name, topic = texts
        self.assertEqual(mlist.info, info)
        self.assertEqual(mlist.description, desc)
        self.assertEqual(mlist.usernames, {'member@example.org': name})
        self.assertEqual(mlist.topics, [('bikes', 'bike', topic, 0)])
        self.assertEqual(mlist.subject_prefix, '[test] ')



class NewVarsTest(VersionsTestCase):
    """NewVars(): attributes added since 1.2 get a default when missing."""

    MISSING = {
        'autorespond_postings': 0, 'autoresponse_graceperiod': 90,
        'postings_responses': {}, 'reply_goes_to_list': '',
        'available_languages': [], 'digest_last_sent_at': 0,
        'mod_password': None, 'post_password': None, 'moderator': [],
        'topics': [], 'topics_enabled': 0, 'topics_bodylines_limit': 5,
        'one_last_digest': {}, 'usernames': {}, 'personalize': 0,
        'include_rfc2369_headers': 1, 'include_list_post_header': 1,
        'include_sender_header': 1, 'ban_list': [], 'delivery_status': {},
        'member_moderation_action': 0, 'member_moderation_notice': '',
        'dmarc_moderation_notice': '', 'dmarc_moderation_addresses': [],
        'emergency': 0, 'hold_and_cmd_autoresponses': {},
        'news_prefix_subject_too': 1, 'news_moderation': 0,
        'header_filter_rules': [], 'scrub_nondigest': 0,
        'pass_filename_extensions': [], 'max_days_to_hold': 0,
        'nonmember_rejection_notice': '',
    }
    # Missing attributes whose default is the mm_cfg DEFAULT_<NAME>.
    MISSING_CFG = (
        'digest_volume_frequency', 'first_strip_reply_to',
        'subscribe_auto_approval', 'unsubscribe_policy', 'send_goodbye_msg',
        'bounce_score_threshold', 'filter_mime_types', 'pass_mime_types',
        'filter_content', 'convert_html_to_plaintext', 'filter_action',
        'dmarc_moderation_action', 'dmarc_quarantine_moderation_action',
        'dmarc_none_moderation_action', 'dmarc_wrapped_message_text',
        'member_verbosity_threshold', 'member_verbosity_interval',
        'equivalent_domains', 'new_member_options', 'drop_cc',
        'filter_filename_extensions', 'collapse_alternatives',
        'regular_exclude_lists', 'regular_include_lists',
        'regular_exclude_ignore')

    def test_missing_attributes_get_defaults(self):
        mm_cfg = self.mm_cfg
        missing = (list(self.MISSING) + list(self.MISSING_CFG) +
                   ['preferred_language', 'encode_ascii_prefixes'])
        mlist = self.update({'data_version': 21}, missing=missing)
        for attr, value in self.MISSING.items():
            self.assertEqual(getattr(mlist, attr), value, attr)
        for attr in self.MISSING_CFG:
            self.assertEqual(getattr(mlist, attr),
                             getattr(mm_cfg, 'DEFAULT_' + attr.upper()), attr)
        self.assertEqual(mlist.preferred_language,
                         mm_cfg.DEFAULT_SERVER_LANGUAGE)
        # English is us-ascii: ASCII prefixes are not encoded.
        self.assertEqual(mlist.encode_ascii_prefixes, 0)

    def test_encode_ascii_prefixes_for_other_charsets(self):
        mlist = self.update({'data_version': 21, 'preferred_language': 'ru'},
                            missing=('encode_ascii_prefixes',))
        self.assertEqual(mlist.encode_ascii_prefixes, 2)

    def test_stored_values_are_kept(self):
        state = {'data_version': 21, 'ban_list': ['^spam@'],
                 'topics_bodylines_limit': 9, 'reply_goes_to_list': 1,
                 'encode_ascii_prefixes': 1, 'emergency': 1}
        mlist = self.update(state)
        for attr in state:
            if attr != 'data_version':
                self.assertEqual(getattr(mlist, attr), state[attr], attr)



class UpdateOldUsersTest(VersionsTestCase):
    def test_password_keys_and_bounce_info(self):
        # Password keys are lowercased (1.0b11).  Bounce information is
        # kept only for members, and only as _BounceInfo (2.1a4); the
        # 2.0 lists [time, post_id, post_id] are dropped.
        from Mailman.Bouncer import _BounceInfo
        info = _BounceInfo('alice@example.com', 1.0, (2004, 1, 25), 3)
        ghost = _BounceInfo('ghost@example.com', 1.0, (2004, 1, 25), 3)
        state = {'data_version': 21,
                 'members': {'alice@example.com': 0, 'bob@example.com': 0},
                 'passwords': {'Alice@Example.COM': 'alicepw',
                               'bob@example.com': 'bobpw'},
                 'bounce_info': {'alice@example.com': info,
                                 'ghost@example.com': ghost,
                                 'bob@example.com': [1012300000.0, 3.0,
                                                     4.0]}}
        mlist = self.update(state)
        self.assertEqual(mlist.passwords, {'alice@example.com': 'alicepw',
                                           'bob@example.com': 'bobpw'})
        self.assertEqual(mlist.getMemberPassword('ALICE@example.com'),
                         'alicepw')
        self.assertEqual(list(mlist.bounce_info), ['alice@example.com'])
        self.assertTrue(mlist.getBounceInfo('alice@example.com') is info)



class CanonicalizeUserOptionsTest(VersionsTestCase):
    def state(self, **extra):
        mm_cfg = self.mm_cfg
        state = {
            'data_version': 21,
            'members': {'alice@example.com': 0, 'bob@example.com': 0},
            'user_options': {
                'Alice@Example.COM': mm_cfg.DisableMime,
                'alice@example.com': mm_cfg.AcknowledgePosts,
                'BOB@example.com': mm_cfg.DisableDelivery,
                None: mm_cfg.DisableMime,
                'ghost@example.com': mm_cfg.DisableMime},
        }
        state.update(extra)
        return state

    def test_keys_folded_and_options_merged(self):
        # 1.0rc3: the keys are lowercased and the flags of the same
        # address merged; a None key and options of non-members go;
        # DisableDelivery becomes the delivery status UNKNOWN (2.1a4).
        from Mailman.MemberAdaptor import UNKNOWN, ENABLED
        mm_cfg = self.mm_cfg
        mlist = self.update(self.state(), missing=('useropts_version',))
        # bob's only flag was DisableDelivery: his entry goes.
        self.assertEqual(mlist.user_options, {
            'alice@example.com': mm_cfg.DisableMime | mm_cfg.AcknowledgePosts})
        self.assertTrue(mlist.getMemberOption('alice@example.com',
                                              mm_cfg.DisableMime))
        self.assertTrue(mlist.getMemberOption('alice@example.com',
                                              mm_cfg.AcknowledgePosts))
        self.assertEqual(mlist.getDeliveryStatus('bob@example.com'), UNKNOWN)
        self.assertEqual(mlist.getDeliveryStatus('alice@example.com'),
                         ENABLED)
        self.assertEqual(mlist.useropts_version, 1)

    def test_done_once(self):
        # useropts_version 1 (stored by any 2.1 release) stops it.
        state = self.state(useropts_version=1)
        options = dict(state['user_options'])
        mlist = self.update(state)
        self.assertEqual(mlist.user_options, options)



class NewRequestsDatabaseTest(VersionsTestCase):
    def test_old_requests_are_held_again(self):
        # Before 1.2 held posts and subscriptions were kept in the list's
        # `requests' dict.  They are held again through HoldMessage() and
        # HoldSubscription() (new ids and times, server language); an
        # unknown kind is logged and kept.
        text = ('From: outsider@example.org\nSubject: Old held post\n\n'
                'Held by Mailman 1.x.\n')
        requests = {
            'post': [(3, 900000000.0, ('outsider@example.org', text),
                      'Post by non-member to a members-only list',
                      'Old held post')],
            'add_member': [(4, 900000001.0, 1, 'dave@example.com',
                            'davepw')],
            'frobnicate': [(5, 900000002.0)],
        }
        mlist = self.update({'data_version': 15, 'requests': requests})
        held = mlist.GetHeldMessageIds()
        subs = mlist.GetSubscriptionIds()
        self.assertEqual(len(held), 1)
        self.assertEqual(len(subs), 1)
        when, sender, subject, reason, filename, msgdata = \
            mlist.GetRecord(held[0])
        self.assertEqual((sender, subject, reason),
                         ('outsider@example.org', 'Old held post',
                          'Post by non-member to a members-only list'))
        path = os.path.join(self.mm_cfg.DATA_DIR, filename)
        self.assertTrue(os.path.exists(path), path)
        when, addr, fullname, password, digest, lang = \
            mlist.GetRecord(subs[0])
        self.assertEqual((addr, fullname, password, digest, lang),
                         ('dave@example.com', '', 'davepw', 1,
                          self.mm_cfg.DEFAULT_SERVER_LANGUAGE))
        self.assertEqual(mlist.requests,
                         {'frobnicate': [(5, 900000002.0)]})
        self.assertIn("VERY BAD NEWS.  Unknown pending request type "
                      "`frobnicate' found for list: u", self.error_log())

    def test_old_requests_keep_their_bytes(self):
        # The `requests' dict of a 1.x list holds byte strings in the
        # list's charset, which Load() reads as text.  The post is held
        # with the bytes it was stored with, and the address and the
        # password of the subscription are read as ASCII, as everywhere:
        # other bytes are surrogate escapes.
        from Mailman import Storage
        body = u'Grüße von Mailman 1.x.\n'.encode('iso-8859-1')
        text = (b'From: outsider@example.org\nSubject: Alt\n'
                b'Content-Type: text/plain; charset=iso-8859-1\n\n' + body)
        password = u'passwört'.encode('iso-8859-1')
        stored = {
            b'data_version': 15, b'preferred_language': b'de',
            b'requests': {
                b'post': [(3, 900000000.0, (b'outsider@example.org', text),
                           u'Nur für Mitglieder'.encode('iso-8859-1'),
                           b'Alt')],
                b'add_member': [(4, 900000001.0, 0, b'dave@example.com',
                                 password)],
            },
        }
        state = Storage.load_config(io.BytesIO(pickle.dumps(stored, 3)))
        mlist = self.update(state)
        [held] = mlist.GetHeldMessageIds()
        [sub] = mlist.GetSubscriptionIds()
        when, sender, subject, reason, filename, msgdata = \
            mlist.GetRecord(held)
        self.assertEqual(reason, u'Nur für Mitglieder')
        from Mailman import ListAdmin
        msg = ListAdmin.readMessage(os.path.join(self.mm_cfg.DATA_DIR,
                                                 filename))
        self.assertEqual(msg.as_stored_bytes().split(b'\n\n', 1)[1], body)
        when, addr, fullname, pw, digest, lang = mlist.GetRecord(sub)
        self.assertEqual((addr, pw), ('dave@example.com',
                                      u'passw\udcf6rt'))
        mlist.Save()
        with open(os.path.join(mlist.fullpath(), 'request.pck'),
                  'rb') as fp:
            db = pickle.load(fp)
        self.assertEqual(db[sub][1][3], u'passw\udcf6rt')
        self.assertEqual(db['version'], (0, 2))

    def test_no_old_requests(self):
        mlist = self.update({'data_version': 15},
                            missing=('requests',))
        self.assertEqual(mlist.NumRequestsPending(), 0)
        self.assertNotIn('requests', mlist.__dict__)



class FirstLoadTest(VersionsTestCase):
    """The first load of a list that an earlier release stored converts
    its configuration and, by the data_version it was stored with, its
    pending and requests databases (MailList.CheckVersion())."""

    def python2_list(self, name, language, version, text, **values):
        """Store the list ``name`` as Python 2 did (pickle protocol 3
        writes bytes as the reader gives a Python 2 str): the
        configuration with ``values``, a pending subscription and a held
        subscription with the full name ``text`` (bytes) and a held
        message with that reason and rejection notice.  Return the
        directory of the list."""
        from Mailman.UserDesc import UserDesc
        mlist = self.make_list(name)
        mlist.Unlock()
        lang = language.encode('ascii')

        def path(base):
            return os.path.join(mlist.fullpath(), base)
        with open(path('config.pck'), 'rb') as fp:
            config = pickle.load(fp)
        config.update(data_version=version, preferred_language=lang,
                      available_languages=[b'en', lang], **values)
        ud = UserDesc()
        ud.__dict__.update(address=b'a@example.com', fullname=text,
                           password=b'pw', digest=0, language=lang)
        pending = {b'c1': (b'S', ud), b'c2': (b'U', b'old@example.com'),
                   b'version': 2,
                   b'evictions': {b'c1': time.time() + 3600, b'c2': 1.5}}
        requests = {
            1: (1, (1.5, b's@example.org', b'Subject', text,
                    b'heldmsg-x-1.pck',
                    {b'lang': lang, b'rejection_notice': text})),
            2: (2, (2.5, b'b@example.com', text, b'pw', 0, lang)),
            b'version': (0, 1)}
        for base, value in (('config.pck', config), ('pending.pck', pending),
                            ('request.pck', requests)):
            with open(path(base), 'wb') as fp:
                pickle.dump(value, fp, 3)
        return mlist.fullpath()

    def load(self, name, lock=0):
        from Mailman import MailList
        mlist = MailList.MailList(name, lock=lock)
        self._lists.append(mlist)
        return mlist

    def stored(self, dirname, base):
        with open(os.path.join(dirname, base), 'rb') as fp:
            data = fp.read()
        self.assertEqual(data[:2], b'\x80\x04', base)
        return pickle.loads(data)

    def test_databases_read_by_the_stored_data_version(self):
        # Russian and Romanian text was KOI8-R and ISO-8859-2 before
        # data_version 108 and is UTF-8 since; once the list is saved,
        # its data_version does not say any more which it was.
        cases = (('ru', 107, 'koi8-r', RU_NAME), ('ro', 98, 'iso-8859-2',
                                                  RO_TEXTS[2]),
                 ('ru', 108, 'utf-8', RU_NAME), ('ru', 112, 'utf-8', RU_NAME))
        for i, (language, version, charset, name) in enumerate(cases):
            with self.subTest(language=language, version=version):
                dirname = self.python2_list(
                    'l%d' % i, language, version, name.encode(charset),
                    description=name.encode(charset))
                mlist = self.load('l%d' % i)
                self.assertFalse(mlist.Locked())
                self.assertEqual(mlist.description, name)
                self.assertEqual(mlist.data_version,
                                 self.mm_cfg.DATA_FILE_VERSION)
                self.assertEqual(self.mm_cfg.DATA_FILE_VERSION, 114)
                self.assertEqual(
                    self.stored(dirname, 'config.pck')['data_version'], 114)
                pending = self.stored(dirname, 'pending.pck')
                self.assertEqual(pending['version'], 3)
                self.assertEqual(pending['c1'][1].fullname, name)
                # Also a record that has expired: nothing but the
                # format changes.
                self.assertEqual(pending['c2'], ('U', 'old@example.com'))
                self.assertEqual(pending['evictions']['c2'], 1.5)
                requests = self.stored(dirname, 'request.pck')
                self.assertEqual(requests['version'], (0, 2))
                self.assertEqual(requests[1][1][3], name)
                self.assertEqual(requests[1][1][5]['rejection_notice'], name)
                self.assertEqual(requests[2][1][2], name)
                # And so they read from now on.
                mlist.Lock()
                self.assertEqual(mlist.GetRecord(2)[2], name)
                self.assertEqual(mlist.pend_confirm('c1')[1].fullname, name)
                mlist.Unlock()
        # Text in the old charset of a list stored since: the bytes are
        # kept, they are not text.
        dirname = self.python2_list('late', 'ru', 108,
                                    RU_NAME.encode('koi8-r'))
        self.load('late')
        escaped = RU_NAME.encode('koi8-r').decode('utf-8', 'surrogateescape')
        self.assertEqual(self.stored(dirname, 'pending.pck')['c1'][1].fullname,
                         escaped)
        self.assertEqual(self.stored(dirname, 'request.pck')[2][1][2],
                         escaped)
        self.assertEqual(self.error_log(), u'')

    def test_bytes_that_are_not_text_are_logged_once(self):
        # Latin-1 bytes in a Japanese list (EUC-JP).
        dirname = self.python2_list('ja', 'ja', 112, b'Ren\xe9',
                                    description=b'caf\xe9', info=b'ascii',
                                    subject_prefix=b'[caf\xe9] ')
        mlist = self.load('ja')
        self.assertEqual(mlist.description, u'caf\udce9')
        self.assertEqual(mlist._escaped, ['description', 'subject_prefix'])
        log = self.error_log()
        for name in ('description', 'subject_prefix'):
            self.assertIn(u'ja: %s holds bytes that are not euc-jp text'
                          % name, log)
        self.assertEqual(log.count(u'holds bytes'), 2)
        config = self.stored(dirname, 'config.pck')
        self.assertEqual(config['description'], u'caf\udce9')
        # Loaded again, it is the same and nothing is said.
        again = self.load('ja', lock=1)
        self.assertEqual(again._escaped, [])
        self.assertEqual(again.description, u'caf\udce9')
        again.Save()
        self.assertEqual(self.stored(dirname, 'config.pck'), config)
        self.assertEqual(self.error_log(), log)

    def test_database_that_cannot_be_read_is_left(self):
        # The list loads all the same.
        dirname = self.python2_list('bad', 'en', 112, b'Name')
        for base in ('pending.pck', 'request.pck'):
            with open(os.path.join(dirname, base), 'wb') as fp:
                fp.write(b'garbage\n')
        mlist = self.load('bad')
        self.assertEqual(mlist.data_version, 114)
        for base in ('pending.pck', 'request.pck'):
            with open(os.path.join(dirname, base), 'rb') as fp:
                self.assertEqual(fp.read(), b'garbage\n')
        log = self.error_log()
        self.assertIn(u'bad: requests database not updated: ', log)
        self.assertIn(u'bad: pending database not updated: ', log)

    def test_templates_recoded_with_the_configuration(self):
        # A list that Python 2 stored had its own templates in the
        # charset of their language, KOI8-R for Russian and ISO-8859-2
        # for Romanian before data_version 108; they are recoded to
        # UTF-8 with its configuration, those of every language it has.
        # A file that is UTF-8 already is left.
        # Nothing else says where the files come from, so for a list
        # that Python 3 wrote (mailman2-python3, mm2) they are left too.
        ru = u'<p>Добро пожаловать</p>\n'
        ro = u'<p>Bine aţi venit</p>\n'
        ja = u'<p>ようこそ</p>\n'
        de = u'<p>Willkommen in Köln</p>\n'
        cases = (
            # name, language, data_version, Python 2, dir, text, charset,
            # recoded
            ('r1', 'ru', 107, True, 'ru', ru, 'koi8-r', True),
            ('r2', 'ro', 98, True, 'ro', ro, 'iso-8859-2', True),
            ('r3', 'ru', 107, True, 'ru', ru, 'utf-8', False),
            ('r4', 'ru', 108, True, 'ru', ru, 'koi8-r', False),
            ('r5', 'ru', 107, False, 'ru', ru, 'koi8-r', False),
            ('r6', 'en', 107, True, 'ru', ru, 'koi8-r', True),
            ('j1', 'ja', 112, True, 'ja', ja, 'euc-jp', True),
            ('j2', 'ja', 112, False, 'ja', ja, 'euc-jp', False),
            ('d1', 'en', 112, True, 'de', de, 'iso-8859-1', True),
        )
        for (name, language, version, python2, lang, text, charset,
             recoded) in cases:
            with self.subTest(name=name):
                path = self.list_with_template(name, language, version,
                                               python2, lang, text, charset)
                mlist = self.load(name)
                with open(path, 'rb') as fp:
                    data = fp.read()
                self.assertEqual(data, text.encode(
                    'utf-8' if recoded else charset))
                self.assertEqual(os.listdir(os.path.dirname(path)),
                                 ['listinfo.html'])
                self.assertEqual(mlist._recoded_templates,
                                 [(path, charset)] if recoded else [])
        self.assertEqual(self.error_log(), u'')
        # Loaded again, nothing changes.
        self.assertEqual(self.load('r1')._recoded_templates, [])

    def list_with_template(self, name, language, version, python2, lang,
                           text, charset):
        # The path of listinfo.html, in charset, in the directory lang of
        # a new list.
        dirname = self.python2_list(name, language, version, b'N')
        if python2:
            # Python 2 pickled the attribute names as str, which
            # Python 3 reads as bytes.
            path = os.path.join(dirname, 'config.pck')
            with open(path, 'rb') as fp:
                config = pickle.load(fp)
            with open(path, 'wb') as fp:
                pickle.dump(dict((k.encode('ascii'), v)
                                 for k, v in config.items()), fp, 3)
        os.mkdir(os.path.join(dirname, lang))
        path = os.path.join(dirname, lang, 'listinfo.html')
        with open(path, 'wb') as fp:
            fp.write(text.encode(charset))
        return path

    def test_pending_database_without_evictions_is_left(self):
        dirname = self.python2_list('noev', 'en', 112, b'Name')
        data = pickle.dumps({b'c1': (b'U', b'a@example.com'), b'version': 2},
                            3)
        with open(os.path.join(dirname, 'pending.pck'), 'wb') as fp:
            fp.write(data)
        mlist = self.load('noev')
        self.assertEqual(mlist.data_version, 114)
        with open(os.path.join(dirname, 'pending.pck'), 'rb') as fp:
            self.assertEqual(fp.read(), data)
        self.assertIn(u'noev: pending database not updated: ',
                      self.error_log())
        self.assertEqual(self.stored(dirname, 'request.pck')[2][1][1],
                         'b@example.com')

    def test_list_without_databases(self):
        dirname = self.python2_list('none', 'en', 112, b'Name')
        os.remove(os.path.join(dirname, 'pending.pck'))
        os.remove(os.path.join(dirname, 'request.pck'))
        self.load('none')
        self.assertFalse(os.path.exists(os.path.join(dirname, 'pending.pck')))
        self.assertEqual(self.stored(dirname, 'request.pck'),
                         {'version': (0, 2)})



class HexVersionTest(UnitTestCase):
    def test_newer_than_the_last_release_of_mailman(self):
        # bin/update upgrades what an older HEX_VERSION wrote: 2.1.39
        # final, the last release of Mailman 2.1, is 0x20127f0.
        from Mailman import Version
        self.assertGreater(Version.HEX_VERSION, 0x20127f0)

    def test_newer_than_mailman2_python3(self):
        # mailman2-python3 calls itself 2.2.0 (0x20200f0); its lists are
        # upgraded too.
        from Mailman import Version
        self.assertGreater(Version.HEX_VERSION, 0x20200f0)
