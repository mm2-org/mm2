# -*- coding: utf-8 -*-
"""Queue/MaildirRunner: mail that the MTA delivers to var/qfiles/maildir.

With USE_MAILDIR the MTA writes every message for a list into one maildir
instead of running scripts/post and friends; MaildirRunner moves each file
of maildir/new to maildir/cur, works out the list and the sub-address from
the Delivered-To:, Envelope-To: and Apparently-To: headers and queues the
message where the matching script would have.  A file it cannot place is
left in cur/ as <name>:1,X with a line in var/logs/error.

The runner is not in the default QRUNNERS, so drain() (qrunner -r All)
does not run it; the tests run it with "qrunner -r Maildir -o", which works
whatever USE_MAILDIR says (that setting only changes the aliases the MTA
modules write).  Queue entries are read with bin/dumpdb.
"""
from __future__ import print_function

import ast
import io
import os
import re
import shutil
import unittest

from mmtest import env
from mmtest.bounces import BOUNCES, rewrite, sample_bytes
from mmtest.case import MailmanTestCase
from mmtest.compat import to_bytes, to_text
from mmtest.mailflow import HOST, MailFlowMixin
from mmtest.normalize import normalize_message

MAILDIR = os.path.join(env.VAR, 'qfiles', 'maildir')
NEW = os.path.join(MAILDIR, 'new')
CUR = os.path.join(MAILDIR, 'cur')
SENDER = 'sender@example.com'
MEMBER = 'member@example.com'
OWNER = 'owner@example.com'
# What every entry the runner queues carries besides what the routing adds.
VOLATILE = ('received_time', 'version', '_parsemsg')



class MaildirBase(MailFlowMixin, MailmanTestCase):
    def setUp(self):
        super(MaildirBase, self).setUp()
        self.fresh()

    def fresh(self, setup=None):
        """A fresh var/ with the list "test" and an empty maildir."""
        env.reset_var()
        self.create_list('test', owner=OWNER)
        os.makedirs(NEW)
        os.makedirs(CUR)
        if setup is not None:
            setup()

    def raw_to(self, rcpt, header='Delivered-To', body=u'hello\n',
               subject=u'Hello', sender=SENDER):
        """A message as the MTA would write it into the maildir, with the
        recipient in ``header`` (the MTA's delivery header) on top."""
        return to_bytes(u'%s: %s\n' % (header, rcpt)) + self.raw(
            body, sender=sender, to=rcpt, subject=subject)

    def deliver(self, name, raw):
        with io.open(os.path.join(NEW, name), 'wb') as fp:
            fp.write(raw)

    def run_maildir(self):
        res = self.run_bin('qrunner', '-r', 'Maildir', '-o')
        self.assert_ok(res)
        return res

    def maildir(self):
        """(sorted names in new/, sorted names in cur/)"""
        return (sorted(os.listdir(NEW)) if os.path.isdir(NEW) else None,
                sorted(os.listdir(CUR)) if os.path.isdir(CUR) else None)

    def entry(self, queue):
        """(message text, metadata) of the one entry of ``queue``; the
        metadata without the keys every entry has."""
        names = self.queue(queue)
        self.assertEqual(len(names), 1, '%s: %r' % (queue, names))
        res = self.run_bin('dumpdb', os.path.join(env.VAR, 'qfiles', queue,
                                                  names[0]))
        self.assert_ok(res)
        msg, data = re.match(
            r'(?s)\[----- start pickle file -----\]\n'
            r'<----- start object 1 ----->\n(.*)\n'
            r'<----- start object 2 ----->\n(.*)\n'
            r'\[----- end pickle file -----\]\n$', res.out).groups()
        data = ast.literal_eval(data)
        for key in VOLATILE:
            del data[key]
        return msg, data

    def queued(self):
        """{queue: number of entries} of the queues that are not empty."""
        found = {}
        for name in ('in', 'bounces', 'commands', 'virgin', 'out'):
            if self.queue(name):
                found[name] = len(self.queue(name))
        return found

    def clear_queue(self, queue):
        for name in self.queue(queue):
            os.remove(os.path.join(env.VAR, 'qfiles', queue, name))

    def error_lines(self):
        """The messages of var/logs/error, without the time stamps."""
        return [re.sub(r'^.*? \(\d+\) ', u'', l).replace(env.PREFIX,
                                                         u'<PREFIX>')
                for l in self.log('error').splitlines()]



