# -*- coding: utf-8 -*-
"""Email commands sent to <list>-request, the join/leave/confirm/owner
addresses and the subscription mail flow (confirmation cookies, Pending).

Mailman has no "maximum number of errors" setting for commands; what limits
a command mail is DEFAULT_MAIL_COMMANDS_MAX_LINES (25 body lines), covered by
test_max_lines.  Pending confirmations that are not purged yet are accepted
after they expired; test_confirm_expired_* pin that (KNOWN-BUGS, entry 'Pending
accepts an expired cookie').
"""
from __future__ import print_function

import time
import unittest

from mmtest.case import MailmanTestCase
from mmtest.compat import to_text
from mmtest.mailflow import HOST, MailFlowMixin
from mmtest.normalize import normalize_message

SENDER = 'new@example.com'
MEMBER = 'member@example.com'
PW = 'memberpw'
OWNER = 'owner@example.com'
# notices about requests
OWNER_REQUESTS = 'test-owner@' + HOST



def request_addr(listname='test'):
    return '%s-request@%s' % (listname, HOST)



class CommandBase(MailFlowMixin, MailmanTestCase):
    def command(self, listname, body, sender=SENDER, subject=u'',
                script='request', **kw):
        """Mail ``body`` to <list>-request, run the queues, return what
        was sent."""
        raw = self.raw(body, sender=sender, to=request_addr(listname),
                       subject=subject, **kw)
        return self.flow(listname, raw, script=script)

    def golden_each(self, scenario, msgs, expect=None):
        """A golden file for every message sent, cmd_<scenario>[_<n>]; the
        messages are put in a stable order first."""
        self.assert_each_delivered_golden('cmd_%s' % scenario, msgs, expect)

    def result_of(self, msgs, rcpt=SENDER):
        """Text of the one results mail sent to rcpt."""
        found = [m for m in self.sent_to(msgs, rcpt)
                 if b'Content-Type: multipart/mixed' in m.data]
        self.assertEqual(len(found), 1, 'results mails for %s: %r' % (
            rcpt, [m.rcpttos for m in msgs]))
        return to_text(found[0].data, 'utf-8', errors='replace')

    def join(self, listname, address=MEMBER, password=PW, sender=None,
             extra=u''):
        """Subscribe address through the real mail flow (subscribe command,
        then the reply to the confirmation)."""
        sender = sender or address
        msgs = self.command(listname, u'subscribe %s%s' % (password, extra),
                            sender=sender)
        cookie = self.confirm_cookie(self.only(msgs, address))
        self.command(listname, u'confirm %s' % cookie, sender=sender)
        self.assertIn(address, self.members(listname))
        return password

    def no_reply(self, msgs):
        self.assertEqual([], [m.rcpttos for m in msgs])



class HelpInfoTest(CommandBase):
    def setUp(self):
        super(HelpInfoTest, self).setUp()
        self.create_list('test', description=u'The test list')

    def test_help(self):
        msgs = self.command('test', u'help')
        self.golden_each('help', msgs, 1)

    def test_help_for_member_has_options_url(self):
        self.join('test')
        msgs = self.command('test', u'help', sender=MEMBER)
        self.assertIn('/options/test/member', self.result_of(msgs, MEMBER))
        self.golden_each('help_member', msgs, 1)

    def test_info(self):
        msgs = self.command('test', u'info')
        self.golden_each('info', msgs, 1)

    def test_info_with_argument_shows_usage(self):
        msgs = self.command('test', u'info now')
        self.golden_each('info_args', msgs, 1)

    def test_lists(self):
        self.create_list('other', description=u'Another list')
        self.create_list('hidden', advertised=0)
        msgs = self.command('test', u'lists')
        text = self.result_of(msgs)
        self.assertIn('Another list', text)
        self.assertNotIn('hidden@', text)
        self.golden_each('lists', msgs, 1)

    def test_lists_with_argument_shows_usage(self):
        msgs = self.command('test', u'lists all')
        self.golden_each('lists_args', msgs, 1)



