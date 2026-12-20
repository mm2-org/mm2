# -*- coding: utf-8 -*-
"""The other administrative CGIs: admindb (Mailman/Cgi/admindb.py with
Mailman/ListAdmin.py), edithtml, create, rmlist and private.

Pages come from scripts/driver through mmtest.cgirun and are compared with
tests/golden/cgi/other_<scenario>.txt; mail the actions send is compared
with tests/golden/mail/cgi_other_<scenario>[_<n>].txt.

Held posts and subscription requests are made the way a site makes them:
mail from a non-member to the list, and a subscription by mail to a list
that needs approval (policy 2).  An unsubscription request comes from the
options CGI of a list with unsubscribe_policy 1.  The pages are then used as
a browser does (``AdminBase.post_form`` posts back the pairs of the parsed
form).  What happened is read from the files: var/data/heldmsg-*.pck, the
request database (bin/dumpdb on request.pck), var/spam, the members, the
list configuration and the mail sent.

Order.  admindb sorts senders and addresses itself, so a page with several
of them is recorded as it is.  The identifiers of requests are counted from
1 in the order the requests were made.  "Received" times are masked.
"""
from __future__ import print_function

import glob
import hashlib
import io
import os
import re
import shutil
import tempfile
import time
import unittest

from mmtest import env
from mmtest.compat import PY2, to_text
from mmtest.mailflow import HOST

if PY2:
    from urllib import quote_plus
else:
    from urllib.parse import quote_plus

from mmtest.admin import ADMIN_PW, AdminBase, edit

MEMBER = 'member@example.com'
STRANGER = 'stranger@example.org'
OTHER_STRANGER = 'other@example.net'
NEWBIE = 'newbie@example.com'



class AdminDBBase(AdminBase):
    """A list with its held posts and requests, and the admindb page."""

    def make_list(self, name='test', **attrs):
        attrs.setdefault('subscribe_policy', 2)
        attrs.setdefault('unsubscribe_policy', 1)
        cookies = super(AdminDBBase, self).make_list(name, **attrs)
        self.subscribe(name, MEMBER)
        return cookies

    def hold_post(self, sender=STRANGER, subject=u'Held post',
                  body=u'Hello list', listname='test', charset=None, **kw):
        """Mail a post of a non-member (in ``charset`` when that is given);
        returns what was sent (the notices about the held post, which are
        then forgotten)."""
        to = '%s@%s' % (listname, HOST)
        if charset:
            raw = self.make_message(sender=sender, to=to, subject=subject,
                                    body=body, charset=charset, **kw)
        else:
            raw = self.raw(body, sender=sender, to=to, subject=subject, **kw)
        msgs = self.flow(listname, raw)
        self.smtp.clear()
        return msgs

    def request_subscription(self, address=NEWBIE, listname='test',
                             password=u'newpw'):
        raw = self.raw(u'subscribe ' + password, sender=address,
                       to='%s-request@%s' % (listname, HOST), subject=u'')
        msgs = self.flow(listname, raw, script='request')
        self.smtp.clear()
        return msgs

    def request_unsubscription(self, address=MEMBER, listname='test'):
        res = self.request('options', '%s/%s' % (listname, address),
                           method='POST',
                           params=[('login-unsub', 'Unsubscribe')])
        self.assertEqual(res.status, 200)
        msgs = self.sent()
        self.smtp.clear()
        return msgs

    def assert_text(self, needle, res):
        # (assertIn would print the whole page on a failure.)
        self.assertTrue(needle in res.text, '%r is not on the page' % needle)

    def assert_login_page(self, res):
        forms = res.forms()
        self.assertEqual(len(forms), 1)
        self.assertIn('adminpw', forms[0]['fields'])

    def assert_no_text(self, needle, res):
        self.assertTrue(needle not in res.text,
                        '%r is on the page' % needle)

    def held_files(self, listname='test'):
        pat = os.path.join(env.VAR, 'data', 'heldmsg-%s-*.pck' % listname)
        return [os.path.basename(f) for f in sorted(glob.glob(pat))]

    def requests(self, listname='test'):
        """The request database as bin/dumpdb prints it."""
        path = os.path.join(env.VAR, 'lists', listname, 'request.pck')
        res = self.run_bin('dumpdb', path)
        self.assert_ok(res)
        return res.out

    def admindb(self, cookies, query=None, listname='test'):
        return self.request('admindb', listname, cookies=cookies,
                            extra_env={'QUERY_STRING': query or ''})

    def send_form(self, page, changes, cookies, query='', extra=()):
        """Post the form of an admindb page, edited by ``changes``, to the
        action it names (with the query string of the page)."""
        form = self.form(page)
        m = re.search(r'admindb/([^?]*)(?:\?(.*))?$', form['action'])
        self.assertTrue(m, form['action'])
        pairs = edit(form['pairs'], changes) + list(extra)
        return self.request('admindb', m.group(1), method='POST',
                            params=pairs, cookies=cookies,
                            extra_env={'QUERY_STRING': query})



class PagesTest(AdminDBBase):
    def test_empty_page(self):
        cookies = self.make_list()
        res = self.admindb(cookies)
        self.assertEqual(res.status, 200)
        self.assert_text('There are no pending requests.', res)
        self.assert_page_golden('other_admindb_empty', res)

    def test_admindb_summary_and_details(self):
        cookies = self.make_list()
        self.hold_post(subject=u'Let me in', body=u'First post')
        self.hold_post(subject=u'Second try', body=u'Second post')
        self.hold_post(sender=OTHER_STRANGER, subject=u'Elsewhere',
                       body=u'From another sender')
        self.request_subscription()
        self.request_unsubscription()
        self.assertEqual(len(self.held_files()), 3)
        res = self.admindb(cookies)
        self.assertEqual(res.status, 200)
        self.assert_page_golden('other_admindb_summary', res)
        for query, name in [
                ('sender=' + STRANGER, 'sender'),
                ('msgid=2', 'message'),
                ('details=all', 'all'),
                ('details=instructions', 'instructions')]:
            res = self.admindb(cookies, query)
            self.assertEqual(res.status, 200, query)
            self.assert_page_golden('other_admindb_' + name, res)



class PostActionsTest(AdminDBBase):
    def details_page(self, cookies):
        return self.admindb(cookies, 'details=all')

    def test_admindb_approve_reject_discard_defer(self):
        cookies = self.make_list()
        for subject in (u'Approve me', u'Reject me', u'Discard me',
                        u'Defer me'):
            self.hold_post(subject=subject, body=subject + u' please')
        self.assertEqual(len(self.held_files()), 4)
        page = self.details_page(cookies)
        self.assertEqual(page.status, 200)
        # Action values: 0 defer, 1 approve, 2 reject, 3 discard.
        res = self.send_form(page, {
            '1': '1', '2': '2', '3': '3', '4': '0',
            'comment-2': u'Not on topic'}, cookies)
        self.assertEqual(res.status, 200)
        self.assert_text('Database Updated...', res)
        self.assert_page_golden('other_admindb_posts_done', res)
        # Only the deferred message is still held.
        self.assertEqual(self.held_files(), ['heldmsg-test-4.pck'])
        self.assertEqual(self.requests().count('heldmsg-test-'), 1)
        msgs = self.sent()
        self.assertEqual(len(msgs), 2, [m.rcpttos for m in msgs])
        copy = self.only(msgs, MEMBER)
        self.assertIn(b'Subject: [Test] Approve me', copy.data)
        self.assertIn(b'X-Mailman-Approved-At: ', copy.data)
        refusal = self.only(msgs, STRANGER)
        self.assertIn(b'Not on topic', refusal.data)
        self.assert_delivered_golden('cgi_other_post_approved', copy)
        self.assert_delivered_golden('cgi_other_post_rejected', refusal)
        log = self.log('vette')
        self.assertIn('held message approved', log)
        self.assertIn('test: Refused posting', log)
        self.assertIn('Subject: Reject me', log)
        self.assertIn('Reason: Not on topic', log)
        self.assertIn('test: Discarded posting', log)
        self.assertIn('Subject: Discard me', log)
        # The deferred message is shown again and can still be decided.
        res = self.admindb(cookies)
        self.assert_text('Defer me', res)
        self.assert_no_text('Discard me', res)
        res = self.send_form(res, {'senderaction-stranger%40example.org':
                                   '3'}, cookies)
        self.assertEqual(self.held_files(), [])
        self.assertEqual(self.sent(), [])

    def test_admindb_post_held_by_python2(self):
        # A post that Mailman 2.1.39 held under Python 2
        # (tests/fixtures/py2: the requests database and the pickled
        # message object) is shown after the upgrade and, approved,
        # delivered with its 8-bit text.
        cookies = self.make_list()
        fixtures = os.path.join(env.SRC, 'tests', 'fixtures', 'py2')
        shutil.copy(os.path.join(fixtures, 'request-held.pck'),
                    os.path.join(env.VAR, 'lists', 'test', 'request.pck'))
        shutil.copy(os.path.join(fixtures, 'heldmsg-test-1.pck'),
                    os.path.join(env.VAR, 'data'))
        page = self.details_page(cookies)
        self.assertEqual(page.status, 200)
        self.assert_text('stranger@example.org', page)
        self.assert_text('an die Moderation', page)
        self.assert_text('Held by Python 2.', page)
        res = self.send_form(page, {'1': '1'}, cookies)
        self.assertEqual(res.status, 200)
        self.assert_text('Database Updated...', res)
        self.assertEqual(self.held_files(), [])
        data = self.only(self.sent(), MEMBER).data
        self.assertIn(b'Message-ID: <py2-held@example.org>', data)
        self.assertIn(b'X-Mailman-Approved-At: ', data)
        self.assertIn(b'Held by Python 2.', data)
        # As it came, or as the footer's charset conversion encodes it.
        self.assertTrue(b'8-bit: \xe9\xe8' in data
                        or b'8-bit: =E9=E8' in data, data)

    def test_admindb_preserve_and_forward(self):
        cookies = self.make_list()
        self.hold_post(subject=u'Approve me', body=u'Approved text')
        self.hold_post(subject=u'Discard me', body=u'Discarded text')
        self.hold_post(subject=u'Reject me', body=u'Rejected text')
        page = self.details_page(cookies)
        res = self.send_form(page, {
            '1': '1', 'forward-1': 'on',
            'forward-addr-1': u'forward@example.com',
            '2': '3', 'preserve-2': 'on', 'forward-2': 'on',
            'forward-addr-2': u'forward@example.com',
            '3': '2', 'preserve-3': 'on', 'comment-3': u'No thanks'},
            cookies)
        self.assert_text('Database Updated...', res)
        self.assertEqual(self.held_files(), [])
        spam = sorted(os.listdir(os.path.join(env.VAR, 'spam')))
        self.assertEqual(spam, ['spam-test-2.msg', 'spam-test-3.msg'])
        with io.open(os.path.join(env.VAR, 'spam', spam[0]), 'rb') as f:
            self.assertIn(b'Discarded text', f.read())
        with io.open(os.path.join(env.VAR, 'spam', spam[1]), 'rb') as f:
            self.assertIn(b'Rejected text', f.read())
        msgs = self.sent()
        self.assertEqual(len(msgs), 4, [m.rcpttos for m in msgs])
        self.only(msgs, MEMBER)
        self.only(msgs, STRANGER)
        forwards = self.sent_to(msgs, 'forward@example.com')
        self.assertEqual(len(forwards), 2)
        subjects = sorted(re.findall(b'^Subject: .*$', f.data, re.M)[0]
                          for f in forwards)
        self.assertEqual(subjects, [b'Subject: Forward of moderated message'
                                    ] * 2)
        self.assertEqual(sorted(b'Approved text' in f.data
                                for f in forwards), [False, True])
        approved = [f for f in forwards if b'Approved text' in f.data][0]
        discarded = [f for f in forwards if b'Discarded text' in f.data][0]
        self.assert_delivered_golden('cgi_other_post_forwarded_approved',
                                     approved)
        self.assert_delivered_golden('cgi_other_post_forwarded_discarded',
                                     discarded)



def sender_field(prefix, sender):
    """Name of a sender-wide field of the summary page."""
    return prefix + '-' + quote_plus(sender)



