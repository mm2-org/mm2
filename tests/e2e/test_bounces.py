# -*- coding: utf-8 -*-
"""Bounce processing: Queue/BounceRunner, Bouncer.py, Bouncers/* and
cron/disabled.

Bounces are fed to ``scripts/bounces`` (the -bounces alias).  The bounce
runner collects them and registers them in the list when it finishes, which
``qrunner -o`` (what ``drain`` runs) does at once; nothing here waits for
REGISTER_BOUNCES_EVERY.  Bounce state is read from the list's config.pck
with bin/dumpdb.

Time-based settings are made immediate through list attributes, not by
sleeping: ``bounce_score_threshold`` of 1.0 disables a member on the first
bounce, ``bounce_you_are_disabled_warnings`` sets how many notices a
disabled member gets before removal, a negative ``bounce_info_stale_after``
makes any bounce info stale, and ``cron/disabled -f`` ignores the interval
between notices.  Only one bounce per member and day is scored, so a score
above 1.0 cannot be reached in a test; thresholds are set accordingly.
"""
from __future__ import print_function

import re
import unittest

from mmtest.bounces import BOUNCES, rewrite, sample_bytes
from mmtest.case import MailmanTestCase
from mmtest.compat import to_text
from mmtest.mailflow import HOST, MailFlowMixin

OWNER = 'owner@example.com'
PW = 'memberpw'
# notices to the list owner
NOTICES = 'test-owner@' + HOST
MEMBER = 'member@example.com'

# Delivery status values of Mailman/MemberAdaptor.py (ENABLED is 0, and an
# enabled member has no entry in delivery_status).
BYADMIN, BYBOUNCE = 3, 4

# One sample per bounce detector in Mailman/Bouncers (names as in the legacy
# tests/test_bounces.py): (module that recognises it, file in tests/bounces,
# the address in it that is rewritten to the member (None: leave the file
# alone), the member or None for a generated one).  Caiwireless and
# Compuserve have no sample file, and Sina is not in BouncerAPI's pipeline
# (test_sina_bounce_is_not_detected).  Several of these are also matched by
# an earlier module in BouncerAPI's list; the module column says who the
# sample is meant for.
SAMPLES = [
    ('Postfix', 'postfix_01.txt', 'xxxxx@local.ie', None),
    ('Exim', 'exim_01.txt', 'userx@its.example.nl', None),
    ('SimpleMatch', 'sendmail_01.txt', 'zzzzz@shaft.coal.nl', None),
    ('SimpleMatch', 'simple_01.txt', 'bbbsss@example.com', None),
    ('GroupWise', 'groupwise_01.txt', 'userx@example.EDU', None),
    ('Exchange', 'groupwise_02.txt', 'userx@example.com', None),
    ('Exchange', 'microsoft_01.txt', 'userx@example.COM', None),
    # Yale's bounce names the user without a domain; the detector makes
    # both userx@yale.edu and userx@cs.yale.edu out of it.
    ('Yale', 'yale_01.txt', None, 'userx@yale.edu'),
    ('DSN', 'dsn_01.txt', 'userx@example.com', None),
    ('SMTP32', 'smtp32_01.txt', 'userx@example.ph', None),
    ('Qmail', 'qmail_01.txt', 'userx@example.de', None),
    ('LLNL', 'llnl_01.txt', 'user1@example.gov', None),
    ('Netscape', 'netscape_01.txt', 'aaaaa@corel.com', None),
    ('Yahoo', 'yahoo_01.txt', 'userx@example.com', None),
    # AOL's bounce lists the bare screen name; the detector adds @aol.com.
    ('AOL', 'aol_01.txt', None, 'screenname@aol.com'),
]

# Recognised as a non-fatal notice (Stop): not scored, not forwarded.
STOP_SAMPLES = [
    ('SimpleWarning', 'simple_03.txt'),
    ('DSN', 'dsn_05.txt'),
]

# No address can be found in it.
UNRECOGNIZED_SAMPLE = 'dumbass_01.txt'