class RoutingTest(MaildirBase):
    OWNER_DATA = {
        'listname': 'test', 'toowner': 1,
        'envsender': 'mailman-bounces@' + HOST,
        'pipeline': ['SpamDetect', 'Replybot', 'OwnerRecips', 'ToOutgoing'],
    }
    # sub-address: (queue, metadata besides the list name)
    ROUTES = [
        ('', 'in', {'tolist': 1}),
        ('-bounces', 'bounces', {}),
        ('-admin', 'bounces', {}),
        ('-confirm', 'commands', {'toconfirm': 1}),
        ('-join', 'commands', {'tojoin': 1}),
        ('-subscribe', 'commands', {'tojoin': 1}),
        ('-leave', 'commands', {'toleave': 1}),
        ('-unsubscribe', 'commands', {'toleave': 1}),
        ('-request', 'commands', {'torequest': 1}),
    ]

    def check_route(self, rcpt, queue, data, header='Delivered-To'):
        subject = u'for %s' % rcpt
        self.deliver('msg', self.raw_to(rcpt, header=header,
                                        subject=subject))
        self.run_maildir()
        # The file is gone from new/ and from cur/.
        self.assertEqual(self.maildir(), ([], []), rcpt)
        self.assertEqual(self.queued(), {queue: 1}, rcpt)
        msg, got = self.entry(queue)
        self.assertEqual(got, data, rcpt)
        # The message itself is queued as delivered, headers and all.
        self.assertIn(u'%s: %s\n' % (header, rcpt), msg)
        self.assertIn(u'Subject: %s\n' % subject, msg)
        self.assertTrue(msg.endswith(u'\nhello\n'), msg)
        self.clear_queue(queue)

    def test_each_sub_address(self):
        for suffix, queue, extra in self.ROUTES:
            data = {'listname': 'test'}
            data.update(extra)
            self.check_route('test%s@%s' % (suffix, HOST), queue, data)

    def test_owner(self):
        # -owner goes through the owner pipeline of qfiles/in, with the site
        # list's bounces address as the envelope sender.
        self.check_route('test-owner@' + HOST, 'in', self.OWNER_DATA)

    def test_domain_is_not_looked_at(self):
        # Only the local part counts, whatever the host.
        self.check_route('test-request@lists.example.org', 'commands',
                         {'listname': 'test', 'torequest': 1})

    def test_verp_bounce_address(self):
        # A VERPed bounce address, test-bounces+<member>@host.
        self.check_route('test-bounces+member=example.com@' + HOST,
                         'bounces', {'listname': 'test'})

    def test_plus_address_of_the_list(self):
        self.check_route('test+extra@' + HOST, 'in',
                         {'listname': 'test', 'tolist': 1})

    def test_unknown_suffix_is_part_of_the_list_name(self):
        # test-digest is not a known sub-address, so the list name would be
        # "test-digest": not a list here.
        self.deliver('msg', self.raw_to('test-digest@' + HOST))
        self.allow_errors = True
        self.run_maildir()
        self.assertEqual(self.maildir(), ([], ['msg:1,X']))
        self.assertEqual(self.queued(), {})

    def test_envelope_to_and_apparently_to(self):
        self.check_route('test-join@' + HOST, 'commands',
                         {'listname': 'test', 'tojoin': 1},
                         header='Envelope-To')
        self.check_route('test-leave@' + HOST, 'commands',
                         {'listname': 'test', 'toleave': 1},
                         header='Apparently-To')

    def test_header_precedence(self):
        # Delivered-To: is read first, then Envelope-To:, then
        # Apparently-To:, whatever their order in the message; within each,
        # the order of the message.  The first address of an existing list
        # wins; addresses that are not list addresses, or name another
        # list, are skipped.
        raw = to_bytes(
            u'Apparently-To: test@%(h)s\n'
            u'Envelope-To: test-leave@%(h)s\n'
            u'Delivered-To: someone@example.org\n'
            u'Delivered-To: nosuch-request@%(h)s\n'
            u'Delivered-To: <>\n'
            u'Delivered-To: test-join@%(h)s\n'
            u'Delivered-To: test-request@%(h)s\n' % {'h': HOST}) + \
            self.raw(u'hello\n')
        self.deliver('msg', raw)
        self.run_maildir()
        self.assertEqual(self.maildir(), ([], []))
        self.assertEqual(self.entry('commands')[1],
                         {'listname': 'test', 'tojoin': 1})
        self.clear_queue('commands')
        # Without a Delivered-To: for a list, Envelope-To: decides.
        self.deliver('msg', re.sub(br'(?m)^Delivered-To: test-.*\n', b'',
                                   raw))
        self.run_maildir()
        self.assertEqual(self.entry('commands')[1],
                         {'listname': 'test', 'toleave': 1})

    def test_several_files_in_one_run(self):
        self.deliver('1', self.raw_to('test@' + HOST))
        self.deliver('2', self.raw_to('test-request@' + HOST))
        self.deliver('3', self.raw_to('test-bounces@' + HOST))
        self.run_maildir()
        self.assertEqual(self.maildir(), ([], []))
        self.assertEqual(self.queued(),
                         {'in': 1, 'commands': 1, 'bounces': 1})