class SenderActionsTest(AdminDBBase):
    def summary(self, cookies):
        res = self.admindb(cookies)
        self.assertEqual(res.status, 200)
        return res

    def test_sender_accept_reject_discard(self):
        cookies = self.make_list()
        for sender, action in ((STRANGER, '1'), (OTHER_STRANGER, '2'),
                               ('third@example.org', '3')):
            for n in (1, 2):
                self.hold_post(sender=sender, subject=u'Post %d' % n,
                               body=u'Text %d of %s' % (n, sender))
        self.assertEqual(len(self.held_files()), 6)
        res = self.send_form(self.summary(cookies), {
            sender_field('senderaction', STRANGER): '1',
            sender_field('senderaction', OTHER_STRANGER): '2',
            sender_field('senderaction', 'third@example.org'): '3'},
            cookies)
        self.assert_text('Database Updated...', res)
        self.assert_text('There are no pending requests.', res)
        self.assertEqual(self.held_files(), [])
        msgs = self.sent()
        # Two list copies, two refusals, and nothing else.
        self.assertEqual(sorted(m.rcpttos[0] for m in msgs),
                         [MEMBER, MEMBER, OTHER_STRANGER, OTHER_STRANGER])
        copies = self.sent_to(msgs, MEMBER)
        self.assertEqual(sorted(re.findall(b'^Subject: (.*)$', m.data,
                                           re.M)[0] for m in copies),
                         [b'[Test] Post 1', b'[Test] Post 2'])
        for m in self.sent_to(msgs, OTHER_STRANGER):
            self.assertIn(b'Non-members are not allowed to post messages '
                          b'to this list.', m.data)
        self.assert_each_delivered_golden(
            'cgi_other_sender_rejected', self.sent_to(msgs, OTHER_STRANGER),
            2)
        self.assertEqual(self.log('vette').count('Discarded posting'), 2)

    def test_sender_defer_and_discard_all_defers(self):
        cookies = self.make_list()
        self.hold_post(sender=STRANGER, subject=u'One')
        self.hold_post(sender=OTHER_STRANGER, subject=u'Two')
        # Defer is the default: nothing changes.
        res = self.send_form(self.summary(cookies), {}, cookies)
        self.assert_text('Database Updated...', res)
        self.assertEqual(len(self.held_files()), 2)
        self.assertEqual(self.sent(), [])
        # "Discard all messages marked Defer" turns them into discards ...
        res = self.send_form(self.summary(cookies),
                             {'discardalldefersp': '0'}, cookies)
        self.assert_text('There are no pending requests.', res)
        self.assertEqual(self.held_files(), [])
        self.assertEqual(self.log('vette').count('Discarded posting'), 2)
        self.assertEqual(self.sent(), [])

    def test_sender_discard_all_defers_keeps_other_decisions(self):
        cookies = self.make_list()
        self.hold_post(sender=STRANGER, subject=u'One')
        self.hold_post(sender=OTHER_STRANGER, subject=u'Two')
        self.send_form(self.summary(cookies), {
            'discardalldefersp': '0',
            sender_field('senderaction', STRANGER): '1'}, cookies)
        self.assertEqual(self.held_files(), [])
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[MEMBER]])
        self.assertIn(b'Subject: [Test] One', msgs[0].data)

    def test_sender_preserve_and_forward(self):
        cookies = self.make_list()
        self.hold_post(subject=u'Keep me', body=u'Preserved text')
        self.hold_post(subject=u'Send me', body=u'Forwarded text')
        self.send_form(self.summary(cookies), {
            sender_field('senderaction', STRANGER): '3',
            sender_field('senderpreserve', STRANGER): '1',
            sender_field('senderforward', STRANGER): '1',
            sender_field('senderforwardto', STRANGER):
            u'forward@example.com'}, cookies)
        self.assertEqual(self.held_files(), [])
        self.assertEqual(sorted(os.listdir(os.path.join(env.VAR, 'spam'))),
                         ['spam-test-1.msg', 'spam-test-2.msg'])
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs],
                         [['forward@example.com']] * 2)
        self.assertEqual(sorted(b'Preserved text' in m.data or
                                b'Forwarded text' in m.data
                                for m in msgs), [True, True])

    def test_admindb_ban_and_add_to_nonmember_filters(self):
        cookies = self.make_list()
        senders = [('accept@example.org', '6', 'accept_these_nonmembers'),
                   ('hold@example.org', '7', 'hold_these_nonmembers'),
                   ('reject@example.org', '2', 'reject_these_nonmembers'),
                   ('discard@example.org', '3', 'discard_these_nonmembers')]
        for sender, which, attr in senders:
            self.hold_post(sender=sender, subject=u'From ' + sender)
        banned = 'banned@example.org'
        self.hold_post(sender=banned)
        changes = {sender_field('senderbanp', banned): '1'}
        for sender, which, attr in senders:
            changes[sender_field('senderfilterp', sender)] = '1'
            changes[sender_field('senderfilter', sender)] = which
        res = self.send_form(self.summary(cookies), changes, cookies)
        self.assert_text('Database Updated...', res)
        # Nothing was decided about the messages themselves.
        self.assertEqual(len(self.held_files()), 5)
        config = self.list_config('test')
        for sender, which, attr in senders:
            self.assertEqual(config[attr], [sender], attr)
        self.assertEqual(config['ban_list'], [banned])
        self.assertEqual(config['accept_these_nonmembers'],
                         ['accept@example.org'])
        # The senders of the filters no longer get the checkboxes, and a
        # banned sender is not offered the ban again.
        res = self.summary(cookies)
        self.assert_no_text('senderfilterp-hold%40example.org', res)
        self.assert_no_text('senderbanp-banned%40example.org', res)
        self.assert_text('senderfilterp-banned%40example.org', res)
        # Positive control: the filters work (accepted, rejected and
        # discarded senders are dealt with without holding).
        self.sent()
        msgs = []
        for sender in ('accept', 'discard', 'reject'):
            msgs += self.post_nonmember(sender + '@example.org', sender)
        # The copy to the member, the refusal and the owner's notice of the
        # discarded message (forward_auto_discards).
        self.assertEqual(sorted(m.rcpttos[0] for m in msgs),
                         [MEMBER, 'reject@example.org',
                          'test-owner@' + HOST])
        self.assertIn(b'Subject: [Test] accept', self.only(msgs, MEMBER).data)
        self.assertIn(b'Auto-discard notification',
                      self.only(msgs, 'test-owner@' + HOST).data)
        self.assertEqual(len(self.held_files()), 5)
        # A banned address cannot subscribe by mail.
        self.smtp.clear()
        raw = self.raw(u'subscribe', sender=banned,
                       to='test-request@' + HOST, subject=u'')
        msgs = self.flow('test', raw, script='request')
        self.assertEqual(self.members('test'), [MEMBER])
        self.assertIn(b'banned', self.only(msgs, banned).data.lower())
        self.assertEqual(self.requests().count('newbie'), 0)

    def post_nonmember(self, sender, subject):
        raw = self.raw(u'Text', sender=sender, to='test@' + HOST,
                       subject=subject)
        return self.flow('test', raw)

    def filters(self):
        config = self.list_config('test')
        return dict((attr, config[attr + '_these_nonmembers'])
                    for attr in ('accept', 'hold', 'reject', 'discard'))

    def test_sender_filter_with_invalid_choice(self):
        # A crafted filter value is ignored, as the code says ("bogus
        # form"); the checkbox without the choice is the next test.
        cookies = self.make_list()
        self.hold_post(sender=STRANGER)
        res = self.send_form(self.summary(cookies), {
            sender_field('senderfilterp', STRANGER): '1',
            sender_field('senderfilter', STRANGER): '4'}, cookies)
        self.assertEqual(res.status, 200)
        self.assert_text('Database Updated...', res)
        self.assertEqual(self.filters(), dict(
            (a, []) for a in ('accept', 'hold', 'reject', 'discard')))
        self.assertEqual(len(self.held_files()), 1)
        # Positive control: the same form with a valid choice is applied.
        self.send_form(self.summary(cookies), {
            sender_field('senderfilterp', STRANGER): '1',
            sender_field('senderfilter', STRANGER): '7'}, cookies)
        self.assertEqual(self.filters()['hold'], [STRANGER])

    def test_sender_filter_without_choice_crashes(self):
        # int(None): the "except ValueError" around it does not catch the
        # TypeError (KNOWN-BUGS, entry 'Admindb sender filter without a
        # choice crashes').  No browser sends this: one radio button is
        # always selected.
        cookies = self.make_list()
        self.hold_post(sender=STRANGER)
        self.allow_errors = True
        res = self.send_form(self.summary(cookies), {
            sender_field('senderfilterp', STRANGER): '1',
            sender_field('senderfilter', STRANGER): None}, cookies)
        self.assert_text('Bug in Mailman version', res)
        self.assertIn('TypeError', self.log('error'))
        self.assertEqual(self.filters()['discard'], [])

    @unittest.expectedFailure
    def test_sender_filter_without_choice_is_ignored(self):
        # See KNOWN-BUGS, entry 'Admindb sender filter without a choice
        # crashes'.
        self.allow_errors = True
        cookies = self.make_list()
        self.hold_post(sender=STRANGER)
        res = self.send_form(self.summary(cookies), {
            sender_field('senderfilterp', STRANGER): '1',
            sender_field('senderfilter', STRANGER): None}, cookies)
        self.assert_no_text('Bug in Mailman version', res)

    def test_sender_clear_moderation_flag(self):
        cookies = self.make_list()
        self.set_member_option('test', MEMBER, 'Moderate')
        self.hold_post(sender=MEMBER, subject=u'Moderated member')
        page = self.summary(cookies)
        self.assert_text(sender_field('senderclearmodp', MEMBER), page)
        self.assert_no_text(sender_field('senderfilterp', MEMBER), page)
        self.assert_page_golden('other_admindb_moderated_member', page)
        self.send_form(page, {
            sender_field('senderclearmodp', MEMBER): '1'}, cookies)
        self.assertNotIn('Moderate', self.member_info(
            'test', MEMBER)['options'].split(','))
        # The post is still held; the page now says the sender is a
        # member (no moderation flag any more).
        self.assertEqual(len(self.held_files()), 1)
        page = self.summary(cookies)
        self.assert_text('The sender is now a member of this list', page)
        self.assert_no_text(sender_field('senderclearmodp', MEMBER), page)
        # Approving it now delivers it.
        self.send_form(page, {sender_field('senderaction', MEMBER): '1'},
                       cookies)
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[MEMBER]])
        self.assertIn(b'Subject: [Test] Moderated member', msgs[0].data)