class BounceBase(MailFlowMixin, MailmanTestCase):
    def setUp(self):
        super(BounceBase, self).setUp()
        self.create_list('test', owner=OWNER)

    def add_members(self, *addresses):
        """Subscribe addresses, each with the known password PW (it is in
        the notices they get)."""
        self.subscribe('test', *addresses)
        for addr in addresses:
            self.set_member_password('test', addr, PW)

    def bounce(self, raw, listname='test'):
        """Feed a bounce through scripts/bounces and run the queues; returns
        what Mailman sent."""
        return self.flow(listname, raw, script='bounces')

    def delivery_status(self, listname='test'):
        """{member: delivery status value} of the members whose delivery is
        not enabled; status times are volatile and left out."""
        out = self.dump(listname)
        mo = re.search(r"'delivery_status': \{(.*?)\}", out, re.S)
        return dict((a, int(s)) for a, s in re.findall(
            r"'([^']+)': \((\d+), ", mo.group(1)))

    def golden_all(self, scenario, msgs, expect=None):
        """A golden for every message sent, bounce_<scenario>[_<n>], in a
        stable order."""
        self.assert_each_delivered_golden(
            'bounce_%s' % scenario, msgs, expect, mask=self.MASKS)

    # Masks the date of the last bounce ("24-Nov-2026") that the disable
    # notices quote, and the token of a probe's envelope sender.
    MASKS = [(r'\b\d\d-[A-Z][a-z]{2}-\d{4}\b', u'<BOUNCE-DATE>'),
             (r'(?<=test-bounces\+)[0-9a-f]{40}(?=@)', u'<HEX40>')]

    def golden_mail(self, name, captured):
        """Like assert_delivered_golden, with the bounce masks."""
        self.assert_delivered_golden(name, captured, mask=self.MASKS)

    def no_mail(self, msgs):
        self.assertEqual([], [m.rcpttos for m in msgs])



class SampleTest(BounceBase):
    def member_for(self, filename):
        return filename.replace('_', '-').replace('.txt', '') + \
            '@example.org'

    def test_bounce_samples_scored(self):
        members = []
        raws = []
        for module, filename, addr, member in SAMPLES:
            member = member or self.member_for(filename)
            members.append(member)
            raws.append(rewrite(sample_bytes(filename), BOUNCES, addr,
                                member))
        self.add_members(*members)
        self.smtp.clear()
        for raw in raws:
            self.assert_ok(self.post('test', raw, script='bounces'))
        self.drain()
        # Every detector found its member, each with one hard bounce, and
        # nobody was disabled.
        self.assertEqual(dict((m, (1.0, 3, False)) for m in members),
                         self.bounce_info())
        self.assertEqual({}, self.delivery_status())
        self.no_mail(self.smtp.messages)
        self.assertEqual(len(SAMPLES),
                         self.log('bounce').count('bounce score: 1.0'))

    def test_stop_samples_not_scored_nor_forwarded(self):
        self.add_members(MEMBER)
        for module, filename in STOP_SAMPLES:
            raw = rewrite(sample_bytes(filename), BOUNCES)
            self.no_mail(self.bounce(raw))
        self.assertEqual({}, self.bounce_info())
        # Control: an ordinary bounce for the member is scored.
        self.no_mail(self.bounce(rewrite(sample_bytes('postfix_01.txt'),
                                         BOUNCES, 'xxxxx@local.ie', MEMBER)))
        self.assertEqual({MEMBER: (1.0, 3, False)}, self.bounce_info())

    def test_sina_bounce_is_not_detected(self):
        # Bouncers/Sina.py is never called: it is not in BOUNCE_PIPELINE
        # (KNOWN-BUGS, "Sina bounce detector is not in the pipeline").  The
        # bounce is forwarded to the owner as unrecognized instead.  Control:
        # test_bounce_samples_scored detects the other modules' samples.
        self.add_members('userx@sina.com')
        msgs = self.bounce(rewrite(sample_bytes('sina_01.txt'), BOUNCES))
        self.assertEqual([[OWNER]], [m.rcpttos for m in msgs])
        self.assertEqual({}, self.bounce_info())

    @unittest.expectedFailure
    def test_sina_bounce_is_scored(self):
        # The correct behaviour for the entry named above.
        self.add_members('userx@sina.com')
        self.bounce(rewrite(sample_bytes('sina_01.txt'), BOUNCES))
        self.assertEqual({'userx@sina.com': (1.0, 3, False)},
                         self.bounce_info())

    def test_bounce_dedup_one_score_per_day(self):
        self.add_members(MEMBER)
        raw = rewrite(sample_bytes('postfix_01.txt'), BOUNCES,
                      'xxxxx@local.ie', MEMBER)
        self.bounce(raw)
        self.bounce(raw)
        self.assertEqual({MEMBER: (1.0, 3, False)}, self.bounce_info())
        self.assertIn('already scored a bounce for date',
                      self.log('bounce'))

    def test_bounce_for_non_member_is_ignored(self):
        self.add_members(MEMBER)
        msgs = self.bounce(rewrite(sample_bytes('postfix_01.txt'), BOUNCES))
        self.no_mail(msgs)
        self.assertEqual({}, self.bounce_info())
        self.assertIn('processing 1 queued bounces', self.log('bounce'))



