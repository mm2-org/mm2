# -*- coding: utf-8 -*-
"""Handlers/SMTPDirect.py: SMTP authentication and STARTTLS, connection
reuse, recipient chunking, VERP and the per-recipient headers of
personalized delivery, and Handlers/AvoidDuplicates.py.

Settings that tests/mmtest/cfg/mm_cfg.py has no hook of its own for are
passed as a Python literal in MMTEST_SETTINGS.  A failed SMTP login is a
"low level" error for SMTPDirect: nothing is delivered and every recipient
is retried later, so the message stays in the retry queue (not due for an
hour; ``drain(ignore=('retry',))``).
"""
from __future__ import print_function

import base64
import shutil
import tempfile
import unittest

from mmtest.compat import to_text
from mmtest.mailflow import HOST
from mmtest.tlscert import make_cert

from e2e.test_delivery_failures import A, B, C, DeliveryBase

BOUNCES = 'test-bounces@' + HOST



def header(captured, name):
    """The values of the header ``name`` of a captured message."""
    head = to_text(captured.data, 'latin-1').split(u'\n\n', 1)[0]
    return [l.split(u':', 1)[1].strip() for l in head.split(u'\n')
            if l.lower().startswith(name.lower() + u':')]



class SettingsMixin(object):
    def settings(self, **values):
        self.env['MMTEST_SETTINGS'] = repr(values)