class RequestActionsTest(AdminDBBase):
    """Subscription and unsubscription requests."""

    def setUp(self):
        super(RequestActionsTest, self).setUp()
        self.cookies = self.make_list()

    def decide(self, value, request_id=1, **changes):
        """Submit the summary page with ``value`` for a request (by
        default the first of the list)."""
        page = self.admindb(self.cookies)
        changes[str(request_id)] = value
        return self.send_form(page, changes, self.cookies)

    def test_subscription_request_notices(self):
        msgs = self.request_subscription_msgs()
        self.assertEqual(len(msgs), 2, [m.rcpttos for m in msgs])
        self.assert_delivered_golden('cgi_other_subscription_held_user',
                                     self.only(msgs, NEWBIE))
        self.assert_delivered_golden('cgi_other_subscription_held_owner',
                                     self.only(msgs, 'test-owner@' + HOST))
        self.assertEqual(self.members('test'), [MEMBER])
        self.assertIn('held subscription request from newbie@example.com',
                      self.log('vette'))
        self.assertEqual(self.requests().count('newbie@example.com'), 1)

    def request_subscription_msgs(self):
        raw = self.raw(u'subscribe newpw', sender=NEWBIE,
                       to='test-request@' + HOST, subject=u'')
        return self.flow('test', raw, script='request')

    def test_subscription_approve(self):
        self.request_subscription()
        res = self.decide('4')
        self.assert_text('Database Updated...', res)
        self.assert_text('There are no pending requests.', res)
        self.assertEqual(self.members('test'), [MEMBER, NEWBIE])
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[NEWBIE]])
        self.assertIn(b'Welcome to the "Test" mailing list', msgs[0].data)
        self.assert_delivered_golden('cgi_other_subscription_approved',
                                     msgs[0])
        self.assertEqual(self.requests().count('newbie@example.com'), 0)

    def test_subscription_reject_with_reason(self):
        self.request_subscription()
        res = self.decide('2', **{'comment-1': u'Not today'})
        self.assert_text('Database Updated...', res)
        self.assertEqual(self.members('test'), [MEMBER])
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[NEWBIE]])
        self.assertIn(b'Not today', msgs[0].data)
        self.assert_delivered_golden('cgi_other_subscription_rejected',
                                     msgs[0])
        self.assertIn('rejected subscription request from '
                      'newbie@example.com', self.log('vette'))
        # Not banned: the same address can ask again.
        self.assertEqual(self.list_config('test')['ban_list'], [])
        self.request_subscription()
        self.assert_text('newbie@example.com', self.admindb(self.cookies))

    def test_subscription_discard(self):
        self.request_subscription()
        self.decide('3')
        self.assertEqual(self.members('test'), [MEMBER])
        self.assertEqual(self.sent(), [])
        self.assertIn('discarded subscription request from '
                      'newbie@example.com', self.log('vette'))
        self.assertEqual(self.requests().count('newbie@example.com'), 0)

    def test_subscription_defer(self):
        self.request_subscription()
        res = self.decide('0')
        self.assert_text('Database Updated...', res)
        self.assertEqual(self.members('test'), [MEMBER])
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.requests().count('newbie@example.com'), 1)
        self.assert_text('newbie@example.com', self.admindb(self.cookies))

    def test_subscription_reject_and_ban(self):
        self.request_subscription()
        self.decide('2', **{'ban-1': '1'})
        self.assertEqual(self.list_config('test')['ban_list'], [NEWBIE])
        self.sent()
        # The ban works: the address cannot ask again.
        raw = self.raw(u'subscribe', sender=NEWBIE,
                       to='test-request@' + HOST, subject=u'')
        msgs = self.flow('test', raw, script='request')
        self.assertIn(b'banned', self.only(msgs, NEWBIE).data.lower())
        self.assertEqual(self.requests().count('newbie@example.com'), 0)

    def test_subscription_approve_a_banned_address(self):
        self.request_subscription()
        # A ban is a regular expression when it starts with a caret.
        self.configure('test', ban_list=['^newb.*@example[.]com$'])
        res = self.decide('4')
        self.assert_text('newbie@example.com is banned (matched: '
                         '^newb.*@example[.]com$)', res)
        self.assertEqual(self.members('test'), [MEMBER])
        self.assertEqual(self.sent(), [])
        self.assert_page_golden('other_admindb_banned_approval', res)
        # The request stays: HandleRequest raised before it was removed, so
        # the page shows the same error again and the request has to be
        # rejected or discarded.
        self.assertEqual(self.requests().count('newbie@example.com'), 1)
        self.assert_text('newbie@example.com', self.admindb(self.cookies))
        self.decide('3')
        self.assertEqual(self.requests().count('newbie@example.com'), 0)

    def test_subscription_approve_when_already_a_member(self):
        self.request_subscription()
        self.subscribe('test', NEWBIE)
        res = self.decide('4')
        self.assert_text('Database Updated...', res)
        self.assert_no_text('already a member', res)
        self.assertEqual(self.members('test'), [MEMBER, NEWBIE])
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.requests().count('newbie@example.com'), 0)

    def test_subscription_requests_are_listed_by_address(self):
        self.request_subscription('zed@example.com')
        self.request_subscription('alpha@example.com')
        res = self.admindb(self.cookies)
        text = res.text
        self.assertLess(text.index('alpha@example.com'),
                        text.index('zed@example.com'))
        self.assertEqual(len(re.findall(r'name="comment-\d+"', text)), 2)

    def test_subscription_repeated_request_keeps_the_last(self):
        self.request_subscription()
        self.request_subscription(password=u'other')
        res = self.admindb(self.cookies)
        # One row; the older request was discarded while the page was made.
        self.assertEqual(len(re.findall(r'name="comment-\d+"', res.text)), 1)
        self.assert_text('name="comment-2"', res)
        self.assertEqual(self.requests().count('newbie@example.com'), 1)
        self.assertEqual(self.log('vette').count(
            'discarded subscription request'), 1)

    def test_unsubscription_request_notice(self):
        msgs = self.request_unsubscription()
        self.assertEqual([m.rcpttos for m in msgs],
                         [['test-owner@' + HOST]])
        self.assert_delivered_golden('cgi_other_unsubscription_held_owner',
                                     msgs[0])

    def test_unsubscription_approve(self):
        self.request_unsubscription()
        res = self.decide('5')
        self.assert_text('Database Updated...', res)
        self.assertEqual(self.members('test'), [])
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[MEMBER]])
        self.assert_delivered_golden('cgi_other_unsubscription_approved',
                                     msgs[0])

    def test_unsubscription_reject_and_discard(self):
        self.request_unsubscription()
        self.decide('2', **{'comment-1': u'Stay with us'})
        self.assertEqual(self.members('test'), [MEMBER])
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[MEMBER]])
        self.assertIn(b'Stay with us', msgs[0].data)
        self.assert_delivered_golden('cgi_other_unsubscription_rejected',
                                     msgs[0])
        self.assertIn('rejected unsubscription request from '
                      'member@example.com', self.log('vette'))
        self.request_unsubscription()
        self.decide('3', 2)
        self.assertEqual(self.members('test'), [MEMBER])
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.requests().count('member@example.com'), 0)

    def test_unsubscription_of_a_departed_member_is_dropped(self):
        self.request_unsubscription()
        self.assert_ok(self.run_bin('remove_members', 'test', MEMBER))
        self.assertEqual(self.members('test'), [])
        # The page is made from the request, which is found to be stale on
        # the way: an empty summary without a form (and not the "no
        # pending requests" page, which was chosen before).
        res = self.admindb(self.cookies)
        self.assertEqual(res.forms(), [])
        self.assert_no_text('There are no pending requests.', res)
        self.assertEqual(self.requests().count('member@example.com'), 0)
        self.assert_text('There are no pending requests.',
                         self.admindb(self.cookies))
        self.assertEqual(self.requests().count('member@example.com'), 0)


REFUSED = 'The form lifetime has expired. (request forgery check)'



class AccessTest(AdminDBBase):
    def test_login_page_and_wrong_password(self):
        self.make_list()
        self.hold_post()
        res = self.request('admindb', 'test')
        self.assertEqual(res.status, 200)
        self.assert_login_page(res)
        self.assert_no_text('Held post', res)
        self.assert_page_golden('other_admindb_login', res)
        res = self.request('admindb', 'test', method='POST',
                           params=[('adminpw', 'wrong'),
                                   ('admlogin', 'Let me in...')])
        self.assert_page_golden('other_admindb_login_wrong_password', res)
        self.assertIn('Authorization failed (admindb): list=test: '
                      'remote=127.0.0.1', self.log('security'))
        # Positive control.
        res = self.request('admindb', 'test', method='POST',
                           params=[('adminpw', ADMIN_PW),
                                   ('admlogin', 'Let me in...')])
        self.assert_text('Held post', res)
        self.assertTrue(res.cookies)

    def test_logout(self):
        cookies = self.make_list()
        res = self.request('admindb', 'test/logout', cookies=cookies)
        self.assertEqual(res.status, 200)
        # Both cookies are zapped, whichever the user had.
        self.assertEqual(sorted(res.cookies), ['test+admin', 'test+moderator'])
        self.assertEqual(set(res.cookies.values()), set(['']))
        self.assert_login_page(res)
        self.assert_page_golden('other_admindb_logout', res)

    def test_unknown_list_and_no_list(self):
        self.allow_errors = True
        res = self.request('admindb', 'nosuch')
        self.assertEqual(res.status, 404)
        self.assert_text('No such list <em>nosuch</em>', res)
        self.assertEqual(self.error_lines(), [
            'admindb: No such list "nosuch": '])
        res = self.request('admindb', '<script>')
        self.assertEqual(res.status, 404)
        self.assert_page_golden('other_admindb_unknown_list_html', res)
        res = self.request('admindb')
        self.assertEqual(res.status, 200)
        self.assert_text('You must specify a list name.', res)
        self.assert_page_golden('other_admindb_no_list', res)

    def test_bad_content_type(self):
        self.create_list('test', password=ADMIN_PW)
        res = self.request('admindb', 'test', method='POST',
                           params=[('adminpw', ADMIN_PW)],
                           extra_env={'CONTENT_TYPE': 'text/plain'})
        self.assertEqual(res.status, 400)
        self.assert_text('Invalid options to CGI script.', res)

    def test_admindb_moderator_login(self):
        cookies = self.make_list()
        res = self.change('passwords', {'newmodpw': u'modpw',
                                        'confirmmodpw': u'modpw'}, cookies)
        self.assertEqual(self.error_texts(res), [])
        self.hold_post(subject=u'Moderate me')
        self.hold_post(sender=OTHER_STRANGER, subject=u'And me')
        res = self.request('admindb', 'test', method='POST',
                           params=[('adminpw', 'modpw'),
                                   ('admlogin', 'Let me in...')])
        self.assertEqual(res.status, 200)
        self.assertEqual(list(res.cookies), ['test+moderator'])
        mod = res.cookies
        self.assert_text('Moderate me', res)
        # The moderator decides: approve one, discard the other.
        page = self.admindb(mod)
        self.assert_text('Moderate me', page)
        res = self.send_form(page, {
            sender_field('senderaction', STRANGER): '1',
            sender_field('senderaction', OTHER_STRANGER): '3'}, mod)
        self.assert_text('Database Updated...', res)
        self.assertEqual(self.held_files(), [])
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[MEMBER]])
        self.assertIn(b'Subject: [Test] Moderate me', msgs[0].data)
        # Moderators can also log out.
        res = self.request('admindb', 'test/logout', cookies=mod)
        self.assertIn('test+moderator', res.cookies)
        # The same password is refused by the other CGIs of this module.
        res = self.request('edithtml', 'test', method='POST',
                           params=[('adminpw', 'modpw')])
        self.assert_login_page(res)
        self.assert_no_text('Select page to edit', res)
        self.assertEqual(list(res.cookies), [])

    def test_admindb_sends_only_one_token_kind(self):
        # A token made for the moderator is accepted by admindb but a
        # moderator's page is not accepted by the admin CGI.
        cookies = self.make_list()
        self.change('passwords', {'newmodpw': u'modpw',
                                  'confirmmodpw': u'modpw'}, cookies)
        self.hold_post()
        page = self.admindb(cookies)
        self.assertTrue(page.csrf_token())
        res = self.send_form(page, {}, cookies)
        self.assert_no_text(REFUSED, res)
        res = self.request('admin', 'test/general', method='POST',
                           params=[('csrf_token', page.csrf_token()),
                                   ('description', u'Forged')],
                           cookies=cookies)
        self.assertEqual(self.error_texts(res), [REFUSED])
        self.assertEqual(self.list_config('test')['description'], u'')
        self.assertIn('admin form submitted with CSRF token issued for',
                      self.log('mischief'))



class CSRFTest(AdminDBBase):
    def make_held(self):
        cookies = self.make_list()
        self.hold_post(subject=u'Approve me')
        return cookies, self.admindb(cookies)

    def attempt(self, page, cookies, token):
        changes = {sender_field('senderaction', STRANGER): '1',
                   'csrf_token': token}
        return self.send_form(page, changes, cookies)

    def assert_untouched(self):
        self.assertEqual(len(self.held_files()), 1)
        self.assertEqual(self.sent(), [])

    def test_csrf_missing_garbage_and_foreign_tokens(self):
        cookies, page = self.make_held()
        for token in (None, u'garbage', u'00', u'zz'):
            res = self.attempt(page, cookies, token)
            self.assert_text(REFUSED, res)
            self.assert_untouched()
        # A token of another list is refused as well.
        self.create_list('other', password=ADMIN_PW)
        other = self.admin_login('other', ADMIN_PW)
        foreign = self.request('admindb', 'other', cookies=other)
        # nothing pending: no form
        self.assertIsNone(foreign.csrf_token())
        self.hold_post(listname='other')
        foreign = self.request('admindb', 'other', cookies=other)
        res = self.attempt(page, cookies, foreign.csrf_token())
        self.assert_text(REFUSED, res)
        self.assert_untouched()
        # Positive control: the token of the page.
        res = self.attempt(page, cookies, page.csrf_token())
        self.assert_no_text(REFUSED, res)
        self.assertEqual(self.held_files(), [])

    def test_csrf_token_expired(self):
        cookies = self.make_list()
        self.env['MMTEST_FORM_LIFETIME'] = '5'
        self.hold_post(subject=u'Approve me')
        page = self.admindb(cookies)
        time.sleep(6.2)
        res = self.attempt(page, cookies, page.csrf_token())
        self.assert_text(REFUSED, res)
        self.assert_untouched()
        # Positive control: a fresh page within the lifetime.
        page = self.admindb(cookies)
        res = self.attempt(page, cookies, page.csrf_token())
        self.assert_no_text(REFUSED, res)
        self.assertEqual(self.held_files(), [])

    def test_csrf_empty_token_crashes_the_script(self):
        # See KNOWN-BUGS, entry 'Empty CSRF token crashes the options
        # CGI': admindb calls csrf_check in the same way.
        cookies, page = self.make_held()
        self.allow_errors = True
        res = self.attempt(page, cookies, u'')
        self.assert_text('Bug in Mailman version', res)
        self.assertIn('EOFError: EOF read where object expected',
                      self.log('error'))
        self.assert_untouched()

    @unittest.expectedFailure
    def test_csrf_empty_token_is_refused(self):
        # See KNOWN-BUGS, entry 'Empty CSRF token crashes the options
        # CGI'.
        cookies, page = self.make_held()
        self.allow_errors = True
        res = self.attempt(page, cookies, u'')
        self.assert_text(REFUSED, res)

    def test_cookie_alone_is_not_enough(self):
        cookies, page = self.make_held()
        res = self.request('admindb', 'test', method='POST',
                           params=[('1', '1'), ('submit', 'x')],
                           cookies=cookies)
        self.assert_text(REFUSED, res)
        self.assert_untouched()

    def test_safe_parameters_need_no_token(self):
        cookies, page = self.make_held()
        for query in ('sender=' + STRANGER, 'msgid=1', 'details=all'):
            res = self.admindb(cookies, query)
            self.assert_no_text(REFUSED, res)
            self.assert_text('Approve me', res)
        # A POST with only safe parameters is not a form submission.
        res = self.request('admindb', 'test', method='POST',
                           params=[('sender', STRANGER)], cookies=cookies)
        self.assert_no_text(REFUSED, res)
        self.assert_untouched()

    def test_password_in_the_request_makes_the_token_unnecessary(self):
        # With "adminpw" in the request the cookie is dropped and the
        # check skipped: the request is the login and its changes apply.
        cookies, page = self.make_held()
        res = self.request('admindb', 'test', method='POST',
                           params=[('adminpw', 'wrong'), ('1', '1')])
        self.assertEqual(res.status, 401)
        self.assert_login_page(res)
        self.assert_untouched()
        res = self.request('admindb', 'test', method='POST',
                           params=[('adminpw', ADMIN_PW), ('1', '1')])
        self.assert_no_text(REFUSED, res)
        self.assert_text('Database Updated...', res)
        self.assertEqual(self.held_files(), [])
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[MEMBER]])