class VerpTest(BounceBase):
    def verp_to(self, member):
        mailbox, host = member.split('@')
        return 'test-bounces+%s=%s@%s' % (mailbox, host, HOST)

    def test_verp_bounce_scored_for_addressed_member(self):
        self.add_members(MEMBER, 'other@example.com')
        raw = self.raw(u'This is not a bounce format anyone knows.\n',
                       sender='MAILER-DAEMON@example.com',
                       to=self.verp_to(MEMBER), subject=u'failure')
        msgs = self.bounce(raw)
        self.no_mail(msgs)
        self.assertEqual({MEMBER: (1.0, 3, False)}, self.bounce_info())

    def test_verp_bounce_with_stop_notice_not_scored(self):
        self.add_members(MEMBER)
        # Positive control: the same address without the warning is scored
        # (test_verp_bounce_scored_for_addressed_member); here a delay
        # warning to the VERP address is ignored.
        raw = rewrite(sample_bytes('simple_03.txt'), self.verp_to(MEMBER))
        self.no_mail(self.bounce(raw))
        self.assertEqual({}, self.bounce_info())
        raw = rewrite(sample_bytes('postfix_01.txt'), self.verp_to(MEMBER))
        self.no_mail(self.bounce(raw))
        self.assertEqual({MEMBER: (1.0, 3, False)}, self.bounce_info())



class ThresholdTest(BounceBase):
    def post_bounce(self, member=MEMBER, script='bounces'):
        return self.flow('test', rewrite(sample_bytes('postfix_01.txt'),
                                         BOUNCES, 'xxxxx@local.ie', member),
                         script=script)

    def test_threshold_disables_member(self):
        self.threshold_disables_member('bounces')

    def test_admin_script_is_the_bounces_script(self):
        # scripts/admin is an installed copy of scripts/bounces, kept for
        # the -admin aliases of old installations.
        self.threshold_disables_member('admin')

    def threshold_disables_member(self, script):
        self.configure('test', bounce_score_threshold=1.0)
        self.add_members(MEMBER, 'other@example.com')
        msgs = self.post_bounce(script=script)
        self.assertEqual({MEMBER: BYBOUNCE}, self.delivery_status())
        # One notice to the member (with the re-enable cookie), one to the
        # owner (with the bounce attached).
        self.assertEqual(
            [[MEMBER], [NOTICES]],
            sorted(sorted(m.rcpttos) for m in msgs))
        self.golden_all('disabled', msgs, expect=2)
        # The score, the one notice sent and the cookie are recorded.
        self.assertEqual({MEMBER: (1.0, 2, True)}, self.bounce_info())
        self.assertIn('disabling due to bounce score 1.0 >= 1.0',
                      self.log('bounce'))

    def test_increment_notice_to_owner(self):
        self.configure('test', bounce_score_threshold=2.0,
                       bounce_notify_owner_on_bounce_increment=1)
        self.add_members(MEMBER)
        msgs = self.post_bounce()
        self.assertEqual([[NOTICES]], [m.rcpttos for m in msgs])
        self.golden_all('increment', msgs, expect=1)
        self.assertEqual({MEMBER: (1.0, 3, False)}, self.bounce_info())
        self.assertEqual({}, self.delivery_status())

    def test_no_owner_notice_when_disabled_for_owner_off(self):
        self.configure('test', bounce_score_threshold=1.0,
                       bounce_notify_owner_on_disable=0)
        self.add_members(MEMBER)
        msgs = self.post_bounce()
        self.assertEqual([[MEMBER]], [m.rcpttos for m in msgs])
        self.assertEqual({MEMBER: BYBOUNCE}, self.delivery_status())

    def test_no_notice_below_threshold(self):
        self.add_members(MEMBER)
        self.no_mail(self.post_bounce())
        self.assertEqual({}, self.delivery_status())