class WhoTest(CommandBase):
    def setUp(self):
        super(WhoTest, self).setUp()
        # The default is private_roster=1; the tests change it as needed.
        self.create_list('test', private_roster=0)
        self.join('test', 'a@example.com', 'apw')
        # The order inside a section is unspecified (hash order), so every
        # section shown in a golden has at most one visible member.
        self.join('test', 'b@example.com', 'bpw', extra=u' digest')
        self.set_member_option('test', 'b@example.com', 'ConcealSubscription')

    def test_roster_order_is_not_pinned(self):
        for n in range(2, 6):
            self.join('test', 'r%d@example.com' % n, 'pw%d' % n)
        msgs = self.command('test', u'who adminpw')
        text = self.result_of(msgs)
        section = text.split('Non-digest (regular) members:\n')[1].split(
            'Digest members:')[0]
        found = [l.strip() for l in section.splitlines() if l.strip()]
        self.assertEqual(sorted(found), [
            'a@example.com', 'r2@example.com', 'r3@example.com',
            'r4@example.com', 'r5@example.com'])

    def test_public_roster(self):
        msgs = self.command('test', u'who', sender='stranger@example.org')
        text = self.result_of(msgs, 'stranger@example.org')
        self.assertIn('a@example.com', text)
        # concealed
        self.assertNotIn('b@example.com', text)
        self.golden_each('who_public', msgs, 1)

    def test_public_roster_with_admin_password_shows_hidden(self):
        msgs = self.command('test', u'who adminpw')
        self.assertIn('b@example.com', self.result_of(msgs))
        self.golden_each('who_public_admin', msgs, 1)

    def test_public_roster_wrong_password(self):
        msgs = self.command('test', u'who wrongpw')
        self.assertNotIn('a@example.com', self.result_of(msgs))
        self.golden_each('who_public_wrong_password', msgs, 1)

    def test_empty_list(self):
        self.create_list('empty', private_roster=0)
        msgs = self.command('empty', u'who')
        self.golden_each('who_empty', msgs, 1)

    def test_private_roster_needs_password(self):
        self.configure('test', private_roster=1)
        # Positive control: the member's own password works.
        msgs = self.command('test', u'who apw', sender='a@example.com')
        text = self.result_of(msgs, 'a@example.com')
        self.assertIn('a@example.com', text)
        self.assertNotIn('b@example.com', text)
        self.golden_each('who_private_member', msgs, 1)

        msgs = self.command('test', u'who wrongpw', sender='a@example.com')
        self.assertIn('not allowed', self.result_of(msgs, 'a@example.com'))
        self.golden_each('who_private_wrong_password', msgs, 1)

        msgs = self.command('test', u'who', sender='a@example.com')
        self.golden_each('who_private_no_password', msgs, 1)

    def test_private_roster_other_address(self):
        self.configure('test', private_roster=1)
        msgs = self.command('test', u'who apw address=a@example.com',
                            sender='elsewhere@example.org')
        self.assertIn('a@example.com',
                      self.result_of(msgs, 'elsewhere@example.org'))
        self.golden_each('who_private_address', msgs, 1)

    def test_private_roster_non_member_and_admin(self):
        self.configure('test', private_roster=1)
        msgs = self.command('test', u'who apw', sender='stranger@example.org')
        self.assertIn('not allowed',
                      self.result_of(msgs, 'stranger@example.org'))
        # The admin password shows everyone, concealed members included.
        msgs = self.command('test', u'who adminpw',
                            sender='stranger@example.org')
        self.assertIn('b@example.com',
                      self.result_of(msgs, 'stranger@example.org'))
        self.golden_each('who_private_admin', msgs, 1)

    def test_admin_only_roster(self):
        self.configure('test', private_roster=2)
        msgs = self.command('test', u'who adminpw')
        self.assertIn('b@example.com', self.result_of(msgs))
        self.golden_each('who_admin_only', msgs, 1)
        msgs = self.command('test', u'who apw', sender='a@example.com')
        self.assertIn('not allowed', self.result_of(msgs, 'a@example.com'))
        self.golden_each('who_admin_only_member', msgs, 1)
        msgs = self.command('test', u'who')
        self.golden_each('who_admin_only_usage', msgs, 1)