class ViewTest(AdminDBBase):
    def test_viewing_says_database_updated(self):
        # A page asked for with sender= or msgid= (not details=) is treated
        # as a form submission: the title and the heading say that the
        # database was updated, although nothing was changed (KNOWN-BUGS,
        # entry 'Admindb view pages say "Database Updated..."').
        cookies = self.make_list()
        self.hold_post()
        for query in ('sender=' + STRANGER, 'msgid=1'):
            res = self.admindb(cookies, query)
            self.assert_text('Database Updated...', res)
            self.assert_text('Administrative Database Results', res)
        for query in ('', 'details=all', 'details=instructions'):
            res = self.admindb(cookies, query)
            self.assert_no_text('Database Updated...', res)
        self.assertEqual(len(self.held_files()), 1)

    @unittest.expectedFailure
    def test_viewing_does_not_say_database_updated(self):
        # See KNOWN-BUGS, entry 'Admindb view pages say "Database
        # Updated..."'.
        cookies = self.make_list()
        self.hold_post()
        res = self.admindb(cookies, 'msgid=1')
        self.assert_no_text('Database Updated...', res)

    def test_unknown_sender_and_message(self):
        cookies = self.make_list()
        self.hold_post()
        for query in ('sender=nobody%40example.org', 'msgid=99',
                      'msgid=abc'):
            res = self.admindb(cookies, query)
            self.assertEqual(res.status, 200, query)
            self.assert_no_text('Posting Held for Approval', res)
            self.assert_no_text('Held post', res)

    def test_lost_message_file(self):
        cookies = self.make_list()
        self.hold_post(subject=u'Lost one')
        self.hold_post(sender=OTHER_STRANGER, subject=u'Kept one')
        os.remove(os.path.join(env.VAR, 'data', self.held_files()[0]))
        # The summary notices the missing file and drops the request.
        res = self.admindb(cookies)
        self.assert_no_text('Lost one', res)
        self.assert_text('Kept one', res)
        self.assertEqual(self.requests().count('heldmsg-test-1'), 0)
        # In the detail view the message is reported lost.
        self.hold_post(subject=u'Lost two')
        os.remove(os.path.join(env.VAR, 'data', self.held_files()[-1]))
        res = self.admindb(cookies, 'details=all')
        self.assert_text('Message with id #3 was lost.', res)
        self.assert_text('Kept one', res)
        self.assertEqual(self.requests().count('heldmsg-test-3'), 0)



class NonAsciiTest(AdminDBBase):
    def test_nonascii_held_posts_in_a_german_list(self):
        cookies = self.make_list('de', language='de')
        self.hold_post(listname='de', charset='iso-8859-1',
                       subject=u'Grüße aus Köln',
                       body=u'Schöne Grüße, Käse und Brötchen\n')
        self.hold_post(listname='de', charset='utf-8', sender=OTHER_STRANGER,
                       subject=u'Größe ☃', body=u'Größe ☃ und Ärger\n')
        res = self.admindb(cookies, 'details=all', 'de')
        self.assertEqual(res.status, 200)
        self.assertIn('charset=iso-8859-1', res.header('Content-Type'))
        # The page is in the list's charset.
        self.assertIn(u'Grüße aus Köln'.encode('iso-8859-1'), res.body)
        self.assertIn(u'Schöne Grüße, Käse und Brötchen'.encode(
            'iso-8859-1'), res.body)
        # What does not exist in it is replaced.
        self.assertIn(u'Gr\xf6\xdfe ? und \xc4rger'.encode('iso-8859-1'),
                      res.body)
        self.assert_page_golden('other_admindb_de_details', res)
        res = self.admindb(cookies, '', 'de')
        self.assert_text(u'Grüße aus Köln', res)
        self.assert_page_golden('other_admindb_de_summary', res)
        # Approve the first one: the list copy keeps its charset.
        res = self.send_form(res, {
            sender_field('senderaction', STRANGER): '1'}, cookies)
        self.assertEqual(res.status, 200)
        self.assertEqual(len(self.held_files('de')), 1)

    def test_nonascii_held_post_in_a_japanese_list(self):
        cookies = self.make_list('ja', language='ja')
        self.hold_post(listname='ja', charset='iso-2022-jp',
                       subject=u'日本語の件名',
                       body=u'こんにちは、世界。\nテストです。\n')
        res = self.admindb(cookies, 'details=all', 'ja')
        self.assertEqual(res.status, 200)
        self.assertIn('charset=euc-jp', res.header('Content-Type'))
        self.assertIn(u'日本語の件名'.encode('euc-jp'), res.body)
        self.assertIn(u'こんにちは、世界。'.encode('euc-jp'), res.body)
        self.assert_page_golden('other_admindb_ja_details', res)
        res = self.admindb(cookies, '', 'ja')
        self.assertIn(u'日本語の件名'.encode('euc-jp'), res.body)
        res = self.send_form(res, {
            sender_field('senderaction', STRANGER): '2'}, cookies)
        self.assertEqual(self.held_files('ja'), [])
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[STRANGER]])
        self.assert_delivered_golden('cgi_other_ja_rejected', msgs[0])

    def test_nonascii_subscription_request_and_reason(self):
        cookies = self.make_list('de', language='de')
        sender = u'=?iso-8859-1?q?Zo=EB_M=FCller?= <%s>' % NEWBIE
        raw = self.raw(u'subscribe newpw', sender=sender,
                       to='de-request@' + HOST, subject=u'')
        self.flow('de', raw, script='request')
        self.smtp.clear()
        res = self.admindb(cookies, '', 'de')
        self.assertEqual(res.status, 200)
        self.assertIn(u'Zoë Müller'.encode('iso-8859-1'), res.body)
        self.assert_page_golden('other_admindb_de_subscription', res)
        # A reason with non-ASCII characters is sent in the list's charset
        # (the form is posted in it).
        form = self.form(res)
        pairs = edit(form['pairs'], {'1': '2', 'comment-1': u'Nö, danke'})
        pairs = [(k, v.encode('iso-8859-1')) for k, v in pairs]
        res = self.request('admindb', 'de', method='POST', params=pairs,
                           cookies=cookies)
        self.assertEqual(res.status, 200)
        self.assert_page_golden('other_admindb_de_updated', res)
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[NEWBIE]])
        self.assert_delivered_golden('cgi_other_de_subscription_rejected',
                                     msgs[0])


TEMPLATES = [
    'listinfo.html', 'subscribe.html', 'options.html', 'subscribeack.txt',
    'masthead.txt', 'postheld.txt', 'approve.txt', 'refuse.txt',
    'invite.txt', 'verify.txt', 'unsub.txt', 'nomoretoday.txt',
    'postack.txt', 'disabled.txt', 'admlogin.html', 'private.html',
    'userpass.txt']