class AccumulationTest(BounceBase):
    def post_bounce(self):
        return self.bounce(rewrite(sample_bytes('postfix_01.txt'), BOUNCES,
                                   'xxxxx@local.ie', MEMBER))

    def test_scores_add_up_on_different_days_until_threshold(self):
        self.configure('test', bounce_score_threshold=3.0)
        self.add_members(MEMBER)
        self.no_mail(self.post_bounce())
        self.age_bounce_info('test', MEMBER, 1)
        self.no_mail(self.post_bounce())
        self.assertEqual({MEMBER: (2.0, 3, False)}, self.bounce_info())
        self.age_bounce_info('test', MEMBER, 1)
        msgs = self.post_bounce()
        self.assertEqual(
            [[MEMBER], [NOTICES]], sorted(sorted(m.rcpttos) for m in msgs))
        self.assertEqual({MEMBER: (3.0, 2, True)}, self.bounce_info())
        self.assertEqual({MEMBER: BYBOUNCE}, self.delivery_status())

    def test_stale_bounce_info_is_reset_by_a_new_bounce(self):
        self.add_members(MEMBER)
        self.no_mail(self.post_bounce())
        self.age_bounce_info('test', MEMBER, 1)
        self.no_mail(self.post_bounce())
        self.assertEqual({MEMBER: (2.0, 3, False)}, self.bounce_info())
        self.age_bounce_info('test', MEMBER, 8)
        self.no_mail(self.post_bounce())
        self.assertEqual({MEMBER: (1.0, 3, False)}, self.bounce_info())
        self.assertIn('has stale bounce info, resetting', self.log('bounce'))

    def test_bounces_after_disable_are_residual(self):
        self.configure('test', bounce_score_threshold=1.0)
        self.add_members(MEMBER)
        self.assertEqual(2, len(self.post_bounce()))
        self.age_bounce_info('test', MEMBER, 1)
        self.no_mail(self.post_bounce())
        self.assertIn('residual bounce received', self.log('bounce'))
        self.assertEqual({MEMBER: (1.0, 2, True)}, self.bounce_info())



class ProbeTest(BounceBase):
    def setUp(self):
        super(ProbeTest, self).setUp()
        self.env['MMTEST_VERP_PROBES'] = '1'

    def test_verp_probe(self):
        self.configure('test', bounce_score_threshold=1.0)
        self.add_members(MEMBER)
        # The threshold is reached: instead of disabling, the member gets a
        # probe whose envelope sender carries a token; the score restarts.
        msgs = self.bounce(rewrite(sample_bytes('postfix_01.txt'), BOUNCES,
                                   'xxxxx@local.ie', MEMBER))
        self.assertEqual(1, len(msgs), [m.rcpttos for m in msgs])
        probe = msgs[0]
        self.assertEqual([MEMBER], probe.rcpttos)
        mo = re.match(r'test-bounces\+([0-9a-f]{40})@' + re.escape(HOST) +
                      '$', to_text(probe.mailfrom))
        self.assertTrue(mo, probe.mailfrom)
        self.golden_mail('bounce_probe', probe)
        self.assertEqual({MEMBER: (0.0, 3, False)}, self.bounce_info())
        self.assertEqual({}, self.delivery_status())
        self.assertIn('sending test list probe to: ' + MEMBER,
                      self.log('bounce'))
        # The probe bounces back to its token address: now the member is
        # disabled and gets the usual notices.
        raw = self.raw(u'The probe could not be delivered.\n',
                       sender='MAILER-DAEMON@example.com',
                       to=to_text(probe.mailfrom), subject=u'Returned mail')
        msgs = self.bounce(raw)
        self.assertEqual([[MEMBER], [NOTICES]],
                         sorted(sorted(m.rcpttos) for m in msgs))
        self.golden_all('probe_disabled', msgs, expect=2)
        self.assertEqual({MEMBER: BYBOUNCE}, self.delivery_status())
        self.assertIn('disabling due to probe bounce received',
                      self.log('bounce'))

    def test_probe_bounce_with_unknown_token_is_unrecognized(self):
        self.add_members(MEMBER)
        raw = self.raw(u'Nobody sent a probe with this token.\n',
                       sender='MAILER-DAEMON@example.com',
                       to='test-bounces+%s@%s' % ('0' * 40, HOST),
                       subject=u'Returned mail')
        msgs = self.bounce(raw)
        self.assertEqual([[OWNER]], [m.rcpttos for m in msgs])
        self.assertEqual({}, self.bounce_info())