class SubscribeTest(CommandBase):
    def setUp(self):
        super(SubscribeTest, self).setUp()
        self.create_list('test')

    def pending(self, address=SENDER, body=u'subscribe', **kw):
        """Ask to subscribe; return (cookie, confirmation mail)."""
        msgs = self.command('test', body, **kw)
        conf = self.only(msgs, address)
        self.assertEqual(len(msgs), 1)
        self.assertNotIn(address, self.members('test'))
        return self.confirm_cookie(conf), conf

    def test_subscribe_with_confirmation_by_request(self):
        cookie, conf = self.pending(body=u'subscribe %s' % PW)
        self.assert_delivered_golden('cmd_subscribe_confirm_request', conf)
        # Replying keeps the subject; "Re:" in front is fine.
        msgs = self.command('test', u'', subject=u'Re: confirm ' + cookie)
        self.assertEqual(self.members('test'), [SENDER])
        # The welcome message is the only answer (no results mail).
        self.golden_each('subscribe_welcome', msgs, 1)
        # Positive control that the password was taken: it can be read.
        msgs = self.command('test', u'password')
        self.assertIn('Your password is: ' + PW, self.result_of(msgs))

    def test_subscribe_with_confirmation_by_confirm_address(self):
        cookie, conf = self.pending(body=u'subscribe %s' % PW)
        raw = self.raw(u'', sender=SENDER, subject=u'Re: confirm ' + cookie,
                       to='test-confirm+%s@%s' % (cookie, HOST))
        msgs = self.flow('test', raw, script='confirm')
        self.assertEqual(self.members('test'), [SENDER])
        self.golden_each('subscribe_welcome_confirm_address', msgs, 1)

    def test_confirmation_in_body(self):
        cookie, conf = self.pending()
        msgs = self.command('test', u'confirm %s\n' % cookie)
        self.assertEqual(self.members('test'), [SENDER])
        self.assertEqual(len(msgs), 1)
        self.assertIn('Welcome to the "Test" mailing list',
                      to_text(self.only(msgs, SENDER).data))

    def test_subscribe_options(self):
        # digest / nodigest, with and without a password.
        for addr, body in (('d1@example.com', u'subscribe digest'),
                           ('d2@example.com', u'subscribe pw2 digest'),
                           ('r1@example.com', u'subscribe nodigest'),
                           ('r2@example.com', u'subscribe pw4 nodigest')):
            cookie, conf = self.pending(addr, body, sender=addr)
            self.command('test', u'confirm ' + cookie, sender=addr)
        self.assertEqual(self.members('test', 'digest'),
                         ['d1@example.com', 'd2@example.com'])
        self.assertEqual(self.members('test', 'regular'),
                         ['r1@example.com', 'r2@example.com'])

    def test_digest_is_the_list_default(self):
        self.configure('test', digest_is_default=1)
        cookie, conf = self.pending()
        self.command('test', u'confirm ' + cookie)
        self.assertEqual(self.members('test', 'digest'), [SENDER])
        # An explicit nodigest overrides it.
        cookie, conf = self.pending('b@example.com', u'subscribe nodigest',
                                    sender='b@example.com')
        self.command('test', u'confirm ' + cookie, sender='b@example.com')
        self.assertEqual(self.members('test', 'regular'), ['b@example.com'])

    def test_subscribe_other_address(self):
        # The confirmation goes to the address being subscribed, not to the
        # sender of the command.
        msgs = self.command('test', u'subscribe %s address=other@example.com'
                            % PW)
        conf = self.only(msgs, 'other@example.com')
        self.assertEqual(len(msgs), 1)
        self.assert_delivered_golden('cmd_subscribe_address_confirm', conf)
        cookie = self.confirm_cookie(conf)
        msgs = self.command('test', u'confirm ' + cookie,
                            sender='other@example.com')
        self.assertEqual(self.members('test'), ['other@example.com'])
        self.golden_each('subscribe_address_welcome', msgs, 1)

    def test_subscribe_with_real_name(self):
        self.join('test', 'zed@example.com', sender=None,
                  # plain control
                  extra=u'')
        msgs = self.command('test', u'subscribe',
                            sender=u'"Q. Public" <q@example.com>')
        cookie = self.confirm_cookie(self.only(msgs, 'q@example.com'))
        self.command('test', u'confirm ' + cookie,
                     sender=u'"Q. Public" <q@example.com>')
        msgs = self.command('test', u'who adminpw')
        text = self.result_of(msgs)
        self.assertIn('q@example.com (Q. Public)', text)
        self.assertIn('zed@example.com\n', text)

    def test_subscribe_errors(self):
        self.join('test')
        # Already a member.
        msgs = self.command('test', u'subscribe', sender=MEMBER)
        self.assertIn('You are already subscribed', self.result_of(msgs,
                                                                   MEMBER))
        self.golden_each('subscribe_already_member', msgs, 1)
        # Bad digest specifier, too many arguments, not an address.
        msgs = self.command('test', u'subscribe pw maybe',
                            sender='x@example.com')
        self.golden_each('subscribe_bad_digest', msgs, 1)
        msgs = self.command('test', u'subscribe pw digest extra',
                            sender='x@example.com')
        self.golden_each('subscribe_usage', msgs, 1)
        msgs = self.command('test', u'subscribe pw address=nonsense',
                            sender='x@example.com')
        self.assertIn("won't accept", self.result_of(msgs, 'x@example.com'))
        self.golden_each('subscribe_bad_address', msgs, 1)

    def test_subscribe_twice_before_confirming(self):
        # A second request is not refused as "already pending": it sends a
        # second confirmation with another cookie.  Once one of them is
        # confirmed, the other finds the address subscribed.
        first, conf = self.pending()
        second, conf = self.pending()
        self.assertNotEqual(first, second)
        self.command('test', u'confirm ' + first)
        self.assertEqual(self.members('test'), [SENDER])
        msgs = self.command('test', u'confirm ' + second)
        self.assertIn('You are already subscribed', self.result_of(msgs))
        self.golden_each('confirm_already_subscribed', msgs, 1)

    def test_subscribe_banned(self):
        self.configure('test', ban_list=[u'bad@example.com'])
        msgs = self.command('test', u'subscribe', sender='bad@example.com')
        self.assertEqual(self.members('test'), [])
        self.golden_each('subscribe_banned', msgs, 1)

    def test_subscribe_digest_restrictions(self):
        self.configure('test', digestable=0)
        msgs = self.command('test', u'subscribe pw digest')
        self.golden_each('subscribe_no_digests', msgs, 1)
        self.configure('test', digestable=1, nondigestable=0)
        msgs = self.command('test', u'subscribe pw nodigest')
        self.golden_each('subscribe_digest_only', msgs, 1)
        self.assertEqual(self.members('test'), [])

    def test_subscribe_without_confirmation(self):
        self.configure('test', subscribe_policy=0)
        msgs = self.command('test', u'subscribe %s' % PW)
        self.assertEqual(self.members('test'), [SENDER])
        # Welcome message, and the command results.
        self.assertEqual(len(msgs), 2)
        self.assertIn('Subscription request succeeded',
                      self.result_of(msgs, SENDER) +
                      ''.join(to_text(m.data) for m in msgs))
        self.golden_each('subscribe_no_confirmation', msgs, 2)

    def test_subscribe_requires_approval(self):
        # Policy 2: no confirmation, the owner is asked right away.
        self.configure('test', subscribe_policy=2)
        msgs = self.command('test', u'subscribe')
        self.assertEqual(self.members('test'), [])
        self.assertIn('forwarded to the list administrator',
                      self.result_of(msgs))
        owner = self.only(msgs, OWNER_REQUESTS)
        self.assertIn(SENDER, to_text(owner.data))
        self.golden_each('subscribe_approval', msgs, 2)

    def test_subscribe_requires_confirmation_and_approval(self):
        # Policy 3: confirm first, then the owner is asked.
        self.configure('test', subscribe_policy=3)
        cookie, conf = self.pending()
        msgs = self.command('test', u'confirm ' + cookie)
        self.assertEqual(self.members('test'), [])
        self.assertIn('forwarded to the list moderator',
                      self.result_of(msgs))
        owner = self.only(msgs, OWNER_REQUESTS)
        self.assertIn(SENDER, to_text(owner.data))
        self.golden_each('subscribe_confirm_approval', msgs, 2)

    def test_subscribe_confirm_without_welcome(self):
        self.configure('test', send_welcome_msg=0)
        cookie, conf = self.pending()
        msgs = self.command('test', u'confirm ' + cookie)
        self.assertEqual(self.members('test'), [SENDER])
        self.golden_each('subscribe_no_welcome', msgs, 1)

    def test_subscribe_notifies_owner(self):
        self.configure('test', admin_notify_mchanges=1)
        cookie, conf = self.pending(body=u'subscribe %s' % PW)
        msgs = self.command('test', u'confirm ' + cookie)
        self.assertEqual(len(msgs), 2)
        owner = self.only(msgs, OWNER)
        self.assertIn(SENDER, to_text(owner.data))
        self.golden_each('subscribe_owner_notice', msgs, 2)