class EditHTMLTest(AdminDBBase):
    def make_list(self, name='test', **attrs):
        self.create_list(name, password=ADMIN_PW, **attrs)
        return self.admin_login(name, ADMIN_PW)

    def edit_request(self, path, cookies, listname='test', **kw):
        return self.request('edithtml', '%s/%s' % (listname, path)
                            if path else listname, cookies=cookies, **kw)

    def save(self, page, code, cookies, extra=(), charset=None, form=-1):
        """Post the last form of ``page`` with the text ``code`` (encoded in
        ``charset``) in the text area."""
        form = page.forms()[form]
        m = re.search(r'edithtml/([^?]*)$', form['action'])
        self.assertTrue(m, form['action'])
        pairs = edit(form['pairs'], {'html_code': code}) + list(extra)
        if charset:
            pairs = [(k, v.encode(charset)) for k, v in pairs]
        return self.request('edithtml', m.group(1), method='POST',
                            params=pairs, cookies=cookies)

    def template_file(self, name, lang='en', listname='test'):
        return os.path.join(env.VAR, 'lists', listname, lang, name)

    def read_template(self, name, lang='en', listname='test'):
        with io.open(self.template_file(name, lang, listname), 'rb') as f:
            return f.read()

    def test_edithtml_list_and_save(self):
        cookies = self.make_list(description=u'A list')
        res = self.edit_request('', cookies)
        self.assertEqual(res.status, 200)
        for name in TEMPLATES:
            self.assert_text('edithtml/test/' + name, res)
        self.assert_page_golden('other_edithtml_list', res)
        # Every template has its page, holding the text in use.
        for name in TEMPLATES:
            res = self.edit_request(name, cookies)
            self.assertEqual(res.status, 200, name)
            self.assertTrue(self.form(res)['fields']['html_code'].strip(),
                            name)
        page = self.edit_request('listinfo.html', cookies)
        self.assert_text('Edit html for General list information page', page)
        self.assert_page_golden('other_edithtml_page', page)
        # Nothing was written by looking.
        self.assertFalse(os.path.exists(self.template_file('listinfo.html')))
        code = (u'<html><head><title>My own <MM-List-Name></title></head>\n'
                u'<body>Welcome to <MM-List-Name>: '
                u'<MM-List-Description></body></html>\n')
        res = self.save(page, code, cookies)
        self.assertEqual(res.status, 200)
        self.assert_text('HTML successfully updated.', res)
        self.assert_page_golden('other_edithtml_saved', res)
        self.assertEqual(self.read_template('listinfo.html'),
                         code.encode('ascii'))
        # The page now shows what was saved, and the public page uses it.
        again = self.edit_request('listinfo.html', cookies)
        self.assertEqual(self.form(again)['fields']['html_code'], code)
        info = self.request('listinfo', 'test')
        self.assertEqual(info.status, 200)
        self.assert_text('<title>My own Test</title>', info)
        self.assert_text('<body>Welcome to Test: A list</body>', info)
        # Other templates are not affected.
        self.assertFalse(os.path.exists(self.template_file('options.html')))
        self.assertEqual(sorted(os.listdir(os.path.join(
            env.VAR, 'lists', 'test', 'en'))), ['listinfo.html'])

    def test_edithtml_nonascii_content(self):
        cookies = self.make_list()
        page = self.edit_request('listinfo.html', cookies)
        code = u'<html><title>Café Ünïcödé ☃</title>\n<body>Hi</body></html>\n'
        res = self.save(page, code, cookies)
        self.assert_text('HTML successfully updated.', res)
        # The text is stored as the bytes the form delivered.
        self.assertEqual(self.read_template('listinfo.html'),
                         code.encode('utf-8'))
        self.assertIn(code.encode('utf-8'),
                      self.request('listinfo', 'test').body)
        # A German list is edited in its charset.
        cookies = self.make_list('de', language='de')
        page = self.edit_request('listinfo.html', cookies, 'de')
        self.assertIn('charset=iso-8859-1', page.header('Content-Type'))
        code = u'<html><title>Grüße aus Köln</title></html>\n'
        res = self.save(page, code, cookies, charset='iso-8859-1')
        self.assertEqual(res.status, 200)
        self.assertEqual(self.read_template('listinfo.html', 'de', 'de'),
                         code.encode('iso-8859-1'))
        again = self.edit_request('listinfo.html', cookies, 'de')
        self.assertIn(u'Grüße aus Köln'.encode('iso-8859-1'), again.body)
        self.assertIn(u'Grüße aus Köln'.encode('iso-8859-1'),
                      self.request('listinfo', 'de').body)
        self.assert_page_golden('other_edithtml_de_saved', again)

    def test_edithtml_other_language(self):
        cookies = self.make_list(
            available_languages=['en', 'de'], preferred_language='en')
        page = self.edit_request('listinfo.html', cookies)
        forms = page.forms()
        self.assertEqual(len(forms), 2)
        # The first form chooses the language; it changes nothing.
        langform = forms[0]
        self.assertEqual(langform['fields']['langform'], 'True')
        self.assert_page_golden('other_edithtml_languages', page)
        res = self.request('edithtml', 'test/listinfo.html', method='POST',
                           params=edit(langform['pairs'],
                                       {'language': 'de'}),
                           cookies=cookies)
        self.assertEqual(res.status, 200)
        self.assert_no_text('HTML successfully updated.', res)
        german = self.form(res) if len(res.forms()) == 1 else res.forms()[-1]
        self.assertEqual(german['fields']['language'], 'de')
        self.assertIn(u'Mailingliste'.encode('iso-8859-1'), res.body)
        self.assertEqual(os.listdir(os.path.join(
            env.VAR, 'lists', 'test')).count('de'), 0)
        # Saving from that page writes the German template only.
        code = u'<html>Deutsch <MM-List-Name></html>\n'
        res = self.save(res, code, cookies, charset='iso-8859-1')
        self.assert_page_golden('other_edithtml_other_language_saved', res)
        self.assertEqual(self.read_template('listinfo.html', 'de'),
                         code.encode('ascii'))
        self.assertFalse(os.path.exists(self.template_file('listinfo.html')))

    def test_edithtml_refuses_suspicious_html(self):
        cookies = self.make_list()
        page = self.edit_request('listinfo.html', cookies)
        for code in (u'<script>alert(1)</script>',
                     u'<body onload="x()">', u'<a href="javascript:x()">y</a>',
                     u'<iframe src="x"></iframe>'):
            res = self.save(page, code, cookies)
            self.assert_text('suspicious HTML', res)
            self.assert_text('Page Unchanged.', res)
            self.assertFalse(os.path.exists(
                self.template_file('listinfo.html')), code)
        self.assert_page_golden('other_edithtml_suspicious', res)
        # Positive control: harmless markup is saved.
        res = self.save(page, u'<b>fine</b>', cookies)
        self.assert_text('HTML successfully updated.', res)

    def test_edithtml_without_text_changes_nothing(self):
        cookies = self.make_list()
        page = self.edit_request('listinfo.html', cookies)
        form = page.forms()[-1]
        res = self.request('edithtml', 'test/listinfo.html', method='POST',
                           params=[('csrf_token',
                                    form['fields']['csrf_token']),
                                   ('submit', 'Submit Changes')],
                           cookies=cookies)
        self.assert_text("Can't have empty html page.", res)
        self.assert_text('HTML Unchanged.', res)
        self.assertFalse(os.path.exists(self.template_file('listinfo.html')))
        # An empty text box is not sent by the form handling (blank values
        # are dropped), so it is the same case.
        res = self.save(page, u'', cookies)
        self.assert_text("Can't have empty html page.", res)
        self.assertFalse(os.path.exists(self.template_file('listinfo.html')))
        # Positive control: a text is saved.
        res = self.save(page, u'x', cookies)
        self.assert_text('HTML successfully updated.', res)
        self.assertEqual(self.read_template('listinfo.html'), b'x')

    def test_edithtml_invalid_template_and_list(self):
        cookies = self.make_list()
        res = self.edit_request('nosuch.html', cookies)
        self.assert_text('nosuch.html: Invalid template', res)
        res = self.edit_request('<b>x.html', cookies)
        self.assert_no_text('<b>x.html', res)
        self.assert_text('&lt;b&gt;x.html: Invalid template', res)
        self.allow_errors = True
        res = self.edit_request('', cookies, 'nosuch')
        self.assertEqual(res.status, 404)
        self.assert_text('No such list <em>nosuch</em>', res)
        self.assertEqual(self.error_lines(),
                         ['edithtml: No such list "nosuch": '])
        res = self.request('edithtml')
        self.assert_text('List name is required.', res)

    def test_edithtml_login(self):
        cookies = self.make_list()
        res = self.request('edithtml', 'test/listinfo.html')
        self.assert_login_page(res)
        self.assert_no_text('html_code', res)
        res = self.request('edithtml', 'test/listinfo.html', method='POST',
                           params=[('adminpw', 'wrong'),
                                   ('admlogin', 'Let me in...')])
        self.assert_login_page(res)
        self.assertEqual(res.cookies, {})
        self.assertIn('Authorization failed (edithtml): list=test: '
                      'remote=127.0.0.1', self.log('security'))
        res = self.request('edithtml', 'test/listinfo.html', method='POST',
                           params=[('adminpw', ADMIN_PW),
                                   ('admlogin', 'Let me in...')])
        self.assertIn('html_code', self.form(res)['fields'])
        self.assertTrue(res.cookies)
        # The site administrator's password is accepted as well.
        self.assert_ok(self.run_bin('mmsitepass', 'sitepw'))
        res = self.request('edithtml', 'test/listinfo.html', method='POST',
                           params=[('adminpw', 'sitepw'),
                                   ('admlogin', 'Let me in...')])
        self.assertIn('html_code', self.form(res)['fields'])
        self.assertEqual(list(res.cookies), ['test+admin'])

    def test_edithtml_needs_the_token(self):
        cookies = self.make_list()
        page = self.edit_request('listinfo.html', cookies)
        for token in (None, u'garbage'):
            res = self.request(
                'edithtml', 'test/listinfo.html', method='POST',
                params=[('html_code', u'<b>x</b>')] + (
                    [('csrf_token', token)] if token else []),
                cookies=cookies)
            self.assert_text('The form lifetime has expired. (request '
                             'forgery check)', res)
            self.assertFalse(os.path.exists(
                self.template_file('listinfo.html')))
        res = self.save(page, u'<b>x</b>', cookies)
        self.assert_text('HTML successfully updated.', res)

    def test_edithtml_empty_token_is_refused(self):
        # Unlike admin.py and admindb.py, edithtml.py reads the form
        # without keep_blank_values, so an empty csrf_token is dropped and
        # counts as a missing one: the EOFError of the KNOWN-BUGS entry
        # 'Empty CSRF token crashes the options CGI' cannot happen here.
        cookies = self.make_list()
        res = self.request('edithtml', 'test/listinfo.html', method='POST',
                           params=[('html_code', u'<b>x</b>'),
                                   ('csrf_token', u'')], cookies=cookies)
        self.assert_text('The form lifetime has expired.', res)
        self.assertFalse(os.path.exists(self.template_file('listinfo.html')))

    def test_edithtml_moderator_is_refused(self):
        cookies = self.make_list()
        self.change('passwords', {'newmodpw': u'modpw',
                                  'confirmmodpw': u'modpw'}, cookies)
        res = self.request('admindb', 'test', method='POST',
                           params=[('adminpw', 'modpw')])
        mod = res.cookies
        self.assertEqual(list(mod), ['test+moderator'])
        res = self.request('edithtml', 'test/listinfo.html', cookies=mod)
        self.assert_login_page(res)

    def test_edited_text_is_used_in_mail(self):
        # postheld.txt is the notice a poster gets for a held post.
        cookies = self.make_list(subscribe_policy=2)
        self.subscribe('test', MEMBER)
        page = self.edit_request('postheld.txt', cookies)
        code = (u'Your post "%(subject)s" to %(listname)s is held.\n'
                u'Reason: %(reason)s\n')
        res = self.save(page, code, cookies)
        self.assert_text('HTML successfully updated.', res)
        raw = self.raw(u'Body', sender=STRANGER, to='test@' + HOST,
                       subject=u'Edited notice')
        msgs = self.flow('test', raw)
        notice = self.only(msgs, STRANGER)
        self.assertIn(b'Your post "Edited notice" to Test is held.',
                      notice.data)
        self.assert_delivered_golden('cgi_other_edited_postheld', notice)


CREATOR_PW = 'creatorpw'
SITE_PW = 'sitepw'
NEWLIST_OWNER = 'newowner@example.com'

# The mail about a new list tells its password; with a generated one only
# the word is masked.
LIST_PASSWORD_MASK = [(r'(Your mailing list password is:\n\n    )\S+\n',
                       r'\1<PASSWORD>\n')]



class CreateBase(AdminDBBase):
    def setUp(self):
        super(CreateBase, self).setUp()
        self.assert_ok(self.run_bin('mmsitepass', SITE_PW))
        self.assert_ok(self.run_bin('mmsitepass', '-c', CREATOR_PW))

    def lists(self):
        res = self.run_bin('list_lists', '-b')
        self.assert_ok(res)
        return sorted(res.out.split())

    def form_params(self, **changes):
        """What the create form submits when it is filled in, with
        ``changes`` (a value is text, a list of texts or None to leave the
        field out)."""
        fields = {'listname': u'newlist', 'owner': NEWLIST_OWNER,
                  'autogen': u'0', 'password': u'listpw',
                  'confirm': u'listpw', 'moderate': u'0', 'langs': [u'en'],
                  'notify': u'1', 'auth': CREATOR_PW, 'doit': u'Create List'}
        fields.update(changes)
        return edit([], fields)

    def create(self, **changes):
        return self.request('create', method='POST',
                            params=self.form_params(**changes))

    def error_of(self, res):
        """The message of the error line of the create page, or None."""
        found = re.findall(r'<font[^>]*>Error: </font><em>(.*?)</em>',
                           res.text, re.S)
        return u' '.join(found[0].split()) if found else None