class NotForAListTest(MaildirBase):
    """What the runner cannot place stays in cur/ as <name>:1,X."""
    def setUp(self):
        super(NotForAListTest, self).setUp()
        self.allow_errors = True

    def check_rejected(self, raw, log):
        self.deliver('msg', raw)
        self.run_maildir()
        self.assertEqual(self.maildir(), ([], ['msg:1,X']))
        self.assertEqual(self.queued(), {})
        self.assertEqual(self.error_lines(), [log])
        with io.open(os.path.join(CUR, 'msg:1,X'), 'rb') as fp:
            self.assertEqual(fp.read(), raw)

    NOT_FOR_A_LIST = (u'Message apparently not for any list: '
                      u'<PREFIX>/var/qfiles/maildir/cur/msg:1,X')

    def test_unknown_list(self):
        self.check_rejected(self.raw_to('nosuch@' + HOST),
                            self.NOT_FOR_A_LIST)

    def test_other_headers_are_not_read(self):
        # X-Original-To: (Postfix) and To: name the list, but are not read.
        self.check_rejected(
            self.raw_to('test@' + HOST, header='X-Original-To'),
            self.NOT_FOR_A_LIST)

    def test_no_recipient_headers(self):
        self.check_rejected(self.raw(u'hello\n'), self.NOT_FOR_A_LIST)

    def test_empty_file(self):
        self.check_rejected(b'', self.NOT_FOR_A_LIST)

    def test_address_without_domain(self):
        # The local part must be followed by @ or +.
        self.check_rejected(self.raw_to('test'), self.NOT_FOR_A_LIST)

    def test_unparseable_address(self):
        self.check_rejected(self.raw_to('<>'), self.NOT_FOR_A_LIST)

    # See KNOWN-BUGS, "MaildirRunner does not route an address in upper
    # case".
    def test_upper_case_list_name(self):
        self.check_rejected(self.raw_to('TEST@' + HOST),
                            self.NOT_FOR_A_LIST)

    def test_upper_case_sub_address(self):
        self.check_rejected(self.raw_to('test-BOUNCES@' + HOST),
                            u'Unknown sub-queue: BOUNCES')

    @unittest.expectedFailure
    def test_upper_case_address_routed(self):
        self.deliver('1', self.raw_to('Test@' + HOST))
        self.deliver('2', self.raw_to('test-Bounces@' + HOST))
        self.run_maildir()
        self.assertEqual(self.maildir(), ([], []))
        self.assertEqual(self.queued(), {'in': 1, 'bounces': 1})
        self.assertEqual(self.error_lines(), [])

    def test_file_that_cannot_be_read(self):
        # Anything that fails while reading or queueing a file is logged
        # and leaves the file as <name>:1,X; the other files are processed.
        # A directory in new/ is renamed like a file, then fails to open.
        os.mkdir(os.path.join(NEW, 'dir'))
        self.deliver('msg', self.raw_to('test@' + HOST))
        self.run_maildir()
        self.assertEqual(self.maildir(), ([], ['dir:1,X']))
        self.assertTrue(os.path.isdir(os.path.join(CUR, 'dir:1,X')))
        self.assertEqual(self.queued(), {'in': 1})
        self.assertEqual(self.error_lines(), [
            u"[Errno 21] Is a directory: "
            u"'<PREFIX>/var/qfiles/maildir/cur/dir:1,P'"])

    def test_rejected_file_is_not_retried(self):
        # A file in cur/ is never looked at again; moved back to new/ once
        # the problem is fixed (here: the list now exists), it is processed.
        self.deliver('msg', self.raw_to('other@' + HOST))
        self.run_maildir()
        self.assertEqual(self.maildir(), ([], ['msg:1,X']))
        self.create_list('other', owner=OWNER)
        self.run_maildir()
        self.assertEqual(self.maildir(), ([], ['msg:1,X']))
        self.assertEqual(self.queued(), {})
        os.rename(os.path.join(CUR, 'msg:1,X'), os.path.join(NEW, 'msg'))
        self.run_maildir()
        self.assertEqual(self.maildir(), ([], []))
        self.assertEqual(self.entry('in')[1],
                         {'listname': 'other', 'tolist': 1})