class JoinLeaveScriptTest(CommandBase):
    def setUp(self):
        super(JoinLeaveScriptTest, self).setUp()
        self.create_list('test')

    def join_and_leave(self, join, leave):
        # The scripts do not look at To:, which the goldens quote; the
        # same mail is fed to every script pair.
        # Any mail to <list>-join asks to join, whatever it says.
        raw = self.raw(u'please let me in\n', sender=SENDER,
                       to='test-join@' + HOST, subject=u'hi')
        msgs = self.flow('test', raw, script=join)
        conf = self.only(msgs, SENDER)
        self.golden_each('join_script', msgs, 1)
        self.command('test', u'confirm ' + self.confirm_cookie(conf))
        self.assertEqual(self.members('test'), [SENDER])
        # And <list>-leave asks to leave, with a confirmation again.
        raw = self.raw(u'bye\n', sender=SENDER, to='test-leave@' + HOST,
                       subject=u'bye')
        msgs = self.flow('test', raw, script=leave)
        conf = self.only(msgs, SENDER)
        self.assertEqual(self.members('test'), [SENDER])
        self.golden_each('leave_script', msgs, 1)
        msgs = self.command('test', u'confirm ' + self.confirm_cookie(conf))
        self.assertEqual(self.members('test'), [])
        self.golden_each('leave_script_goodbye', msgs, 1)

    def test_join_and_leave_scripts(self):
        self.join_and_leave('join', 'leave')

    def test_subscribe_and_unsubscribe_scripts(self):
        # scripts/subscribe and scripts/unsubscribe are installed copies
        # of join and leave (the -subscribe and -unsubscribe aliases):
        # the very same mail comes out of them.
        self.join_and_leave('subscribe', 'unsubscribe')

    def test_leave_script_by_non_member(self):
        for script in ('leave', 'unsubscribe'):
            raw = self.raw(u'bye\n', sender=SENDER,
                           to='test-leave@' + HOST, subject=u'bye')
            msgs = self.flow('test', raw, script=script)
            self.golden_each('leave_script_non_member', msgs, 1)

    def test_scripts_with_unknown_list(self):
        for script in ('join', 'leave', 'owner', 'request', 'confirm',
                       'subscribe', 'unsubscribe', 'bounces', 'admin'):
            res = self.post('nosuch', self.raw(u'x\n'), script=script)
            self.assertNotEqual(res.rc, 0, script)
            self.assertIn('not found', res.err)
        # the scripts log to var/logs/error
        self.allow_errors = True
        for script in ('join', 'subscribe', 'unsubscribe', 'admin'):
            res = self.run_script(script)
            self.assertNotEqual(res.rc, 0, script)
            self.assertIn('no listname', res.err)



class UnsubscribeTest(CommandBase):
    def setUp(self):
        super(UnsubscribeTest, self).setUp()
        self.create_list('test')
        self.join('test')
        self.join('test', 'other@example.com', 'otherpw')

    def test_unsubscribe_with_confirmation(self):
        msgs = self.command('test', u'unsubscribe', sender=MEMBER)
        conf = self.only(msgs, MEMBER)
        # no results mail beside it
        self.assertEqual(len(msgs), 1)
        self.assertIn(MEMBER, self.members('test'))
        self.assert_delivered_golden('cmd_unsubscribe_confirm', conf)
        msgs = self.command('test', u'confirm ' + self.confirm_cookie(conf),
                            sender=MEMBER)
        self.assertNotIn(MEMBER, self.members('test'))
        self.golden_each('unsubscribe_goodbye', msgs, 1)

    def test_unsubscribe_twice_pending(self):
        # Unlike subscribe, a second unsubscribe request is not refused: it
        # sends a second confirmation with a new cookie.
        first = self.command('test', u'unsubscribe', sender=MEMBER)
        second = self.command('test', u'unsubscribe', sender=MEMBER)
        self.assertNotEqual(self.confirm_cookie(self.only(first, MEMBER)),
                            self.confirm_cookie(self.only(second, MEMBER)))

    def test_unsubscribe_with_password(self):
        msgs = self.command('test', u'unsubscribe ' + PW, sender=MEMBER)
        self.assertNotIn(MEMBER, self.members('test'))
        self.assertIn('Unsubscription request succeeded',
                      self.result_of(msgs, MEMBER))
        # and goodbye
        self.golden_each('unsubscribe_password', msgs, 2)

    def test_unsubscribe_wrong_password(self):
        msgs = self.command('test', u'unsubscribe nope', sender=MEMBER)
        self.assertIn(MEMBER, self.members('test'))
        self.golden_each('unsubscribe_wrong_password', msgs, 1)

    def test_remove_and_leave_are_unsubscribe(self):
        msgs = self.command('test', u'remove ' + PW, sender=MEMBER)
        self.assertNotIn(MEMBER, self.members('test'))
        self.assertIn('Unsubscription request succeeded',
                      self.result_of(msgs, MEMBER))
        msgs = self.command('test', u'leave otherpw',
                            sender='other@example.com')
        self.assertEqual(self.members('test'), [])
        self.assertIn('Unsubscription request succeeded',
                      self.result_of(msgs, 'other@example.com'))

    def test_unsubscribe_other_address(self):
        msgs = self.command('test', u'unsubscribe otherpw '
                            u'address=other@example.com',
                            sender='elsewhere@example.org')
        self.assertEqual(self.members('test'), [MEMBER])
        self.assertIn('Unsubscription request succeeded',
                      self.result_of(msgs, 'elsewhere@example.org'))

    def test_unsubscribe_non_member(self):
        msgs = self.command('test', u'unsubscribe', sender=SENDER)
        self.golden_each('unsubscribe_non_member', msgs, 1)

    def test_unsubscribe_usage(self):
        msgs = self.command('test', u'unsubscribe pw extra', sender=MEMBER)
        self.assertIn(MEMBER, self.members('test'))
        self.golden_each('unsubscribe_usage', msgs, 1)

    def test_unsubscribe_needs_approval(self):
        self.configure('test', unsubscribe_policy=1)
        msgs = self.command('test', u'unsubscribe ' + PW, sender=MEMBER)
        self.assertIn(MEMBER, self.members('test'))
        owner = self.only(msgs, OWNER_REQUESTS)
        self.assertIn(MEMBER, to_text(owner.data))
        self.golden_each('unsubscribe_approval', msgs, 2)

    def test_unsubscribe_without_goodbye(self):
        self.configure('test', send_goodbye_msg=0)
        msgs = self.command('test', u'unsubscribe', sender=MEMBER)
        msgs = self.command('test', u'confirm ' + self.confirm_cookie(
            self.only(msgs, MEMBER)), sender=MEMBER)
        self.assertNotIn(MEMBER, self.members('test'))
        self.golden_each('unsubscribe_no_goodbye', msgs, 1)