class CronDisabledTest(BounceBase):
    def disable_by_bounce(self, warnings):
        self.configure('test', bounce_score_threshold=1.0,
                       bounce_you_are_disabled_warnings=warnings)
        self.add_members(MEMBER)
        msgs = self.bounce(rewrite(sample_bytes('postfix_01.txt'), BOUNCES,
                                   'xxxxx@local.ie', MEMBER))
        self.assertEqual([[MEMBER], [NOTICES]],
                         sorted(sorted(m.rcpttos) for m in msgs))
        self.assertEqual({MEMBER: BYBOUNCE}, self.delivery_status())

    def cron(self, *args):
        self.smtp.clear()
        self.assert_ok(self.run_cron('disabled', *args))
        self.drain()
        return list(self.smtp.messages)

    def test_cron_disabled_notifications_and_removal(self):
        self.disable_by_bounce(warnings=2)
        self.assertEqual({MEMBER: (1.0, 1, True)}, self.bounce_info())
        # The first notice went out when the member was disabled; the next
        # one is not due for a week, so a plain run is silent.
        self.no_mail(self.cron())
        self.assertEqual({MEMBER: (1.0, 1, True)}, self.bounce_info())
        # -f ignores the interval: the last notice is sent.
        msgs = self.cron('-f')
        self.assertEqual([[MEMBER]], [m.rcpttos for m in msgs])
        self.golden_all('cron_notice', msgs, expect=1)
        self.assertEqual({MEMBER: (1.0, 0, True)}, self.bounce_info())
        self.assertIn(MEMBER, self.members('test'))
        # No notices left: the member is removed, with a goodbye to the
        # member and a notice to the owner.
        msgs = self.cron('-f')
        self.assertEqual([[MEMBER], [OWNER]],
                         sorted(sorted(m.rcpttos) for m in msgs))
        self.golden_all('cron_removal', msgs, expect=2)
        self.assertEqual([], self.members('test'))
        self.assertEqual({}, self.bounce_info())
        self.assertIn('deleted after exhausting notices',
                      self.log('bounce'))
        self.assertIn('auto-unsubscribed [reason: BYBOUNCE]',
                      self.log('subscribe'))

    def test_cron_disabled_byadmin_needs_option(self):
        self.add_members(MEMBER)
        self.set_delivery_status('test', MEMBER, 'BYADMIN')
        # Not notified by default (control: the -o run below notifies).
        self.no_mail(self.cron('-f'))
        self.assertEqual({}, self.bounce_info())
        msgs = self.cron('-f', '-o')
        self.assertEqual([[MEMBER]], [m.rcpttos for m in msgs])
        self.golden_all('cron_byadmin', msgs, expect=1)
        # cron/disabled made bounce info for it, with one notice used.
        self.assertEqual({MEMBER: (0.0, 2, True)}, self.bounce_info())
        self.assertEqual({MEMBER: BYADMIN}, self.delivery_status())

    def test_cron_disabled_byadmin_removed_after_last_notice(self):
        self.configure('test', bounce_you_are_disabled_warnings=1)
        self.add_members(MEMBER)
        self.set_delivery_status('test', MEMBER, 'BYADMIN')
        self.assertEqual([[MEMBER]],
                         [m.rcpttos for m in self.cron('-f', '-o')])
        self.assertEqual({MEMBER: (0.0, 0, True)}, self.bounce_info())
        msgs = self.cron('-f', '-o')
        self.assertEqual([[MEMBER], [OWNER]],
                         sorted(sorted(m.rcpttos) for m in msgs))
        self.assertEqual([], self.members('test'))

    def test_cron_disabled_sweep_disables_at_lowered_threshold(self):
        self.add_members(MEMBER)
        self.bounce(rewrite(sample_bytes('postfix_01.txt'), BOUNCES,
                            'xxxxx@local.ie', MEMBER))
        self.assertEqual({MEMBER: (1.0, 3, False)}, self.bounce_info())
        self.assertEqual({}, self.delivery_status())
        # The owner lowers the threshold; the sweep catches the member.
        self.configure('test', bounce_score_threshold=1.0)
        msgs = self.cron()
        self.assertEqual([[MEMBER], [NOTICES]],
                         sorted(sorted(m.rcpttos) for m in msgs))
        self.golden_all('cron_sweep', msgs, expect=2)
        self.assertEqual({MEMBER: BYBOUNCE}, self.delivery_status())

    def test_cron_disabled_resets_stale_bounce_info(self):
        self.add_members(MEMBER)
        self.bounce(rewrite(sample_bytes('postfix_01.txt'), BOUNCES,
                            'xxxxx@local.ie', MEMBER))
        self.assertEqual({MEMBER: (1.0, 3, False)}, self.bounce_info())
        # Control: a bounce from 6 days ago (the default is to forget after
        # 7) survives a sweep.
        self.age_bounce_info('test', MEMBER, 6)
        self.no_mail(self.cron())
        self.assertEqual({MEMBER: (1.0, 3, False)}, self.bounce_info())
        self.age_bounce_info('test', MEMBER, 8)
        self.no_mail(self.cron())
        self.assertEqual({}, self.bounce_info())
        self.assertEqual({}, self.delivery_status())

    def test_cron_disabled_who_options(self):
        # Without options only BYBOUNCE members are looked at; -m adds
        # BYUSER, -u UNKNOWN, -o BYADMIN, -a all of them, and -b takes
        # BYBOUNCE out (also when given twice).
        members = {'byuser@example.com': 'BYUSER',
                   'unknown@example.com': 'UNKNOWN',
                   'byadmin@example.com': 'BYADMIN'}
        self.add_members(*sorted(members))
        for addr, status in members.items():
            self.set_delivery_status('test', addr, status)

        def notified(*args):
            return sorted(r for m in self.cron('-f', *args)
                          for r in m.rcpttos)
        self.assertEqual(notified(), [])
        self.assertEqual(notified('-m', '-b', '-b'), ['byuser@example.com'])
        self.assertEqual(notified('--unknown'), ['unknown@example.com'])
        self.assertEqual(notified('-a'), sorted(members))
        self.assertEqual(notified('--notbybounce', '--byadmin'),
                         ['byadmin@example.com'])

    def two_lists_with_a_disabled_member(self):
        self.add_members(MEMBER)
        self.set_delivery_status('test', MEMBER, 'BYUSER')
        self.assertEqual(self.run_bin('newlist', '-q', 'other', OWNER,
                                      'pw').rc, 0)
        self.subscribe('other', 'o@example.com')
        self.set_delivery_status('other', 'o@example.com', 'BYUSER')

    def test_cron_disabled_listname(self):
        self.two_lists_with_a_disabled_member()
        msgs = self.cron('-f', '-m', '-l', 'other')
        self.assertEqual([['o@example.com']], [m.rcpttos for m in msgs])
        # --listname is ignored (see KNOWN-BUGS): every list is processed.
        msgs = self.cron('-f', '-m', '--listname=test')
        self.assertEqual([[MEMBER], ['o@example.com']],
                         sorted(m.rcpttos for m in msgs))

    @unittest.expectedFailure
    def test_cron_disabled_long_listname_option(self):
        # See KNOWN-BUGS: "cron/disabled ignores --listname".
        self.two_lists_with_a_disabled_member()
        msgs = self.cron('-f', '-m', '--listname=test')
        self.assertEqual([[MEMBER]], [m.rcpttos for m in msgs])

    def test_cron_disabled_bybounce_without_bounce_info(self):
        # Logged and left alone.
        self.add_members(MEMBER)
        self.set_delivery_status('test', MEMBER, 'BYBOUNCE')
        self.allow_errors = True
        self.no_mail(self.cron('-f'))
        self.assertIn(u'%s disabled BYBOUNCE lacks bounce info, list: test'
                      % MEMBER, self.log('error'))
        self.assertEqual({MEMBER: BYBOUNCE}, self.delivery_status())

    def test_cron_disabled_member_without_password(self):
        # The notice shows the member's password: for a member without
        # one, getMemberPassword() raises NotAMemberError, and the member
        # is deleted (with the goodbye mail) instead of notified.
        self.add_members(MEMBER)
        self.set_delivery_status('test', MEMBER, 'BYUSER')
        self.remove_member_password('test', MEMBER)
        msgs = self.cron('-f', '-m')
        self.assertEqual([[MEMBER]], [m.rcpttos for m in msgs])
        self.assertNotIn(b'Subject: confirm ', msgs[0].data)
        self.assertIn(b'You have been unsubscribed', msgs[0].data)
        self.assertIn(u'NotAMemberError when sending disabled notice: %s'
                      % MEMBER, self.log('bounce'))
        self.assertEqual([], self.members('test'))

    def test_cron_disabled_usage(self):
        res = self.run_cron('disabled', '-h')
        self.assertEqual((res.rc, res.err), (0, u''))
        self.assertIn(u'Process disabled members', res.out)
        self.allow_errors = True
        for args in (['extra'], ['--bogus']):
            res = self.run_cron('disabled', *args)
            self.assertEqual((res.rc, res.out), (1, u''), args)
            self.assertIn(u'Process disabled members', res.err)
        self.assertTrue(res.err.rstrip().endswith(
            u'option --bogus not recognized'))