class CreateTest(CreateBase):
    def test_create_form(self):
        res = self.request('create')
        self.assertEqual(res.status, 200)
        form = self.form(res)
        self.assertEqual(sorted(form['fields']), sorted(
            ['listname', 'owner', 'autogen', 'password', 'confirm',
             'moderate', 'langs', 'notify', 'auth']))
        self.assertEqual(form['fields']['autogen'], '0')
        self.assertEqual(form['fields']['notify'], '1')
        self.assertEqual(form['fields']['langs'], 'en')
        self.assert_page_golden('other_create_form', res)
        # "Clear Form" gives the same, empty form.
        res = self.request('create', method='POST',
                           params=[('listname', 'kept'), ('clear', 'x')])
        self.assertEqual(self.form(res)['fields']['listname'], '')

    def test_create_list_via_web(self):
        self.assertEqual(self.lists(), ['mailman'])
        res = self.create()
        self.assertEqual(res.status, 200)
        self.assert_text('You have successfully created the mailing list',
                         res)
        self.assert_page_golden('other_create_done', res)
        self.assertEqual(self.lists(), ['mailman', 'newlist'])
        res = self.run_bin('list_lists')
        self.assertIn('Newlist - [no description available]', res.out)
        config = self.list_config('newlist')
        self.assertEqual(config['owner'], [NEWLIST_OWNER])
        self.assertEqual(config['default_member_moderation'], 0)
        self.assertEqual(config['host_name'], HOST)
        self.assertEqual(config['preferred_language'], 'en')
        self.assertEqual(config['available_languages'], ['en'])
        self.assertEqual(self.members('newlist'), [])
        # The list works: its administrator logs in with the password and
        # its public page exists.
        self.admin_login('newlist', 'listpw')
        info = self.request('listinfo', 'newlist')
        self.assertEqual(info.status, 200)
        self.assert_text('Newlist', info)
        # The owner is told.
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[NEWLIST_OWNER]])
        self.assert_delivered_golden('cgi_other_create_notice', msgs[0])
        # The new list handles mail.
        self.subscribe('newlist', MEMBER)
        msgs = self.flow('newlist', self.raw(
            u'Hello', sender=MEMBER, to='newlist@' + HOST,
            subject=u'First'))
        self.assertEqual([m.rcpttos for m in msgs], [[MEMBER]])

    def test_create_with_a_generated_password(self):
        res = self.create(autogen=u'1', password=None, confirm=None)
        self.assert_text('You have successfully created the mailing list',
                         res)
        msgs = self.sent()
        self.assertEqual(len(msgs), 1)
        self.assert_delivered_golden('cgi_other_create_notice_generated',
                                     msgs[0], mask=LIST_PASSWORD_MASK)
        found = re.findall(r'password is:\n\n    (\S+)\n',
                           to_text(msgs[0].data, 'latin-1'))
        self.assertEqual(len(found), 1)
        self.assertEqual(len(found[0]), 10)
        # It is the password of the list, and nothing else is.
        self.admin_login('newlist', found[0])
        res = self.request('admin', 'newlist', method='POST',
                           params=[('adminpw', 'listpw')])
        self.assertEqual(res.status, 401)

    def test_create_options(self):
        # Moderated new members, several languages, no notice, an
        # upper case name with spaces around it, the site password.
        res = self.create(listname=u'  MixedCase ', moderate=u'1',
                          langs=[u'de', u'en'], notify=u'0', auth=SITE_PW)
        self.assert_text('You have successfully created the mailing list',
                         res)
        self.assertEqual(self.lists(), ['mailman', 'mixedcase'])
        config = self.list_config('mixedcase')
        self.assertEqual(config['default_member_moderation'], 1)
        self.assertEqual(sorted(config['available_languages']),
                         ['de', 'en'])
        self.assertEqual(self.sent(), [])
        self.admin_login('mixedcase', 'listpw')
        # A subscriber is moderated from the start.
        self.subscribe('mixedcase', MEMBER)
        self.assertIn('Moderate', self.member_info(
            'mixedcase', MEMBER)['options'])

    def test_create_without_language_uses_the_default(self):
        self.create(langs=None, notify=u'0')
        config = self.list_config('newlist')
        self.assertEqual(config['preferred_language'], 'en')
        self.assertEqual(config['available_languages'], ['en'])

    def test_create_with_only_german_supported(self):
        # The chosen languages become the available ones (the server
        # default is added by the list); the preferred language of the
        # list stays the server default.
        res = self.create(langs=[u'de'], listname=u'deliste')
        self.assert_text('You have successfully created', res)
        config = self.list_config('deliste')
        self.assertEqual(config['preferred_language'], 'en')
        self.assertEqual(sorted(config['available_languages']),
                         ['de', 'en'])
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[NEWLIST_OWNER]])
        self.assertIn(b'charset="us-ascii"', msgs[0].data)

    def test_create_error_pages(self):
        cases = [
            ('at', {'listname': u'a@b'},
             u'List name must not include "@": a@b'),
            ('missing_name', {'listname': u'  '},
             u'You forgot to enter the list name'),
            ('missing_owner', {'owner': u' '},
             u'You forgot to specify the list owner'),
            ('autogen_with_password', {'autogen': u'1'},
             u'Leave the initial password (and confirmation) fields blank '
             u'if you want Mailman to autogenerate the list passwords.'),
            ('mismatch', {'confirm': u'other'},
             u'Initial list passwords do not match'),
            ('empty_password', {'password': u'', 'confirm': u''},
             u'The list password cannot be empty<!-- ignore -->'),
            ('bad_owner', {'owner': u'not an address'},
             u'Bad owner email address: not an address'),
            ('bad_name', {'listname': u'bad name'},
             u'Illegal list name: bad name'),
            ('exists', {'listname': u'mailman'},
             u'List already exists: mailman'),
        ]
        for name, changes, message in cases:
            res = self.create(**changes)
            self.assertEqual(res.status, 200, name)
            self.assertEqual(self.error_of(res), message, name)
            self.assertEqual(self.lists(), ['mailman'], name)
            # The form is shown again, with what was typed.
            fields = self.form(res)['fields']
            for key, value in changes.items():
                if key in ('listname', 'owner'):
                    self.assertEqual(fields[key], value, name)
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.list_exists_files(), [])
        # Positive control: with none of the errors it works.
        res = self.create()
        self.assertIsNone(self.error_of(res))
        self.assertEqual(self.lists(), ['mailman', 'newlist'])

    def list_exists_files(self):
        base = os.path.join(env.VAR, 'lists')
        return sorted(d for d in os.listdir(base)
                      if d not in ('mailman', 'newlist'))

    def test_create_error_page_shows_the_form_again(self):
        res = self.create(confirm=u'other')
        self.assertEqual(self.error_of(res),
                         u'Initial list passwords do not match')
        self.assert_page_golden('other_create_error', res)

    def test_create_error_page_echoes_the_passwords(self):
        # The error page fills the two password boxes again, so both
        # passwords are in the page source (the creator's password is not).
        res = self.create(password=u'first"pw', confirm=u'other')
        self.assertEqual(self.error_of(res),
                         u'Initial list passwords do not match')
        fields = self.form(res)['fields']
        self.assertEqual(fields['password'], u'first"pw')
        self.assertEqual(fields['confirm'], u'other')
        self.assertEqual(fields['auth'], u'')
        self.assert_no_text(CREATOR_PW, res)

    def test_create_authorization(self):
        for name, auth in (('wrong', u'nope'), ('empty', u''),
                           ('missing', None)):
            res = self.create(auth=auth)
            self.assertEqual(self.error_of(res), u'You are not authorized '
                             u'to create new mailing lists', name)
            self.assertEqual(self.lists(), ['mailman'], name)
        self.assert_page_golden('other_create_unauthorized', res)
        self.assertEqual(self.log('security').count(
            'Authorization failed (create): list=newlist: remote='), 3)
        self.assertIn('Authorization failed (create): list=newlist: '
                      'remote=127.0.0.1', self.log('security'))
        # The list password is not the creator password.
        res = self.create(auth=u'listpw')
        self.assertEqual(self.lists(), ['mailman'])
        # Positive controls: both passwords work.
        self.create(auth=CREATOR_PW)
        self.create(auth=SITE_PW, listname=u'second')
        self.assertEqual(self.lists(), ['mailman', 'newlist', 'second'])

    def test_create_needs_a_password_to_be_set(self):
        # Without a list creator or site password nobody is authorized,
        # not even with an empty one.
        os.remove(os.path.join(env.VAR, 'data', 'creator.pw'))
        os.remove(os.path.join(env.VAR, 'data', 'adm.pw'))
        for auth in (u'', CREATOR_PW, SITE_PW):
            res = self.create(auth=auth)
            self.assertEqual(self.error_of(res), u'You are not authorized '
                             u'to create new mailing lists')
        self.assertEqual(self.lists(), ['mailman'])

    def test_create_bad_url_and_content_type(self):
        self.allow_errors = True
        res = self.request('create', 'extra/path')
        self.assert_text('Bad URL specification', res)
        self.assertEqual(self.error_lines(),
                         ["Bad URL specification: ['extra', 'path']"])
        res = self.request('create', method='POST',
                           params=self.form_params(),
                           extra_env={'CONTENT_TYPE': 'text/plain'})
        self.assertEqual(res.status, 400)
        self.assert_text('Invalid options to CGI script.', res)
        self.assertEqual(self.lists(), ['mailman'])

    def test_create_list_name_is_escaped(self):
        res = self.create(listname=u'<b>x</b>@y')
        self.assertEqual(self.error_of(res),
                         u'List name must not include "@": '
                         u'&lt;b&gt;x&lt;/b&gt;@y')



class RemoveListTest(CreateBase):
    def setUp(self):
        super(RemoveListTest, self).setUp()
        self.env['MMTEST_OWNERS_CAN_DELETE_THEIR_OWN_LISTS'] = '1'

    def make_archived_list(self, name='test', **attrs):
        """A list with one archived post; returns the cookies of its
        administrator."""
        cookies = self.make_list(name, **attrs)
        self.subscribe(name, MEMBER)
        msgs = self.flow(name, self.raw(
            u'Archived text', sender=MEMBER, to='%s@%s' % (name, HOST),
            subject=u'Archive me'))
        self.assertEqual([m.rcpttos for m in msgs], [[MEMBER]])
        self.assertTrue(os.path.isdir(self.archive_path(name)))
        return cookies

    def make_list(self, name='test', **attrs):
        self.create_list(name, password=ADMIN_PW, **attrs)
        return self.admin_login(name, ADMIN_PW)

    def archive_path(self, name, kind='private', suffix=''):
        return os.path.join(env.VAR, 'archives', kind, name + suffix)

    def exists(self, path):
        return os.path.lexists(path)

    def state(self, name='test'):
        """Which of the places of a list exist."""
        return dict((key, self.exists(path)) for key, path in [
            ('lists', os.path.join(env.VAR, 'lists', name)),
            ('private', self.archive_path(name)),
            ('private mbox', self.archive_path(name, 'private', '.mbox')),
            ('public', self.archive_path(name, 'public')),
            ('public mbox', self.archive_path(name, 'public', '.mbox'))])

    def remove(self, listname='test', password=ADMIN_PW, delarchives=None,
               cookies=None, **extra):
        params = [('doit', 'Delete this list')]
        if password is not None:
            params.append(('password', password))
        if delarchives is not None:
            params.append(('delarchives', delarchives))
        return self.request('rmlist', listname, method='POST',
                            params=params + list(extra.items()),
                            cookies=cookies)

    def test_rmlist_form(self):
        self.make_list()
        res = self.request('rmlist', 'test')
        self.assertEqual(res.status, 200)
        form = self.form(res)
        self.assertEqual(sorted(form['fields']),
                         ['delarchives', 'password'])
        self.assertEqual(form['fields']['delarchives'], '0')
        self.assertTrue(form['action'].endswith('rmlist/test'))
        self.assert_page_golden('other_rmlist_form', res)
        self.assertEqual(self.lists_left(), ['mailman', 'test'])

    with_archives = {'lists': True, 'private': True, 'private mbox': True,
                     'public': True, 'public mbox': False}

    def lists_left(self):
        res = self.run_bin('list_lists', '-b')
        self.assert_ok(res)
        return sorted(res.out.split())

    def test_rmlist_via_web(self):
        self.make_archived_list()
        before = self.state()
        self.assertTrue(before['lists'] and before['private'] and
                        before['private mbox'])
        res = self.remove()
        self.assertEqual(res.status, 200)
        self.assert_text('You have successfully deleted the mailing list',
                         res)
        self.assert_page_golden('other_rmlist_done', res)
        # Without "also delete archives" the archives are kept.
        after = self.state()
        self.assertEqual(after['lists'], False)
        self.assertEqual(after['private'], True)
        self.assertEqual(after['private mbox'], True)
        self.assertEqual(after['public'], before['public'])
        self.assertEqual(after, dict(self.with_archives, lists=False))
        self.assertEqual(self.lists_left(), ['mailman'])
        # The list is gone for the other CGIs.
        self.allow_errors = True
        self.assertEqual(self.request('listinfo', 'test').status, 404)
        self.assertEqual(self.request('admin', 'test').status, 404)
        self.assert_no_text('admin/test', self.request('admin'))

    def test_rmlist_with_archives(self):
        self.make_archived_list(archive_private=0)
        before = self.state()
        # (There is no public mbox: Mailman makes only the symlink to
        # the private archive.)
        self.assertEqual(before, self.with_archives)
        res = self.remove(delarchives='1')
        self.assert_text('You have successfully deleted the mailing list',
                         res)
        self.assertEqual(self.state(), dict((k, False) for k in before))
        self.assertEqual(self.lists_left(), ['mailman'])

    def test_rmlist_keeps_other_lists(self):
        self.make_archived_list('keep')
        self.make_archived_list('gone')
        self.remove('gone', delarchives='1')
        self.assertEqual(self.state('keep'), self.with_archives)
        self.assertEqual(self.lists_left(), ['keep', 'mailman'])
        self.admin_login('keep', ADMIN_PW)

    def test_rmlist_authorization(self):
        self.assert_ok(self.run_bin('mmsitepass', SITE_PW))
        self.assert_ok(self.run_bin('mmsitepass', '-c', CREATOR_PW))
        cookies = self.make_list()
        self.change('passwords', {'newmodpw': u'modpw',
                                  'confirmmodpw': u'modpw'}, cookies)
        # Wrong, empty, missing and moderator passwords delete nothing,
        # and neither does a valid cookie: the typed password counts.
        for name, password in (('wrong', u'nope'), ('empty', u''),
                               ('missing', None), ('moderator', u'modpw')):
            res = self.remove(password=password, cookies=cookies)
            self.assert_text('You are not authorized to delete this '
                             'mailing list', res)
            self.assertTrue(self.state()['lists'], name)
        self.assert_page_golden('other_rmlist_unauthorized', res)
        self.assertEqual(self.log('security').count(
            'Authorization failed (rmlist): list=test: remote=127.0.0.1'), 4)
        # Positive controls: the list administrator, the list creator and
        # the site administrator may.
        for n, password in enumerate((ADMIN_PW, CREATOR_PW, SITE_PW)):
            name = 'list%d' % n
            self.create_list(name, password=ADMIN_PW)
            res = self.remove(name, password=password)
            self.assert_text('You have successfully deleted', res)
            self.assertFalse(self.state(name)['lists'], password)
        self.assertTrue(self.state()['lists'])

    def test_rmlist_is_refused_unless_owners_may(self):
        # The default: no list owner deletes lists through the web (the
        # setting is OWNERS_CAN_DELETE_THEIR_OWN_LISTS).
        self.env.pop('MMTEST_OWNERS_CAN_DELETE_THEIR_OWN_LISTS')
        self.make_list()
        for res in (self.request('rmlist', 'test'), self.remove()):
            self.assertEqual(res.status, 200)
            self.assert_text("You're being a sneaky list owner!", res)
        self.assert_page_golden('other_rmlist_not_allowed', res)
        self.assertTrue(self.state()['lists'])
        self.assertEqual(self.log('mischief').count(
            'Attempt to sneakily delete a list: test'), 2)

    def test_rmlist_unknown_list_and_bad_requests(self):
        self.allow_errors = True
        res = self.request('rmlist', 'nosuch')
        self.assertEqual(res.status, 404)
        self.assert_text('No such list <em>nosuch</em>', res)
        self.assertEqual(self.error_lines(),
                         ['rmlist: No such list "nosuch": '])
        res = self.request('rmlist')
        self.assert_text('Bad URL specification', res)
        self.assertEqual(self.error_lines()[-1],
                         'Bad URL specification: []')
        self.create_list('test', password=ADMIN_PW)
        res = self.request('rmlist', 'test', method='POST',
                           params=[('doit', 'x'), ('password', ADMIN_PW)],
                           extra_env={'CONTENT_TYPE': 'text/plain'})
        self.assertEqual(res.status, 400)
        self.assert_text('Invalid options to CGI script.', res)
        self.assertTrue(self.state()['lists'])

    def test_rmlist_name_is_case_insensitive(self):
        self.make_list()
        res = self.remove('TEST')
        self.assert_text('You have successfully deleted', res)
        self.assertFalse(self.state()['lists'])

    def test_rmlist_invalid_delarchives_means_no(self):
        self.make_archived_list()
        res = self.remove(delarchives='yes')
        self.assert_text('You have successfully deleted', res)
        self.assertTrue(self.state()['private'])