class PasswordTest(CommandBase):
    def setUp(self):
        super(PasswordTest, self).setUp()
        self.create_list('test')
        self.join('test')

    def test_get_password(self):
        msgs = self.command('test', u'password', sender=MEMBER)
        self.assertIn('Your password is: ' + PW, self.result_of(msgs, MEMBER))
        self.golden_each('password_get', msgs, 1)

    def test_get_password_other_address(self):
        # The answer goes to the subscribed address, not to the sender.
        msgs = self.command('test', u'password address=' + MEMBER,
                            sender='elsewhere@example.org')
        self.assertEqual([m.rcpttos for m in msgs], [[MEMBER]])
        self.assertIn('Your password is: ' + PW, self.result_of(msgs, MEMBER))
        self.golden_each('password_get_address', msgs, 1)

    def test_get_password_non_member(self):
        msgs = self.command('test', u'password', sender=SENDER)
        self.golden_each('password_non_member', msgs, 1)
        msgs = self.command('test', u'password address=nobody@example.com',
                            sender=SENDER)
        self.assertIn('not a member', self.result_of(
            msgs, 'nobody@example.com'))

    def test_change_password(self):
        msgs = self.command('test', u'password %s newpw' % PW, sender=MEMBER)
        self.golden_each('password_change', msgs, 1)
        msgs = self.command('test', u'password', sender=MEMBER)
        self.assertIn('Your password is: newpw', self.result_of(msgs, MEMBER))

    def test_change_password_other_address(self):
        msgs = self.command('test', u'password %s newpw address=%s' %
                            (PW, MEMBER), sender='elsewhere@example.org')
        self.assertEqual([m.rcpttos for m in msgs], [[MEMBER]])
        self.assertIn('Password successfully changed',
                      self.result_of(msgs, MEMBER))
        msgs = self.command('test', u'password', sender=MEMBER)
        self.assertIn('Your password is: newpw', self.result_of(msgs, MEMBER))

    def test_change_password_wrong_old_password(self):
        msgs = self.command('test', u'password nope newpw', sender=MEMBER)
        self.golden_each('password_wrong_old', msgs, 1)
        msgs = self.command('test', u'password nope newpw address=' + MEMBER,
                            sender='elsewhere@example.org')
        self.assertIn('did not give the correct old password',
                      self.result_of(msgs, MEMBER))
        # Unchanged.
        msgs = self.command('test', u'password', sender=MEMBER)
        self.assertIn('Your password is: ' + PW, self.result_of(msgs, MEMBER))

    def test_change_password_non_member(self):
        msgs = self.command('test', u'password a b', sender=SENDER)
        self.assertIn('not a member', self.result_of(msgs))
        msgs = self.command('test', u'password a b address=x@example.com',
                            sender=SENDER)
        self.assertIn('not a member', self.result_of(msgs, 'x@example.com'))

    def test_admin_password_changes_a_member_password(self):
        msgs = self.command('test', u'password adminpw newpw', sender=MEMBER)
        self.assertIn('Password successfully changed',
                      self.result_of(msgs, MEMBER))