class MaildirLayoutTest(MaildirBase):
    def test_no_maildir(self):
        # Before the MTA has delivered anything there is no maildir: the
        # runner does nothing and creates nothing.
        shutil.rmtree(MAILDIR)
        res = self.run_maildir()
        self.assertEqual((res.out, res.err), (u'', u''))
        self.assertFalse(os.path.exists(MAILDIR))

    def test_empty_maildir(self):
        res = self.run_maildir()
        self.assertEqual((res.out, res.err), (u'', u''))
        self.assertEqual(self.maildir(), ([], []))

    def test_no_cur_directory(self):
        # Moving a file into a missing cur/ fails with ENOENT, which the
        # runner takes for another runner having taken the file: the file
        # stays in new/, and nothing is logged.
        os.rmdir(CUR)
        self.deliver('msg', self.raw_to('test@' + HOST))
        res = self.run_maildir()
        self.assertEqual((res.out, res.err), (u'', u''))
        self.assertEqual(self.maildir(), (['msg'], None))
        self.assertEqual(self.queued(), {})

    def test_cur_is_not_a_directory(self):
        # Any other failure to move a file is logged and ends the runner
        # with the exception; the file stays in new/.
        os.rmdir(CUR)
        io.open(CUR, 'wb').close()
        self.deliver('msg', self.raw_to('test@' + HOST))
        self.allow_errors = True
        res = self.run_bin('qrunner', '-r', 'Maildir', '-o')
        self.assertEqual(res.rc, 1)
        self.assertIn(u'OSError: [Errno 20] Not a directory', res.err)
        self.assertEqual(sorted(os.listdir(NEW)), ['msg'])
        self.assertEqual(self.error_lines(), [
            u'Could not rename maildir file: '
            u'<PREFIX>/var/qfiles/maildir/new/msg'])



class SameAsScriptsTest(MaildirBase):
    """A message delivered to the maildir has the effect that it has when
    the MTA pipes it to the script of its address.  Each case runs twice on
    a fresh list, once through the script and once through the maildir,
    and compares what is mailed (and, for bounces, the bounce scores)."""

    def mailed(self):
        return sorted(
            (to_text(m.mailfrom), sorted(to_text(r) for r in m.rcpttos),
             normalize_message(m.data)) for m in self.smtp.messages)

    def both(self, suffix, script, raw, setup=None, state=None):
        rcpt = 'test%s@%s' % (suffix, HOST)
        raw = to_bytes(u'Delivered-To: %s\n' % rcpt) + raw
        results = []
        for how in ('script', 'maildir'):
            self.fresh(setup)
            self.smtp.clear()
            if how == 'script':
                self.assert_ok(self.post('test', raw, script=script))
            else:
                self.deliver('msg', raw)
                self.run_maildir()
                self.assertEqual(self.maildir(), ([], []))
            self.drain()
            results.append((self.mailed(), state() if state else None))
        self.assertEqual(results[0], results[1])
        return results[1][0]

    def add_member(self):
        self.subscribe('test', MEMBER)

    def test_post(self):
        mailed = self.both('', 'post', self.raw(u'to the list\n',
                                                sender=MEMBER),
                           setup=self.add_member)
        self.assertEqual([m[1] for m in mailed], [[MEMBER]])

    def test_request(self):
        mailed = self.both('-request', 'request',
                           self.raw(u'help\n', sender=SENDER))
        self.assertEqual([m[1] for m in mailed], [[SENDER]])

    def test_join(self):
        mailed = self.both('-join', 'join', self.raw(u'x\n', sender=SENDER))
        self.assertEqual([m[1] for m in mailed], [[SENDER]])

    def test_leave(self):
        mailed = self.both('-leave', 'leave', self.raw(u'x\n', sender=MEMBER),
                           setup=self.add_member)
        self.assertEqual([m[1] for m in mailed], [[MEMBER]])

    def test_owner(self):
        mailed = self.both('-owner', 'owner',
                           self.raw(u'for the owner\n', sender=SENDER))
        self.assertEqual([m[1] for m in mailed], [[OWNER]])

    def test_bounce(self):
        member = 'xxxxx@local.ie'
        raw = rewrite(sample_bytes('postfix_01.txt'), BOUNCES)
        self.both('-bounces', 'bounces', raw,
                  setup=lambda: self.subscribe('test', member),
                  state=self.bounce_info)
        self.assertEqual(list(self.bounce_info()), [member])

    def test_join_and_confirm(self):
        # The whole subscription through the maildir: the confirmation
        # goes to test-confirm+<cookie>.
        self.deliver('1', self.raw_to('test-join@' + HOST))
        self.run_maildir()
        conf = self.only(self.sent(), SENDER)
        cookie = self.confirm_cookie(conf)
        self.deliver('2', self.raw_to('test-confirm+%s@%s' % (cookie, HOST),
                                      subject=u'Re: confirm ' + cookie,
                                      body=u''))
        self.run_maildir()
        self.assertEqual(self.entry('commands')[1],
                         {'listname': 'test', 'toconfirm': 1})
        self.sent()
        self.assertEqual(self.members('test'), [SENDER])