class SMTPAuthTest(SettingsMixin, DeliveryBase):
    members = (A,)

    def setUp(self):
        super(SMTPAuthTest, self).setUp()
        self.settings(SMTP_AUTH=1, SMTP_USER='mm', SMTP_PASSWD='secret')

    def deliver(self):
        self.post_member()
        self.drain(ignore=('retry',))

    def assert_retried(self, *log_lines, **kw):
        """Nothing delivered, everybody waits in the retry queue, and the
        smtp-failure log has these lines (and, unless low_level=False,
        the "low level" error of bulkdeliver())."""
        self.assertEqual([], self.delivered())
        self.assertEqual([A], self.recips('retry'))
        log = self.log('smtp-failure')
        for line in log_lines:
            self.assertIn(line, log)
        if kw.get('low_level', True):
            self.assertIn('Low level smtp error: ', log)

    def test_auth_plain(self):
        self.smtp.require_auth('mm', 'secret')
        self.deliver()
        self.assertEqual([[A]], self.envelopes())
        # smtplib prefers PLAIN to LOGIN.
        self.assertEqual([('PLAIN', 'mm', 'secret')], self.smtp.auths)
        self.assertEqual(self.queue_all('retry'), [])
        self.assertEqual(self.log('smtp-failure'), u'')

    def test_auth_login(self):
        self.smtp.require_auth('mm', 'secret', mechanisms=('LOGIN',))
        self.deliver()
        self.assertEqual([[A]], self.envelopes())
        self.assertEqual([('LOGIN', 'mm', 'secret')], self.smtp.auths)

    def test_auth_without_tls_ignores_smtp_use_tls_off(self):
        # SMTP_USE_TLS without SMTP_AUTH does nothing: no STARTTLS is
        # tried, and a server that offers none is fine.
        self.settings(SMTP_USE_TLS=1)
        self.deliver()
        self.assertEqual([[A]], self.envelopes())
        self.assertEqual([], self.smtp.auths)

    def assert_lost(self, *log_lines):
        """Nothing delivered, retried, bounced or shunted, and the
        smtp-failure log has these lines."""
        self.assertEqual([], self.delivered())
        self.assert_queues_empty('retry', 'shunt', 'out', 'bounces')
        log = self.log('smtp-failure')
        for line in log_lines:
            self.assertIn(line, log)

    def test_wrong_password(self):
        # SMTPAuthenticationError is an SMTPResponseException, which
        # bulkdeliver() takes for the server refusing the message: with a
        # 5xx code the recipients are not retried, so the post is lost.
        # See KNOWN-BUGS: "A refused SMTP login loses the post".
        self.smtp.require_auth('mm', 'other')
        self.deliver()
        self.assert_lost(
            "SMTP AUTH error: (535, 'authentication failed')",
            'SMTP session failure: 535, authentication failed, msgid: '
            '<mmtest-0001@example.com>')
        self.assertEqual([], self.smtp.auths)
        # The smtp log even counts it as a completed delivery.
        self.assertIn('smtp to test for 1 recips, completed in',
                      self.log('smtp'))

    @unittest.expectedFailure
    def test_wrong_password_is_retried(self):
        # See KNOWN-BUGS: "A refused SMTP login loses the post".
        self.smtp.require_auth('mm', 'other')
        self.deliver()
        self.assertEqual([A], self.recips('retry'))

    def test_temporary_login_failure_is_retried(self):
        self.smtp.require_auth('mm', 'secret')
        self.smtp.refuse_helo(421)
        self.deliver()
        self.assert_retried("SMTP HELO error: (421, 'greeting refused by "
                            "rule')",
                            'SMTP session failure: 421, greeting refused '
                            'by rule', low_level=False)

    def test_server_without_auth(self):
        self.smtp.require_auth('mm', 'secret', mechanisms=())
        self.deliver()
        self.assert_retried(
            'SMTP - no suitable authentication method found: '
            'SMTP AUTH extension not supported by server.')

    def test_no_common_mechanism(self):
        self.smtp.require_auth('mm', 'secret', mechanisms=('GSSAPI',))
        self.deliver()
        self.assert_retried(
            'SMTP - no suitable authentication method found: '
            'No suitable authentication method found.')

    def test_greeting_refused(self):
        # login() greets first; with EHLO and HELO refused that is an
        # SMTPHeloError, another SMTPResponseException: lost like a
        # refused login.
        self.smtp.require_auth('mm', 'secret')
        self.smtp.refuse_helo(554)
        self.deliver()
        self.assert_lost("SMTP HELO error: (554, 'greeting refused by "
                         "rule')",
                         'SMTP session failure: 554, greeting refused by '
                         'rule')

    def tls_cert(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        cert = make_cert(d)
        if cert is None:
            self.skipTest('openssl is not available')
        return cert

    def test_starttls(self):
        self.settings(SMTP_AUTH=1, SMTP_USE_TLS=1, SMTP_USER='mm',
                      SMTP_PASSWD='secret')
        self.smtp.require_auth('mm', 'secret')
        self.smtp.offer_starttls(*self.tls_cert())
        self.deliver()
        self.assertEqual([[A]], self.envelopes())
        self.assertEqual([('PLAIN', 'mm', 'secret')], self.smtp.auths)

    def assert_shunted_by_name_error(self):
        # See KNOWN-BUGS: "SMTPDirect shunts the post when STARTTLS
        # fails".
        self.allow_errors = True
        self.allow_shunt = True
        self.assertEqual([], self.delivered())
        self.assertEqual(1, len(self.queue('shunt')))
        self.assertEqual(self.queue_all('retry'), [])
        self.assertIn("NameError: global name 'SMTPException' is not "
                      "defined", self.log('error'))
        # The chunk that failed is kept for bin/unshunt.
        self.assertEqual("[['%s']]" % A,
                         self.metadata('shunt', 'undelivered'))

    def test_starttls_not_offered(self):
        self.settings(SMTP_AUTH=1, SMTP_USE_TLS=1, SMTP_USER='mm',
                      SMTP_PASSWD='secret')
        self.smtp.require_auth('mm', 'secret')
        self.deliver()
        self.assert_shunted_by_name_error()
        self.assertEqual([], self.smtp.auths)

    def test_unshunt_delivers_the_undelivered_chunks(self):
        # Once the site fixes its settings, bin/unshunt puts the post back
        # and SMTPDirect delivers the chunks kept in 'undelivered'.
        self.settings(SMTP_AUTH=1, SMTP_USE_TLS=1, SMTP_USER='mm',
                      SMTP_PASSWD='secret')
        self.smtp.require_auth('mm', 'secret')
        self.deliver()
        self.assert_shunted_by_name_error()
        self.settings(SMTP_AUTH=1, SMTP_USER='mm', SMTP_PASSWD='secret')
        self.assert_ok(self.run_bin('unshunt'))
        self.drain()
        self.assertEqual([[A]], self.envelopes())
        self.assertEqual([], self.queue_all('shunt'))

    @unittest.expectedFailure
    def test_starttls_not_offered_is_retried(self):
        self.settings(SMTP_AUTH=1, SMTP_USE_TLS=1, SMTP_USER='mm',
                      SMTP_PASSWD='secret')
        self.smtp.require_auth('mm', 'secret')
        self.allow_errors = self.allow_shunt = True
        self.deliver()
        self.assertEqual([A], self.recips('retry'))
        self.assertIn('SMTP TLS error: STARTTLS extension not supported '
                      'by server.', self.log('smtp-failure'))

    def test_ehlo_refused_after_starttls(self):
        # smtplib's ehlo() does not raise on a refusal; login() then finds
        # no AUTH extension (the features were reset by STARTTLS).
        self.settings(SMTP_AUTH=1, SMTP_USE_TLS=1, SMTP_USER='mm',
                      SMTP_PASSWD='secret')
        self.smtp.require_auth('mm', 'secret')
        self.smtp.offer_starttls(*self.tls_cert(), ehlo_code=554)
        self.deliver()
        self.assert_retried(
            'SMTP - no suitable authentication method found: '
            'SMTP AUTH extension not supported by server.')

    def test_connection_dropped_after_starttls(self):
        self.settings(SMTP_AUTH=1, SMTP_USE_TLS=1, SMTP_USER='mm',
                      SMTP_PASSWD='secret')
        self.smtp.require_auth('mm', 'secret')
        self.smtp.offer_starttls(*self.tls_cert(), ehlo_code='drop')
        self.deliver()
        self.assert_shunted_by_name_error()



class ConnectionReuseTest(SettingsMixin, DeliveryBase):
    # Three .com members: one bucket of chunkify().
    members = (A, B, C)

    def deliver(self):
        self.post_member()
        self.drain()
        return self.delivered()

    def test_one_connection_for_all_chunks_by_default(self):
        self.settings(SMTP_MAX_RCPTS=1)
        msgs = self.deliver()
        self.assertEqual([[A], [B], [C]], self.envelopes(msgs))
        self.assertEqual(1, self.smtp.connections)

    def test_new_connection_after_max_sessions(self):
        self.settings(SMTP_MAX_RCPTS=1, SMTP_MAX_SESSIONS_PER_CONNECTION=2)
        msgs = self.deliver()
        self.assertEqual([[A], [B], [C]], self.envelopes(msgs))
        self.assertEqual(2, self.smtp.connections)

    def test_one_session_per_connection(self):
        self.settings(SMTP_MAX_RCPTS=1, SMTP_MAX_SESSIONS_PER_CONNECTION=1)
        self.deliver()
        self.assertEqual(3, self.smtp.connections)

    def test_chunks_split_inside_a_bucket(self):
        self.settings(SMTP_MAX_RCPTS=2)
        msgs = self.deliver()
        self.assertEqual([2, 1], sorted((len(m.rcpttos) for m in msgs),
                                        reverse=True))

    def test_no_chunking(self):
        # SMTP_MAX_RCPTS = 0: all recipients in one transaction, also
        # across top level domains that chunkify() would separate.
        self.subscribe('test', 'd@example.org', 'e@example.de')
        self.settings(SMTP_MAX_RCPTS=0)
        msgs = self.deliver()
        self.assertEqual(1, len(msgs))
        self.assertEqual(sorted([A, B, C, 'd@example.org', 'e@example.de']),
                         sorted(msgs[0].rcpttos))



class VerpTest(SettingsMixin, DeliveryBase):
    members = (A, 'u.ser@sub.example.org')

    def deliver(self):
        self.post_member()
        self.drain()
        return self.delivered()

    def test_verp_every_post(self):
        self.settings(VERP_DELIVERY_INTERVAL=1)
        msgs = self.deliver()
        senders = sorted((m.mailfrom, m.rcpttos) for m in msgs)
        self.assertEqual([
            ('test-bounces+a=example.com@' + HOST, [A]),
            ('test-bounces+u.ser=sub.example.org@' + HOST,
             ['u.ser@sub.example.org'])], senders)

    def test_verp_every_second_post(self):
        # AfterDelivery bumps post_id before ToOutgoing looks at it, so
        # the first post (post_id 1, 2 when ToOutgoing runs) is VERPed,
        # the second is not, the third is.
        self.settings(VERP_DELIVERY_INTERVAL=2)
        verped = []
        for i in range(3):
            msgs = self.deliver()
            self.assertEqual(2, len(msgs))
            verped.append([m.mailfrom != BOUNCES for m in msgs])
        self.assertEqual([[True, True], [False, False], [True, True]],
                         verped)

    def test_verp_format(self):
        self.settings(VERP_DELIVERY_INTERVAL=1,
                      VERP_FORMAT='%(bounces)s-%(mailbox)s-at-%(host)s')
        msgs = self.deliver()
        self.assertIn('test-bounces-a-at-example.com@' + HOST,
                      [m.mailfrom for m in msgs])

    def test_unqualified_recipient_is_skipped(self):
        self.add_raw_member('test', 'nodomain')
        self.settings(VERP_DELIVERY_INTERVAL=1)
        msgs = self.deliver()
        self.assertEqual([[A], ['u.ser@sub.example.org']],
                         self.envelopes(msgs))
        self.assertIn('Skipping VERP delivery to unqual recip: nodomain',
                      self.log('smtp'))

    def test_personalized_deliveries_are_verped(self):
        self.configure('test', personalize=1)
        self.settings(VERP_PERSONALIZED_DELIVERIES=1)
        msgs = self.deliver()
        self.assertEqual(sorted(['test-bounces+a=example.com@' + HOST,
                                 'test-bounces+u.ser=sub.example.org@' +
                                 HOST]),
                         sorted(m.mailfrom for m in msgs))

    def test_personalized_deliveries_are_not_verped_by_default(self):
        self.configure('test', personalize=1)
        msgs = self.deliver()
        self.assertEqual([BOUNCES, BOUNCES], [m.mailfrom for m in msgs])



class PersonalizedHeadersTest(SettingsMixin, DeliveryBase):
    members = (A, B)

    def test_rcpt_base64_header(self):
        self.configure('test', personalize=1)
        self.settings(RCPT_BASE64_HEADER_NAME='X-Mailman-R-Data')
        self.post_member()
        self.drain()
        for rcpt in (A, B):
            msg = self.only(self.delivered(), rcpt)
            self.assertEqual(
                [to_text(base64.b64encode(rcpt.encode('ascii')))],
                header(msg, 'X-Mailman-R-Data'))

    def test_no_rcpt_base64_header_by_default(self):
        self.configure('test', personalize=1)
        self.post_member()
        self.drain()
        msg = self.only(self.delivered(), A)
        self.assertEqual([], header(msg, 'X-Mailman-R-Data'))

    def test_explicit_recipient_gets_copy_header(self):
        # b is addressed in Cc: and wants duplicates: with
        # personalization its list copy is flagged X-Mailman-Copy: yes.
        self.configure('test', personalize=1)
        self.set_member_option('test', B, 'DontReceiveDuplicates', 0)
        self.smtp.clear()
        self.assert_ok(self.post('test', self.make_message(
            sender=A, to='test@' + HOST, headers={'Cc': B})))
        self.drain()
        self.assertEqual(['yes'], header(self.only(self.delivered(), B),
                                              'X-Mailman-Copy'))
        self.assertEqual([], header(self.only(self.delivered(), A),
                                         'X-Mailman-Copy'))



class AvoidDuplicatesTest(DeliveryBase):
    """New members do not want duplicates (DEFAULT_NEW_MEMBER_OPTIONS);
    the posts come from a non-member the list accepts."""
    members = (A, B, C)

    def setUp(self):
        super(AvoidDuplicatesTest, self).setUp()
        self.configure('test', generic_nonmember_action=0)

    def deliver(self, **headers):
        self.smtp.clear()
        self.assert_ok(self.post('test', self.make_message(
            sender='x@example.net', to=headers.pop('To', 'test@' + HOST),
            headers=headers)))
        self.drain()
        msgs = self.delivered()
        self.assertEqual(1, len(msgs))
        return msgs[0]

    def test_no_duplicates_for_cc_member(self):
        # b does not want duplicates and is in Cc:, so the list leaves b
        # out, and drop_cc (on by default) takes b out of Cc: too.
        msg = self.deliver(Cc='%s, other@example.net' % B)
        self.assertEqual(sorted([A, C]), sorted(msg.rcpttos))
        self.assertEqual(['other@example.net'], header(msg, 'Cc'))

    def test_last_cc_removed(self):
        msg = self.deliver(Cc=B)
        self.assertEqual(sorted([A, C]), sorted(msg.rcpttos))
        self.assertEqual([], header(msg, 'Cc'))

    def test_cc_kept_without_drop_cc(self):
        self.configure('test', drop_cc=0)
        msg = self.deliver(Cc='%s, other@example.net' % B)
        self.assertEqual(sorted([A, C]), sorted(msg.rcpttos))
        self.assertEqual(['%s, other@example.net' % B],
                         header(msg, 'Cc'))

    def test_member_in_to_wanting_duplicates(self):
        self.set_member_option('test', B, 'DontReceiveDuplicates', 0)
        msg = self.deliver(To='test@%s, %s' % (HOST, B))
        self.assertEqual(sorted([A, B, C]), sorted(msg.rcpttos))

    def test_resent_headers_and_case_count(self):
        msg = self.deliver(**{'Resent-To': B.upper(), 'Resent-Cc': C})
        self.assertEqual([A], msg.rcpttos)

    def test_group_syntax_without_addresses(self):
        # An empty group gives an empty address, which is skipped; nobody
        # else is addressed, so everybody gets the post.
        msg = self.deliver(To='undisclosed-recipients:;',
                           Cc='test@' + HOST)
        self.assertEqual(sorted([A, B, C]), sorted(msg.rcpttos))