class SetTest(CommandBase):
    def setUp(self):
        super(SetTest, self).setUp()
        self.create_list('test')
        self.join('test')

    def set(self, body, **kw):
        kw.setdefault('sender', MEMBER)
        return self.command('test', body, **kw)

    def test_set_show(self):
        msgs = self.set(u'set show')
        self.assertIn('ack off', self.result_of(msgs, MEMBER))
        self.golden_each('set_show', msgs, 1)

    def test_set_show_other_address(self):
        msgs = self.set(u'set show address=' + MEMBER,
                        sender='elsewhere@example.org')
        self.assertEqual([m.rcpttos for m in msgs], [[MEMBER]])
        self.golden_each('set_show_address', msgs, 1)

    def test_set_show_non_member(self):
        msgs = self.set(u'set show', sender=SENDER)
        self.golden_each('set_show_non_member', msgs, 1)

    def test_set_every_option_off_and_on(self):
        msgs = self.set(u'\n'.join([
            u'set authenticate ' + PW,
            u'set ack on', u'set digest plain', u'set delivery off',
            u'set myposts off', u'set hide on', u'set duplicates off',
            u'set reminders off', u'set show']))
        # Everything is stored, digest membership included.
        self.assertEqual(self.members('test', 'digest'), [MEMBER])
        self.golden_each('set_options_changed', msgs, 1)
        msgs = self.set(u'\n'.join([
            u'set authenticate ' + PW,
            u'set ack off', u'set digest mime', u'set delivery on',
            u'set myposts on', u'set hide off', u'set duplicates on',
            u'set reminders on', u'set show']))
        self.golden_each('set_options_restored', msgs, 1)
        msgs = self.set(u'set authenticate %s\nset digest off\nset show' % PW)
        self.assertEqual(self.members('test', 'regular'), [MEMBER])
        self.golden_each('set_digest_off', msgs, 1)

    def test_set_delivery_status_is_shown_with_reason(self):
        self.set(u'set authenticate %s\nset delivery off' % PW)
        msgs = self.set(u'set show')
        self.assertIn('delivery off (by you on', self.result_of(msgs, MEMBER))

    def test_set_authenticate_other_address_and_admin_password(self):
        msgs = self.set(u'set authenticate %s address=%s\nset ack on\n'
                        u'set show address=%s' % (PW, MEMBER, MEMBER),
                        sender='elsewhere@example.org')
        # set show address= sends the answer to the member.
        self.assertIn('ack on', self.result_of(msgs, MEMBER))
        # The list admin password works for any member.
        msgs = self.set(u'set authenticate adminpw\nset ack off\nset show')
        self.assertIn('ack off', self.result_of(msgs, MEMBER))

    def test_set_authentication_errors(self):
        msgs = self.set(u'set authenticate nope')
        self.golden_each('set_wrong_password', msgs, 1)
        msgs = self.set(u'set authenticate x', sender=SENDER)
        self.golden_each('set_authenticate_non_member', msgs, 1)
        msgs = self.set(u'set authenticate')
        self.golden_each('set_authenticate_usage', msgs, 1)
        # Without authenticating nothing can be changed.
        msgs = self.set(u'set ack on')
        self.golden_each('set_not_authenticated', msgs, 1)
        msgs = self.set(u'set digest mime')
        self.assertIn('Not authenticated', self.result_of(msgs, MEMBER))
        # The options are unchanged after all that.
        msgs = self.set(u'set show')
        self.assertIn('ack off', self.result_of(msgs, MEMBER))

    def test_set_bad_arguments(self):
        for n, body in enumerate([
                u'set ack maybe', u'set digest sometimes', u'set delivery',
                u'set hide on off', u'set reminders sometimes',
                u'set myposts 1', u'set duplicates x']):
            msgs = self.set(u'set authenticate %s\n%s' % (PW, body))
            self.assertIn('Usage:', self.result_of(msgs, MEMBER), body)
            if n == 0:
                self.golden_each('set_bad_argument', msgs, 1)

    def test_set_help_and_unknown(self):
        msgs = self.set(u'set help')
        self.golden_each('set_help', msgs, 1)
        msgs = self.set(u'set')
        self.assertIn('set show', self.result_of(msgs, MEMBER))
        msgs = self.set(u'set colour blue')
        self.assertIn('Bad set command', self.result_of(msgs, MEMBER))
        self.golden_each('set_unknown', msgs, 1)
        msgs = self.set(u'set show a b')
        self.assertIn('Usage:', self.result_of(msgs, MEMBER))