class UnrecognizedTest(BounceBase):
    def raw_unrecognized(self):
        return rewrite(sample_bytes(UNRECOGNIZED_SAMPLE), BOUNCES)

    def test_unrecognized_bounce_forwarded(self):
        self.add_members(MEMBER)
        msgs = self.bounce(self.raw_unrecognized())
        self.assertEqual([[OWNER]], [m.rcpttos for m in msgs])
        self.golden_all('unrecognized', msgs, expect=1)
        self.assertEqual({}, self.bounce_info())
        self.assertIn('forwarding unrecognized', self.log('bounce'))

    def test_unrecognized_bounce_discarded_when_not_forwarded(self):
        self.configure('test', bounce_unrecognized_goes_to_list_owner=0)
        self.add_members(MEMBER)
        self.no_mail(self.bounce(self.raw_unrecognized()))
        self.assertIn('discarding unrecognized', self.log('bounce'))
        # Control: with forwarding on, the very same bounce reaches the
        # owner.
        self.configure('test', bounce_unrecognized_goes_to_list_owner=1)
        msgs = self.bounce(self.raw_unrecognized())
        self.assertEqual([[OWNER]], [m.rcpttos for m in msgs])



class ProcessingOffTest(BounceBase):
    def test_bounce_processing_off(self):
        self.configure('test', bounce_processing=0)
        self.add_members(MEMBER)
        raw = rewrite(sample_bytes('postfix_01.txt'), BOUNCES,
                      'xxxxx@local.ie', MEMBER)
        self.no_mail(self.bounce(raw))
        self.assertEqual({}, self.bounce_info())
        # Not even unrecognized bounces are forwarded.
        self.no_mail(self.bounce(rewrite(sample_bytes(UNRECOGNIZED_SAMPLE),
                                         BOUNCES)))
        # Control: switched on, the same bounces are scored and forwarded.
        self.configure('test', bounce_processing=1)
        self.no_mail(self.bounce(raw))
        self.assertEqual({MEMBER: (1.0, 3, False)}, self.bounce_info())
        msgs = self.bounce(rewrite(sample_bytes(UNRECOGNIZED_SAMPLE),
                                   BOUNCES))
        self.assertEqual([[OWNER]], [m.rcpttos for m in msgs])



class LoopTest(BounceBase):
    def test_bounce_from_site_bounces_address_goes_to_site_owner(self):
        self.add_members(MEMBER)
        raw = rewrite(sample_bytes('postfix_01.txt'), BOUNCES,
                      'xxxxx@local.ie', MEMBER)
        raw = re.sub(br'(?im)^From:.*', b'From: mailman-bounces@' +
                     HOST.encode('ascii'), raw, count=1)
        msgs = self.bounce(raw)
        self.assertEqual([['mailman-owner@' + HOST]],
                         [m.rcpttos for m in msgs])
        self.assertEqual({}, self.bounce_info())

    def test_bounce_to_site_list_goes_to_its_owners(self):
        raw = rewrite(sample_bytes('postfix_01.txt'),
                      'mailman-bounces@' + HOST)
        msgs = self.bounce(raw, listname='mailman')
        self.assertEqual(1, len(msgs), [m.rcpttos for m in msgs])
        self.assertEqual('mailman-loop@' + HOST, msgs[0].mailfrom)