class MtaCgiTest(CreateBase):
    """The MTA hooks the create and rmlist CGIs run (bin/newlist and
    bin/rmlist in test_bin_admin and test_mta_postfix)."""

    SITE_OWNER = 'mailman-owner@' + HOST

    def setUp(self):
        super(MtaCgiTest, self).setUp()
        self.env['MMTEST_OWNERS_CAN_DELETE_THEIR_OWN_LISTS'] = '1'

    def remove(self, listname='newlist'):
        res = self.request('rmlist', listname, method='POST',
                           params=[('doit', 'Delete this list'),
                                   ('password', 'listpw')])
        self.assert_text('You have successfully deleted the mailing list',
                         res)

    def test_manual_mta_asks_the_site_owner(self):
        # With MTA = 'Manual' the CGIs cannot change the aliases: they mail
        # the entries to the site owner, to be added or removed.
        self.env['MMTEST_MTA'] = 'Manual'
        res = self.create()
        self.assert_text('You have successfully created the mailing list',
                         res)
        msgs = self.sent()
        self.assertEqual(sorted(m.rcpttos for m in msgs),
                         sorted([[NEWLIST_OWNER], [self.SITE_OWNER]]))
        self.assert_delivered_golden('cgi_other_mta_manual_create',
                                     self.only(msgs, self.SITE_OWNER))
        self.remove()
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[self.SITE_OWNER]])
        self.assert_delivered_golden('cgi_other_mta_manual_remove', msgs[0])
        self.assertFalse(os.path.exists(os.path.join(env.VAR, 'data',
                                                     'aliases')))

    def test_postfix_mta_updates_the_aliases(self):
        # With MTA = 'Postfix' the CGIs update the alias file as the
        # command-line tools do; nobody is asked.
        fake = os.path.join(env.SRC, 'tests', 'mmtest', 'fakepostfix.py')
        self.env['MMTEST_MTA'] = 'Postfix'
        self.env['MMTEST_POSTFIX_ALIAS_CMD'] = '%s %s postalias' % (
            env.PYTHON, fake)
        self.env['MMTEST_POSTFIX_LOG'] = os.path.join(env.VAR,
                                                      'postfix-calls')
        aliases = os.path.join(env.VAR, 'data', 'aliases')
        self.create()
        self.assertEqual([m.rcpttos for m in self.sent()], [[NEWLIST_OWNER]])
        with open(aliases, 'rb') as f:
            self.assertIn(b'\n# STANZA START: newlist\n', f.read())
        self.remove()
        self.assertEqual(self.sent(), [])
        with open(aliases, 'rb') as f:
            self.assertNotIn(b'newlist', f.read())
        with io.open(os.path.join(env.VAR, 'postfix-calls'),
                     encoding='utf-8') as f:
            self.assertEqual(f.read().count(u'postalias '), 2)


MEMBER_PW = 'memberpw'
ARTICLE = '2024-January/000000.html'



class PrivateTest(CreateBase):
    """The private archive CGI: archive pages behind a login."""

    def setUp(self):
        super(PrivateTest, self).setUp()
        self.env['TZ'] = 'UTC'
        self.env['MMTEST_CLOBBER_DATE_POLICY'] = '0'
        self.create_list('test', password=ADMIN_PW, archive_private=1)
        self.subscribe('test', MEMBER)
        self.set_member_password('test', MEMBER, MEMBER_PW)
        msgs = self.flow('test', self.raw(
            u'Archived text', sender=MEMBER, to='test@' + HOST,
            subject=u'Archive me'))
        self.assertEqual([m.rcpttos for m in msgs], [[MEMBER]])
        self.smtp.clear()
        self.assertTrue(os.path.exists(os.path.join(
            env.VAR, 'archives', 'private', 'test', ARTICLE)))

    def fetch(self, path=ARTICLE, cookies=None, params=None,
              method='POST', listname='test'):
        return self.request('private', '%s/%s' % (listname, path),
                            method=method, params=params, cookies=cookies)

    def login(self, username=MEMBER, password=MEMBER_PW, path=ARTICLE):
        return self.fetch(path, params=[('username', username),
                                        ('password', password),
                                        ('submit', 'Let me in...')])

    def test_private_archive_login_and_file(self):
        # Without a login: the login page, not the article.
        res = self.fetch(method='GET')
        self.assertEqual(res.status, 200)
        self.assertEqual(res.header('Content-type'),
                         'text/html; charset=us-ascii')
        self.assert_login_page_of_private(res)
        self.assert_no_text('Archived text', res)
        self.assert_page_golden('other_private_login', res)
        # A wrong password is a 401 with the login page again.
        res = self.login(password='wrong')
        self.assertEqual(res.status, 401)
        self.assert_no_text('Archived text', res)
        self.assert_page_golden('other_private_login_wrong_password', res)
        self.assertIn('Authorization failed (private): user=%s: list=test: '
                      'remote=127.0.0.1' % MEMBER, self.log('security'))
        # A member logs in and gets the article.
        res = self.login()
        self.assertEqual(res.status, 200)
        self.assertEqual(res.header('Content-type'), 'text/html')
        self.assert_text('Archived text', res)
        self.assert_text('<TITLE> [Test] Archive me', res)
        self.assertEqual(list(res.cookies),
                         ['test+user+member--at--example.com'])
        cookies = res.cookies
        # The cookie alone is enough for the next page ...
        again = self.fetch(cookies=cookies, method='GET')
        self.assertEqual(again.body, res.body)
        index = self.fetch('2024-January/', cookies=cookies, method='GET')
        self.assert_text('Archive me', index)
        # ... but not for another user's, nor for a changed one.
        forged = dict((k.replace('member', 'other'), v)
                      for k, v in cookies.items())
        res = self.fetch(cookies=forged, method='GET')
        self.assert_login_page_of_private(res)
        self.assert_no_text('Archived text', res)

    def assert_login_page_of_private(self, res):
        form = self.form(res)
        self.assertEqual(sorted(form['fields']), ['password', 'username'])
        self.assertTrue(form['action'].endswith('private/test/' + ARTICLE)
                        or form['action'].endswith('private/test/'),
                        form['action'])

    def test_private_other_users_and_roles(self):
        self.assert_ok(self.run_bin('mmsitepass', SITE_PW))
        cookies = self.admin_login('test', ADMIN_PW)
        self.change('passwords', {'newmodpw': u'modpw',
                                  'confirmmodpw': u'modpw'}, cookies)
        # The list administrator, the moderator and the site administrator
        # log in with no user name; a member's name with someone else's
        # password and a non-member do not.
        for name, params in [
                ('admin', [('password', ADMIN_PW)]),
                ('moderator', [('password', 'modpw')]),
                ('site', [('password', SITE_PW)]),
                ('admin with a name', [('username', STRANGER),
                                       ('password', ADMIN_PW)]),
                ('member', [('username', MEMBER),
                            ('password', MEMBER_PW)]),
                ('member by case', [('username', 'Member@EXAMPLE.com'),
                                    ('password', MEMBER_PW)])]:
            res = self.fetch(params=params + [('submit', 'x')])
            self.assertEqual(res.status, 200, name)
            self.assert_text('Archived text', res)
            self.assertTrue(res.cookies, name)
        for name, params in [
                ('nobody', []),
                ('no password', [('username', MEMBER), ('password', '')]),
                ('non-member', [('username', STRANGER),
                                ('password', MEMBER_PW)]),
                ('member with the site password', [('username', MEMBER),
                                                   ('password', 'x')]),
                ('moderator password as user', [('username', STRANGER),
                                                ('password', 'wrong')])]:
            res = self.fetch(params=params + [('submit', 'x')])
            self.assert_no_text('Archived text', res)
            self.assertEqual(res.cookies, {}, name)
        # Credentials in a GET query string work too.
        res = self.fetch(method='GET', params=[('username', MEMBER),
                                               ('password', MEMBER_PW)])
        self.assert_text('Archived text', res)

    def test_private_pages_of_the_archive(self):
        res = self.login(path='')
        self.assertEqual(res.status, 200)
        cookies = res.cookies
        # Directories are served as their index.html; the login page of a
        # directory has a slash at the end of its action.
        self.assert_text('Test Archives', res)
        login = self.fetch('2024-January', method='GET')
        self.assertTrue(self.form(login)['action'].endswith(
            'private/test/2024-January/'))
        for path, ctype in [('2024-January/thread.html', 'text/html'),
                            ('2024-January/', 'text/html'),
                            ('2024-January', 'text/html')]:
            res = self.fetch(path, cookies=cookies, method='GET')
            self.assertEqual(res.status, 200, path)
            self.assertEqual(res.header('Content-type'), ctype, path)
            self.assert_text('Archive me', res)

    def test_private_text_archive_and_mbox(self):
        cookies = self.login().cookies
        # The nightly job compresses the text archive next to the original;
        # when only the .gz is left the CGI finds it when asked for the
        # .txt.
        txt = '2024-January.txt'
        path = os.path.join(env.VAR, 'archives', 'private', 'test', txt)
        self.assertTrue(os.path.exists(path))
        plain = self.fetch(txt, cookies=cookies, method='GET')
        self.assertEqual(plain.header('Content-type'), 'text/plain')
        self.assert_text('Archived text', plain)
        self.assert_ok(self.run_cron('nightly_gzip', 'test'))
        self.assertTrue(os.path.exists(path + '.gz'))
        os.remove(path)
        zipped = self.fetch(txt, cookies=cookies, method='GET')
        self.assertEqual(zipped.header('Content-type'), 'text/plain')
        self.assertEqual(zipped.body, plain.body)

    def mbox_request(self, cookies=None, listname='test'):
        return self.request('private', '%s.mbox/%s.mbox' % (
            listname, listname), cookies=cookies)

    def test_private_mbox(self):
        # The mbox is served as text, with the login of the list.  (The
        # list name must be short enough: see the next test.)
        self.create_list('longerlistname', password=ADMIN_PW)
        cookies = self.login().cookies
        mbox = self.mbox_request(cookies)
        self.assertEqual(mbox.status, 200)
        self.assertEqual(mbox.header('Content-type'), 'text/plain')
        self.assertTrue(mbox.body.startswith(b'From '))
        self.assert_text('Archived text', mbox)
        self.assert_text('Subject: [Test] Archive me', mbox)
        # Without a login it is a login page whose action is the same URL.
        res = self.mbox_request()
        self.assert_no_text('Archived text', res)
        self.assertEqual(self.form(res)['action'],
                         'http://localhost.localdomain/mailman/private/'
                         'test.mbox/test.mbox')
        # A mbox file of another name than the list's is not served: the
        # name stays "test.mbox", which is no list.
        self.allow_errors = True
        res = self.request('private', 'test.mbox/longerlistname.mbox',
                           cookies=cookies)
        self.assertEqual(res.status, 404)
        self.assert_no_text('Archived text', res)
        self.assertEqual(self.error_lines(),
                         ['private: No such list "test.mbox": '])

    def test_private_mbox_is_copied_not_held_in_memory(self):
        # A big mbox goes out as the bytes it holds, 8-bit ones too,
        # without the CGI holding it in memory (Python 2 held it once,
        # which the peak here would show as well).
        self.create_list('longerlistname', password=ADMIN_PW)
        cookies = self.login().cookies
        path = os.path.join(env.VAR, 'archives', 'private', 'test.mbox',
                            'test.mbox')
        line = b'Gr\xfc\xdfe \xe2\x82\xac ' + b'x' * 50 + b'\n'
        with open(path, 'ab') as fp:
            for _ in range(64 * 1024 * 1024 // len(line)):
                fp.write(line)
        # Not read into this process: ru_maxrss counts the peak of the
        # process forked from it, before its exec, as well.
        expected = hashlib.sha256()
        with open(path, 'rb') as fp:
            for chunk in iter(lambda: fp.read(65536), b''):
                expected.update(chunk)
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        maxrss = os.path.join(tmp, 'maxrss')
        self.env['MMTEST_MAXRSS_FILE'] = maxrss
        mbox = self.mbox_request(cookies)
        self.assertEqual(mbox.status, 200)
        self.assertEqual(mbox.header('Content-type'), 'text/plain')
        self.assertEqual(hashlib.sha256(mbox.body).hexdigest(),
                         expected.hexdigest(), 'the mbox was changed')
        with open(maxrss) as fp:
            peak = int(fp.read()) * 1024
        self.assertLess(peak, 64 * 1024 * 1024)

    def test_private_mbox_of_the_longest_list_name_is_not_found(self):
        # GetPathPieces cuts the first part of the path to the length of
        # the longest list name, so "test.mbox" (9 characters) is cut to
        # "test.mb..." where the longest list is "mailman" (see the bugs
        # file, entry 'Private archive mbox download fails for the longest
        # list name').
        self.allow_errors = True
        cookies = self.login().cookies
        res = self.mbox_request(cookies)
        self.assertEqual(res.status, 404)
        self.assert_text('No such list <em>test.mb...</em>', res)
        self.assertEqual(self.error_lines(),
                         ['private: No such list "test.mb...": '])
        self.assertIn('Hostile listname: listname=test.mbox: '
                      'remote=127.0.0.1', self.log('mischief'))

    @unittest.expectedFailure
    def test_private_mbox_of_the_longest_list_name_is_served(self):
        # See KNOWN-BUGS, entry 'Private archive mbox download fails
        # for the longest list name'.
        self.allow_errors = True
        cookies = self.login().cookies
        mbox = self.mbox_request(cookies)
        self.assertEqual(mbox.status, 200)
        self.assert_text('Archived text', mbox)

    def test_private_hostile_and_missing_paths(self):
        self.allow_errors = True
        cookies = self.login().cookies
        for path in ('../lists/test/config.pck', '2024-January/../../test',
                     './2024-January/000001.html'):
            res = self.fetch(path, cookies=cookies, method='GET')
            self.assert_text('Private archive - "./" and "../" not allowed '
                             'in URL.', res)
            self.assert_no_text('Archived text', res)
        self.assertEqual(self.log('mischief').count(
            'Private archive hostile path'), 3)
        self.assertIn('Private archive hostile path: /test/../lists/test/'
                      'config.pck', self.log('mischief'))
        # A missing file is a 404 after the login.
        res = self.fetch('2024-January/999999.html', cookies=cookies,
                         method='GET')
        self.assertEqual(res.status, 404)
        self.assert_text('Private archive file not found', res)
        self.assertIn('Private archive file not found: ',
                      self.error_lines()[-1])
        self.assertTrue(self.error_lines()[-1].endswith(
            'archives/private/test/2024-January/999999.html'))
        # Without a login the existence of a file is not told.
        res = self.fetch('2024-January/999999.html', method='GET')
        self.assertEqual(res.status, 200)
        self.assert_no_text('not found', res)

    def test_private_unknown_list_and_no_list(self):
        self.allow_errors = True
        res = self.fetch(listname='nosuch', method='GET')
        self.assertEqual(res.status, 404)
        self.assert_text('No such list <em>nosuch</em>', res)
        self.assertEqual(self.error_lines(),
                         ['private: No such list "nosuch": '])
        res = self.request('private')
        self.assert_text('You must specify a list.', res)
        res = self.request('private', 'test', method='POST',
                           params=[('username', MEMBER),
                                   ('password', MEMBER_PW)],
                           extra_env={'CONTENT_TYPE': 'text/plain'})
        self.assertEqual(res.status, 400)
        self.assert_text('Invalid options to CGI script.', res)

    def test_private_password_reminder(self):
        # The "remind" button of the login page mails a member's password.
        res = self.fetch(params=[('username', MEMBER),
                                 ('login-remind', 'Remind')])
        self.assertIn('your password has been emailed to you.',
                      self.squashed(res))
        self.assert_no_text('Archived text', res)
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[MEMBER]])
        self.assertIn(MEMBER_PW.encode('ascii'), msgs[0].data)
        self.assert_delivered_golden('cgi_other_private_reminder', msgs[0])
        # A non-member gets the same answer and no mail; the attempt is
        # logged where rosters are private.
        res = self.fetch(params=[('username', STRANGER),
                                 ('login-remind', 'Remind')])
        self.assertIn('your password has been emailed to you.',
                      self.squashed(res))
        self.assertEqual(self.sent(), [])
        self.configure('test', private_roster=2)
        self.fetch(params=[('username', STRANGER),
                           ('login-remind', 'Remind')])
        self.assertIn('Reminder attempt of non-member w/ private rosters: '
                      + STRANGER, self.log('mischief'))
        # Without an address it asks for one.
        res = self.fetch(params=[('login-remind', 'Remind')])
        self.assertIn('Please enter your email address', self.squashed(res))
        self.assertEqual(self.sent(), [])