class MiscCommandTest(CommandBase):
    def setUp(self):
        super(MiscCommandTest, self).setUp()
        self.create_list('test')

    def test_echo(self):
        msgs = self.command('test', u'echo hello   big  world')
        self.assertIn('echo hello big world', self.result_of(msgs))
        self.golden_each('echo', msgs, 1)

    def test_end_stop_ignore_rest(self):
        for word in (u'end', u'stop'):
            msgs = self.command('test', u'echo one\n%s\necho two' % word)
            text = self.result_of(msgs)
            self.assertIn('echo one', text)
            self.assertNotIn('echo two\n', text.split('- Unprocessed')[0])
            if word == u'end':
                self.golden_each('end', msgs, 1)
        # A signature after "end" is not an error.
        msgs = self.command('test', u'help\nend\n-- \nJohn Doe\n')
        self.assertIn('Help for Test', self.result_of(msgs))

    def test_commands_in_subject(self):
        msgs = self.command('test', u'', subject=u'echo from subject')
        self.assertIn('echo from subject', self.result_of(msgs))
        self.golden_each('subject_echo', msgs, 1)
        # A prefix like "Re:" in front of the command, and a command with
        # a leading word before it, are found by the retries.
        msgs = self.command('test', u'', subject=u'Re: echo reply')
        self.assertIn('echo reply', self.result_of(msgs))
        msgs = self.command('test', u'', subject=u'Fwd: echo fwd')
        self.assertIn('echo fwd', self.result_of(msgs))
        # Subject first, then the body.
        msgs = self.command('test', u'echo body', subject=u'echo subject')
        self.assertIn('echo subject', self.result_of(msgs))

    def test_subject_that_is_not_a_command(self):
        msgs = self.command('test', u'info', subject=u'Hello there')
        self.assertIn('List name:    Test', self.result_of(msgs))

    def test_unknown_command_is_discarded_silently(self):
        # Positive control: a known command is answered.
        msgs = self.command('test', u'echo x')
        self.assertEqual(len(msgs), 1)
        msgs = self.command('test', u'frobnicate now')
        self.no_reply(msgs)
        self.assertIn('No command, message discarded',
                      self.log('vette'))

    def test_unknown_command_after_a_good_one_is_unprocessed(self):
        # "lists" does not stop processing, the unknown line does (and is
        # not listed itself, only what follows it).
        msgs = self.command('test', u'lists\nfrobnicate now\necho never')
        text = self.result_of(msgs)
        self.assertIn('- Unprocessed:\n    echo never', text)
        self.assertIn('Public mailing lists', text)
        self.golden_each('unknown_unprocessed', msgs, 1)

    def test_empty_message_is_discarded(self):
        self.no_reply(self.command('test', u''))
        self.assertIn('No command, message discarded', self.log('vette'))

    def test_silent_command_gets_a_hint(self):
        # A command that prints nothing leaves the response empty.
        self.join('test')
        msgs = self.command('test', u'set authenticate ' + PW,
                            sender=MEMBER)
        self.assertIn('No commands were found', self.result_of(msgs, MEMBER))
        self.golden_each('no_commands', msgs, 1)

    def test_max_lines(self):
        self.join('test')
        # "set authenticate" prints nothing and does not stop, so 30 of
        # them show how many lines are looked at: 25, the rest is ignored.
        body = u'\n'.join([u'set authenticate %s' % PW] * 30)
        msgs = self.command('test', body, sender=MEMBER)
        text = self.result_of(msgs, MEMBER)
        self.assertEqual(text.count(u'- Ignored:\n'), 1)
        ignored = text.split(u'- Ignored:\n')[1].split(u'\n- Done')[0]
        self.assertEqual(len(ignored.splitlines()), 5)
        self.golden_each('max_lines', msgs, 1)

    def test_bulk_precedence_is_discarded(self):
        msgs = self.command('test', u'echo x',
                            headers=[u'Precedence: bulk'])
        self.no_reply(msgs)
        self.assertIn('Precedence: bulk message discarded',
                      self.log('vette'))
        # ... unless the sender insists with X-Ack: yes.
        msgs = self.command('test', u'echo x',
                            headers=[u'Precedence: bulk', u'X-Ack: yes'])
        self.assertEqual(len(msgs), 1)

    def test_autorespond_requests(self):
        self.configure('test', autorespond_requests=1,
                       autoresponse_request_text=u'Out of office.\n')
        msgs = self.command('test', u'help')
        # Only the canned answer; the command is not run.
        self.assertEqual(len(msgs), 1)
        self.assertNotIn('Help for', to_text(msgs[0].data))
        self.golden_each('autorespond_only', msgs, 1)
        self.configure('test', autorespond_requests=2)
        msgs = self.command('test', u'echo both')
        self.assertEqual(len(msgs), 2)
        self.golden_each('autorespond_and_run', msgs, 2)

    def test_non_text_plain_parts(self):
        ctype, body = self.multipart('mixed', [
            u'Content-Type: text/plain; charset=us-ascii\n\necho first\n',
            u'Content-Type: application/octet-stream\n'
            u'Content-Transfer-Encoding: base64\n\nAAECAw==\n'])
        msgs = self.command('test', body, ctype=ctype)
        text = self.result_of(msgs)
        self.assertIn('Ignoring non-text/plain MIME parts', text)
        self.assertIn('echo first', text)
        self.golden_each('multipart', msgs, 1)
        # HTML only: nothing to run, so nothing is answered.
        msgs = self.command('test', u'<p>help</p>\n',
                            ctype=u'text/html; charset=us-ascii')
        self.no_reply(msgs)
        self.assertIn('No command, message discarded', self.log('vette'))



class ConfirmTest(CommandBase):
    def setUp(self):
        super(ConfirmTest, self).setUp()
        self.create_list('test')

    def ask(self, address=SENDER, env_life=None):
        if env_life:
            self.env['MMTEST_PENDING_REQUEST_LIFE'] = env_life
        try:
            msgs = self.command('test', u'subscribe', sender=address)
        finally:
            self.env.pop('MMTEST_PENDING_REQUEST_LIFE', None)
        return self.confirm_cookie(self.only(msgs, address))

    def test_reused_token(self):
        cookie = self.ask()
        self.command('test', u'confirm ' + cookie)
        self.assertEqual(self.members('test'), [SENDER])
        # The cookie is consumed by the first use.
        msgs = self.command('test', u'confirm ' + cookie)
        self.assertIn('Invalid confirmation string', self.result_of(msgs))
        self.golden_each('confirm_reused', msgs, 1)

    def test_garbage_and_usage(self):
        msgs = self.command('test', u'confirm %s' % ('0' * 40))
        self.assertIn('Invalid confirmation string', self.result_of(msgs))
        msgs = self.command('test', u'confirm')
        self.golden_each('confirm_usage', msgs, 1)
        msgs = self.command('test', u'confirm a b')
        self.assertIn('Usage:', self.result_of(msgs))

    def test_confirm_address_with_bad_cookie(self):
        raw = self.raw(u'', to='test-confirm+%s@%s' % ('1' * 40, HOST))
        msgs = self.flow('test', raw, script='confirm')
        self.assertIn('Invalid confirmation string',
                      self.result_of(msgs, 'a@example.com'))
        # An address that does not carry a cookie is dropped, quietly.
        raw = self.raw(u'', to='test-confirm@' + HOST)
        self.no_reply(self.flow('test', raw, script='confirm'))
        self.assertIn('No command, message discarded', self.log('vette'))

    def test_expired_and_purged_token(self):
        # Pending requests are only purged when pending.pck is written, so
        # make the first one expire, then create another.
        cookie = self.ask('a@example.com', env_life='1')
        time.sleep(2.2)
        self.ask('b@example.com', env_life='1')
        msgs = self.command('test', u'confirm ' + cookie,
                            sender='a@example.com')
        self.assertNotIn('a@example.com', self.members('test'))
        self.assertIn('Invalid confirmation string', self.result_of(
            msgs, 'a@example.com'))
        self.golden_each('confirm_expired', msgs, 1)

    def test_expired_token_that_is_not_purged_yet_still_works(self):
        # Pins today's behaviour; the correct one is in the next test.
        cookie = self.ask(env_life='1')
        time.sleep(2.2)
        self.command('test', u'confirm ' + cookie)
        self.assertEqual(self.members('test'), [SENDER])

    # Bug: Pending accepts an expired cookie (KNOWN-BUGS, entry 'Pending
    # accepts an expired cookie').
    @unittest.expectedFailure
    def test_expired_token_that_is_not_purged_yet_is_refused(self):
        cookie = self.ask(env_life='1')
        time.sleep(2.2)
        self.command('test', u'confirm ' + cookie)
        self.assertEqual(self.members('test'), [])



class OwnerScriptTest(CommandBase):
    def test_owner_script_forwards_to_owners_and_moderators(self):
        self.create_list('test', moderator=[u'mod@example.com'])
        raw = self.raw(u'Please help me.\n', sender=SENDER,
                       to='test-owner@' + HOST, subject=u'A question')
        msgs = self.flow('test', raw, script='owner')
        self.assertEqual(len(msgs), 1)
        self.assertEqual(sorted(msgs[0].rcpttos),
                         ['mod@example.com', OWNER])
        self.assertIn(b'Please help me.', msgs[0].data)
        self.golden_each('owner', msgs, 1)

    def test_owner_script_from_non_ascii_sender(self):
        self.create_list('test')
        raw = self.raw(u'Grüße\n',
                       sender=u'=?utf-8?q?Zo=C3=AB?= <z@example.com>',
                       to='test-owner@' + HOST, subject=u'Frage',
                       headers=[u'Content-Type: text/plain; charset=utf-8',
                                u'Content-Transfer-Encoding: 8bit'])
        msgs = self.flow('test', raw, script='owner')
        self.assertEqual(self.sent_to(msgs, OWNER), msgs)
        self.golden_each('owner_non_ascii', msgs, 1)



class NonAsciiCommandTest(CommandBase):
    def test_latin1_body_in_german_list(self):
        self.create_list('de', language='de')
        raw = self.make_message(sender=SENDER, to=request_addr('de'),
                                subject='', body=u'echo Grüße aus München\n',
                                charset='iso-8859-1')
        msgs = self.flow('de', raw, script='request')
        self.assertIn(u'echo Gr\xfc\xdfe aus M\xfcnchen',
                      normalize_message(msgs[0].data))
        self.golden_each('nonascii_latin1_de', msgs, 1)

    def test_utf8_body_is_converted_to_the_list_charset(self):
        self.create_list('de', language='de')
        raw = self.make_message(sender=SENDER, to=request_addr('de'),
                                subject='', body=u'echo Grüße €\n',
                                charset='utf-8')
        msgs = self.flow('de', raw, script='request')
        # The euro sign has no place in iso-8859-1: replaced.
        self.golden_each('nonascii_utf8_de', msgs, 1)

    def test_iso2022jp_body_in_japanese_list(self):
        self.create_list('ja', language='ja')
        raw = self.make_message(sender=SENDER, to=request_addr('ja'),
                                subject='', body=u'echo 日本語\n',
                                charset='iso-2022-jp')
        msgs = self.flow('ja', raw, script='request')
        self.assertIn(b'\x1b$BF|K\\8l\x1b(B', msgs[0].data)
        self.golden_each('nonascii_jis_ja', msgs, 1)

    def test_help_and_info_in_translated_lists(self):
        self.create_list('de', language='de', description=u'Gr\xfc\xdfe')
        msgs = self.command('de', u'info')
        self.golden_each('nonascii_info_de', msgs, 1)
        self.create_list('ja', language='ja')
        msgs = self.command('ja', u'help')
        self.assertIn(b'charset="iso-2022-jp"', msgs[0].data)
        self.assertIn(b'\x1b$B', msgs[0].data)
        self.golden_each('nonascii_help_ja', msgs, 1)

    def test_non_ascii_real_name_in_who(self):
        self.create_list('de', language='de', private_roster=0)
        sender = u'=?iso-8859-1?q?M=FCller?= <m@example.com>'
        msgs = self.command('de', u'subscribe', sender=sender)
        cookie = self.confirm_cookie(self.only(msgs, 'm@example.com'))
        self.command('de', u'confirm ' + cookie, sender=sender)
        msgs = self.command('de', u'who')
        self.assertIn(u'm@example.com (M\xfcller)',
                      normalize_message(msgs[0].data))
        self.golden_each('nonascii_who_de', msgs, 1)