class AdminDBMoreTest(AdminDBBase):
    def summary(self, cookies):
        res = self.admindb(cookies)
        self.assertEqual(res.status, 200)
        return res

    def senders_in_order(self, res):
        return re.findall(r'<strong>From:</strong>([^<]+)<', res.text)

    def hold_three(self):
        """Posts held in this order: STRANGER, OTHER_STRANGER, STRANGER."""
        self.hold_post(sender=STRANGER, subject=u'First')
        time.sleep(0.01)
        self.hold_post(sender=OTHER_STRANGER, subject=u'Second')
        time.sleep(0.01)
        self.hold_post(sender=STRANGER, subject=u'Third')

    def test_summary_without_sort_buttons(self):
        cookies = self.make_list()
        self.hold_three()
        res = self.summary(cookies)
        self.assert_no_text('Show this list grouped/sorted by', res)
        # Grouped by sender, the senders sorted.
        self.assertEqual(self.senders_in_order(res),
                         [OTHER_STRANGER, STRANGER])

    def test_summary_sort_buttons(self):
        orders = {
            # 1: grouped by sender, sorted by sender
            '1': [OTHER_STRANGER, STRANGER],
            # 2: grouped by sender, sorted by the time of the first post
            '2': [STRANGER, OTHER_STRANGER],
            # 3: not grouped, sorted by time
            '3': [STRANGER, OTHER_STRANGER, STRANGER],
        }
        cookies = self.make_list()
        self.hold_three()
        for default in sorted(orders):
            self.env['MMTEST_DISPLAY_HELD_SUMMARY_SORT_BUTTONS'] = default
            res = self.summary(cookies)
            self.assert_text('Show this list grouped/sorted by', res)
            self.assertEqual(self.form(res)['fields']['summary_sort'],
                             default)
            self.assertEqual(self.senders_in_order(res), orders[default],
                             default)
        self.assert_page_golden('other_admindb_sorted_by_time', res,
                                mask=[(r'(?<=<td>)\w{3} \w{3} [ \d]\d '
                                       r'\d\d:\d\d:\d\d \d{4}(?=</td>)',
                                       '<DATE>')])
        # The choice made on the page is kept for the page that answers
        # the form.
        self.env['MMTEST_DISPLAY_HELD_SUMMARY_SORT_BUTTONS'] = '1'
        res = self.send_form(self.summary(cookies), {'summary_sort': '2'},
                             cookies)
        self.assertEqual(self.senders_in_order(res),
                         [STRANGER, OTHER_STRANGER])
        self.assertEqual(len(self.held_files()), 3)

    def test_sender_action_skips_posts_held_after_the_page(self):
        cookies = self.make_list()
        self.hold_post(subject=u'Seen')
        page = self.summary(cookies)
        self.hold_post(subject=u'Not seen')
        self.send_form(page, {sender_field('senderaction', STRANGER): '1'},
                       cookies)
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[MEMBER]])
        self.assertIn(b'Subject: [Test] Seen', msgs[0].data)
        res = self.summary(cookies)
        self.assert_text('Not seen', res)
        self.assertEqual(len(self.held_files()), 1)

    def test_bogus_sender_action_defers(self):
        cookies = self.make_list()
        self.hold_post()
        res = self.send_form(self.summary(cookies),
                             {sender_field('senderaction', STRANGER): 'x'},
                             cookies)
        self.assert_text('Database Updated...', res)
        self.assertEqual(len(self.held_files()), 1)
        self.assertEqual(self.sent(), [])

    def test_sender_filters_refuse_an_invalid_sender(self):
        # A post from an address Mailman's own check refuses can be held;
        # adding it to a filter or banning it is refused, once for each
        # box.
        cookies = self.make_list()
        sender = 'joe@localhost'
        self.hold_post(sender=sender)
        res = self.send_form(self.summary(cookies), {
            sender_field('senderfilterp', sender): '1',
            sender_field('senderfilter', sender): '6',
            sender_field('senderbanp', sender): '1'}, cookies)
        self.assertEqual(
            res.text.count("'joe@localhost': Bad/Invalid email address"), 2)
        self.assert_page_golden('other_admindb_invalid_sender', res)
        config = self.list_config('test')
        self.assertEqual(config['accept_these_nonmembers'], [])
        self.assertEqual(config['ban_list'], [])

    def test_clear_moderation_of_a_non_member(self):
        cookies = self.make_list()
        self.hold_post()
        res = self.send_form(self.summary(cookies), {
            sender_field('senderclearmodp', STRANGER): '1'}, cookies)
        self.assert_text('Database Updated...', res)
        self.assertEqual(self.members('test'), [MEMBER])

    def test_post_handled_elsewhere_after_the_page(self):
        cookies = self.make_list()
        self.hold_post()
        page = self.admindb(cookies, 'details=all')
        self.assertIn('1', self.form(page)['fields'])
        held = os.path.join(env.VAR, 'data', self.held_files()[0])
        self.assert_ok(self.run_bin('discard', '-q', held))
        res = self.send_form(page, {'1': '1'}, cookies)
        self.assert_text('Database Updated...', res)
        self.assertEqual(self.sent(), [])

    def test_details_of_non_text_and_unknown_charset_posts(self):
        cookies = self.make_list()
        self.hold_post(subject=u'Binary', body=b'\x00\x01\x02\n',
                       ctype=u'application/octet-stream')
        self.hold_post(sender=OTHER_STRANGER, subject=u'Unknown charset',
                       body=b'caf\xe9\n',
                       ctype=u'text/plain; charset="x-unknown"')
        res = self.admindb(cookies, 'details=all')
        self.assertEqual(res.status, 200)
        self.assert_text('Binary', res)
        self.assert_text('Unknown charset', res)
        # The body that cannot be decoded is shown as it is.
        self.assertIn(b'caf\xe9', res.body)
        self.assertEqual(self.error_lines(), [])

    def test_repeated_unsubscription_requests_shown_once(self):
        cookies = self.make_list()
        self.request_unsubscription()
        self.request_unsubscription()
        self.assertEqual(self.requests().count(MEMBER), 2)
        res = self.summary(cookies)
        self.assertEqual(res.text.count('<td>%s<br>' % MEMBER), 1)
        # Showing the page dropped the second request.
        self.assertEqual(self.requests().count(MEMBER), 1)



class CreateMoreTest(CreateBase):
    def test_numbers_that_are_not_numbers(self):
        # autogen, notify and moderate fall back to their defaults: no
        # generated password, no notice, the site's moderation default.
        res = self.create(autogen=u'x', notify=u'x', moderate=u'x')
        self.assertIsNone(self.error_of(res))
        self.assertEqual(self.lists(), ['mailman', 'newlist'])
        self.assertEqual(self.sent(), [])
        self.assertEqual(
            self.list_config('newlist')['default_member_moderation'], 0)
        # The form shown again after an error does the same.
        res = self.create(listname=u'other', confirm=u'wrong', autogen=u'x',
                          notify=u'x', moderate=u'x')
        self.assertEqual(self.error_of(res),
                         u'Initial list passwords do not match')
        fields = self.form(res)['fields']
        self.assertEqual((fields['autogen'], fields['notify'],
                          fields['moderate']), ('0', '1', '0'))

    def test_unknown_virtual_host(self):
        res = self.request('create', method='POST',
                           params=self.form_params(),
                           extra_env={'HTTP_HOST': 'unknown.example.org',
                                      'SERVER_NAME': 'unknown.example.org'})
        self.assertEqual(self.error_of(res),
                         u'Unknown virtual host: unknown.example.org')
        self.assert_page_golden('other_create_unknown_host', res)
        self.assertEqual(self.lists(), ['mailman'])
