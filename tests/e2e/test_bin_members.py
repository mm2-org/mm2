# -*- coding: utf-8 -*-
"""Command-line tools for membership: add_members, remove_members,
sync_members, find_member, list_members, clone_member, change_pw,
reset_pw.py, list_owners, list_admins and list_lists.

Output of a tool that is longer than a few lines is compared with
tests/golden/bin/members_<scenario>.txt; mail the tools send (welcome and
goodbye messages, notifications to the owners) with
tests/golden/mail/bin_<scenario>[_<n>].txt.  State is read back with
list_members, bin/config_list -o and the withlist helpers of mmtest.wltools.

Locale.  The tools translate their messages into the language of the list
and convert them to the locale's charset (Mailman.i18n.tolocale), so
setUp pins LC_ALL to C.UTF-8; ``test_non_ascii_output_in_the_c_locale``
shows what the C locale gives.

Order.  list_members sorts its output, as do list_owners, list_lists and the
address order of find_member, so they are recorded as they are.  Orders that
come from dictionary iteration or the directory are compared as sorted sets
of lines instead: the lists of find_member (per address), of list_admins -a,
of list_owners -w without names, of remove_members --fromall, of clone_member
without -l, the addresses added and removed by sync_members and the passwords
of reset_pw -v.  Goldens of sync_members have one address of each kind.

Random values.  change_pw and reset_pw make passwords unless they are given
one.  Tests use explicit passwords where an option allows it; otherwise the
password is read from the output, shown to be the same in every place where
it appears (stdout, mail, and the stored password, checked through
bin/withlist) and masked in the goldens.

Bugs found here are in tests/KNOWN-BUGS.
"""
from __future__ import print_function

import email
import io
import os
import re
import unittest

from mmtest.clibase import CLIBase
from mmtest.compat import to_bytes, to_text

OWNER = 'owner@example.com'
A = 'a@example.com'
B = 'b@example.com'
C = 'c@example.com'
D = 'd@example.com'

# The tools that print their usage text with -h, and its first line.
USAGE_FIRST_LINES = {
    'add_members': 'Add members to a list from the command line.',
    'remove_members': 'Remove members from a list.',
    'sync_members':
        "Synchronize a mailing list's membership with a flat file.",
    'find_member': "Find all lists that a member's address is on.",
    'list_members': 'List all the members of a mailing list.',
    'clone_member': 'Clone a member address.',
    'change_pw': "Change a list's password.",
    'list_owners': 'List the owners of a mailing list, or all mailing lists.',
    'list_admins': 'List all the owners of a mailing list.',
    'list_lists': 'List all mailing lists.',
}

# The password of a member in a welcome message: an indented line of eight
# letters (Mailman.Utils.MakeRandomPassword gives MEMBER_PASSWORD_LENGTH
# lower-case letters).  Only that line is masked; mail_password() reads it so
# that tests can show it is the member's stored password.
MASK_PASSWORD = [(r'(?m)^( +)[a-z]{8}$', r'\1<PASSWORD>')]

# A password as the tools make them: ADMIN_PASSWORD_LENGTH (10) and
# MEMBER_PASSWORD_LENGTH (8) lower-case letters.
LIST_PW = re.compile(r'^[a-z]{10}$')
MEMBER_PW = re.compile(r'^[a-z]{8}$')



class MembersBase(CLIBase):
    golden_prefix = 'bin/members_'

    # -- files, commands ---------------------------------------------------

    def assert_usage_error(self, res, tool, message=None):
        """The tool printed its usage text and ``message`` (if any) on
        stderr and nothing on stdout, and exited with 1."""
        self.assertEqual(res.rc, 1, res.err)
        self.assertEqual(res.out, u'')
        self.assertTrue(res.err.startswith(USAGE_FIRST_LINES[tool]),
                        res.err[:200])
        if message is not None:
            self.assertEqual(res.err.rstrip(u'\n').split(u'\n')[-1], message)

    def transcript(self, *commands):
        """Run each command (a list of arguments after bin/<tool>, tool
        first; an exit code of 0 is expected unless the item is
        ``(rc, args)``) and return one text with the command line and the
        output of each, for a golden."""
        parts = []
        for command in commands:
            rc = 0
            if isinstance(command, tuple):
                rc, command = command
            res = self.run_bin(*command)
            self.assertEqual(res.rc, rc, '%s\n%s' % (command, res.err))
            self.assertEqual(res.err, u'', command)
            parts.append(u'$ %s\n%s' % (u' '.join(command), res.out))
        return u'\n'.join(parts)

    def mail_password(self, captured):
        """The password in a welcome message."""
        msg = email.message_from_bytes(captured.data)
        found = re.findall(r'(?m)^ +([a-z]{8})$', to_text(
            msg.get_payload(decode=True), msg.get_content_charset()))
        self.assertEqual(len(found), 1, captured.data)
        return found[0]

    def lines(self, res):
        return res.out.splitlines()

    # -- state -------------------------------------------------------------

    def member_lines(self, listname, *args):
        """Output lines of list_members, in the order printed."""
        res = self.run_ok('list_members', *(list(args) + [listname]))
        return self.lines(res)

    def stored_passwords(self, listname):
        """{member: password} read through bin/withlist."""
        res = self._withlist('member_passwords', listname)
        found = {}
        for line in res.out.splitlines():
            key, value = line.split('=', 1)
            found[key] = value
        return found

    def list_password_ok(self, listname, password):
        res = self._withlist('check_list_password', listname, password)
        return res.out.strip() == u'1'

    def owners(self, listname):
        return self.list_config(listname)['owner']



class AddMembersTest(MembersBase):
    def make_list(self, **attrs):
        return self.create_list('test', owner=OWNER, **attrs)

    def test_add_members_options(self):
        self.make_list()
        reg = self.write('reg.txt', u'a@example.com\n'
                         u'Bob B <b@example.com>\n\n  c@example.com  \n')
        dig = self.write('dig.txt', u'd@example.com\n')
        # Both files, welcome messages on, no notice to the owner.
        res = self.run_ok('add_members', '-r', reg, '-d', dig,
                          '-w', 'y', '-a', 'n', 'test')
        self.golden('add_members_main', res.out)
        self.assertEqual(self.members('test', 'regular'), [A, B, C])
        self.assertEqual(self.members('test', 'digest'), [D])
        self.assertEqual(self.member_lines('test', '-f'),
                         [A, 'Bob B <b@example.com>', C, D])
        self.assertEqual(self.member_info('test', B)['delivery'], 'ENABLED')
        welcome = self.sent()
        self.assert_each_delivered_golden(
            'bin_add_members_welcome', welcome, expect=4,
            mask=MASK_PASSWORD)
        stored = self.stored_passwords('test')
        for m in welcome:
            self.assertEqual(self.mail_password(m), stored[m.rcpttos[0]])
        self.assertEqual(
            sorted(r for m in welcome for r in m.rcpttos), [A, B, C, D])
        subjects = sorted(
            re.search(br'^Subject: (.*)$', m.data, re.M).group(1)
            for m in welcome)
        self.assertEqual(subjects.count(
            b'Welcome to the "Test" mailing list (Digest mode)'), 1)

        # -w n: no welcome message; -a y: a notice to the owners, listing
        # what happened to each address, including the problems.
        self.configure('test', ban_list=['banned@example.com'])
        notice = self.write(
            'notice.txt', u'a@example.com\ne@example.com\nbad address\n'
            u'banned@example.com\nf@exa_mple.com\n')
        res = self.run_ok('add_members', '-r', notice, '-w', 'n', '-a', 'y',
                          'test')
        self.golden('add_members_problems', res.out)
        self.assertEqual(self.members('test', 'regular'), [A, B, C,
                                                           'e@example.com'])
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[OWNER]])
        self.assert_delivered_golden('bin_add_members_admin_notice', msgs[0])

        # The password of a new member exists (random) and the member gets
        # the list's defaults.
        info = self.member_info('test', 'e@example.com')
        self.assertEqual(info['options'], 'DisableMime,DontReceiveDuplicates')
        self.assertEqual(info['delivery'], 'ENABLED')
        self.assertTrue(MEMBER_PW.match(
            self.stored_passwords('test')['e@example.com']))

    def test_add_members_nomail(self):
        self.make_list()
        reg = self.write('reg.txt', u'a@example.com\nb@example.com\n')
        dig = self.write('dig.txt', u'd@example.com\n')
        res = self.run_ok('add_members', '-n', '-r', reg, '-d', dig,
                          '-w', 'n', '-a', 'n', 'test')
        self.assertEqual(res.out, u'Subscribed: a@example.com\n'
                         u'Subscribed: b@example.com\n'
                         u'Subscribed: d@example.com\n')
        self.assertEqual(self.member_lines('test', '-n', 'byadmin'),
                         [A, B, D])
        self.assertEqual(self.member_lines('test', '-n', 'enabled'), [])
        self.assertEqual(self.member_info('test', D)['delivery'], 'BYADMIN')
        self.assertEqual(self.sent(), [])
        # Control: without -n the same kind of member is enabled.
        self.run_ok('add_members', '-r', self.write('c.txt',
                                                    u'c@example.com\n'),
                    '-w', 'n', '-a', 'n', 'test')
        self.assertEqual(self.member_lines('test', '-n', 'enabled'), [C])

    def test_add_members_long_options(self):
        self.make_list()
        reg = self.write('reg.txt', u'a@example.com\n')
        dig = self.write('dig.txt', u'd@example.com\n')
        res = self.run_ok(
            'add_members', '--regular-members-file=' + reg,
            '--digest-members-file=' + dig, '--welcome-msg=yes',
            '--admin-notify=no', '--nomail', 'test')
        self.assertEqual(res.out, u'Subscribed: a@example.com\n'
                         u'Subscribed: d@example.com\n')
        self.assertEqual(self.members('test', 'regular'), [A])
        self.assertEqual(self.members('test', 'digest'), [D])
        self.assertEqual(self.member_info('test', A)['delivery'], 'BYADMIN')
        # 'yes' is read as y (only the first letter counts); even with
        # delivery disabled the members are welcomed.
        welcome = self.sent()
        self.assertEqual(sorted(r for m in welcome for r in m.rcpttos),
                         [A, D])
        # Case and the first letter only: 'N' and 'nope' mean no.
        res = self.run_ok('add_members', '--regular-members-file=' +
                          self.write('b.txt', u'b@example.com\n'),
                          '--welcome-msg=NOPE', '--admin-notify=No',
                          'TEST')
        self.assertEqual(res.out, u'Subscribed: b@example.com\n')
        self.assertEqual(self.sent(), [])

    def test_add_members_list_defaults(self):
        # Without -w and -a the list's send_welcome_msg and
        # admin_notify_mchanges decide.
        self.make_list(send_welcome_msg=0, admin_notify_mchanges=1)
        res = self.run_ok('add_members', '-r',
                          self.write('a.txt', u'a@example.com\n'), 'test')
        self.assertEqual(res.out, u'Subscribed: a@example.com\n')
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[OWNER]])
        # -w y overrides the list, -a n too.
        self.run_ok('add_members', '-w', 'y', '-a', 'n', '-r',
                    self.write('b.txt', u'b@example.com\n'), 'test')
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[B]])
        # And the other way round.
        self.configure('test', send_welcome_msg=1, admin_notify_mchanges=0)
        self.run_ok('add_members', '-r',
                    self.write('c.txt', u'c@example.com\n'), 'test')
        self.assertEqual([m.rcpttos for m in self.sent()], [[C]])
        self.run_ok('add_members', '-w', 'n', '-a', 'y', '-r',
                    self.write('d.txt', u'd@example.com\n'), 'test')
        self.assertEqual([m.rcpttos for m in self.sent()], [[OWNER]])

    def test_add_members_invite(self):
        self.make_list()
        invite = self.write('invite.txt', u'You are invited, really.\n')
        reg = self.write('reg.txt', u'a@example.com\nm@example.com\n')
        self.run_ok('add_members', '-r', self.write('m.txt',
                                                    u'm@example.com\n'),
                    '-w', 'n', '-a', 'n', 'test')
        # -w, -a and -n are ignored with -i.
        res = self.run_ok('add_members', '-i', '-m', invite, '-r', reg,
                          '-w', 'n', '-a', 'n', '-n', 'test')
        self.assertEqual(res.out, u'Invited: a@example.com\n'
                         u'Already a member: m@example.com\n')
        # Nobody has been subscribed; the invitation waits for a reply.
        self.assertEqual(self.members('test'), ['m@example.com'])
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[A]])
        self.assert_delivered_golden('bin_add_members_invite', msgs[0])
        self.assertIn(b'You are invited, really.', msgs[0].data)
        # The same with the long options and without a message file.
        res = self.run_ok('add_members', '--invite',
                          '--regular-members-file=' + self.write(
                              'b.txt', u'b@example.com\n'), 'test')
        self.assertEqual(res.out, u'Invited: b@example.com\n')
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[B]])
        self.assertNotIn(b'You are invited', msgs[0].data)
        # Digest invitations.
        res = self.run_ok('add_members', '-i', '-d', self.write(
            'd.txt', u'd@example.com\n'), 'test')
        self.assertEqual(res.out, u'Invited: d@example.com\n')
        self.assertEqual([m.rcpttos for m in self.sent()], [[D]])
        # --invite-msg-file as a long option.
        self.run_ok('add_members', '-i', '--invite-msg-file=' + invite,
                    '-r', self.write('e.txt', u'e@example.com\n'), 'test')
        self.assertIn(b'You are invited, really.', self.sent()[0].data)
        self.assertEqual(self.members('test'), ['m@example.com'])

    def test_add_members_stdin(self):
        self.make_list()
        res = self.run_ok('add_members', '-w', 'n', '-a', 'n', '-r', '-',
                          'test', stdin=b'a@example.com\n\n  \nb@example.com')
        self.assertEqual(res.out, u'Subscribed: a@example.com\n'
                         u'Subscribed: b@example.com\n')
        res = self.run_ok('add_members', '-w', 'n', '-a', 'n', '-d', '-',
                          'test', stdin=b'd@example.com\n')
        self.assertEqual(res.out, u'Subscribed: d@example.com\n')
        self.assertEqual(self.members('test', 'regular'), [A, B])
        self.assertEqual(self.members('test', 'digest'), [D])
        # Blank input is "nothing to do", and that prints the usage text
        # on stdout with exit code 0.
        res = self.run_bin('add_members', '-r', '-', 'test', stdin=b'\n  \n')
        self.assert_ok(res)
        self.assertTrue(res.out.startswith(USAGE_FIRST_LINES['add_members']))
        self.assertEqual(res.out.rstrip(u'\n').split(u'\n')[-1],
                         u'Nothing to do.')
        self.assertEqual(res.err, u'')

    def test_add_members_errors(self):
        self.make_list()
        self.run_ok('add_members', '-r', '-', '-w', 'n', '-a', 'n', 'test',
                    stdin=b'a@example.com\n')
        stdin = b'b@example.com\n'

        def fail(message, *args):
            self.assert_usage_error(
                self.run_bin('add_members', *args, stdin=stdin),
                'add_members', message)
            # None of these changes the membership.
            self.assertEqual(self.members('test'), [A])

        fail('No such list: nolist', '-r', '-', 'nolist')
        fail('option -x not recognized', '-x', '-r', '-', 'test')
        fail('option -r requires argument', '-r')
        fail('Cannot read both digest and normal members from standard '
             'input.', '-r', '-', '-d', '-', 'test')
        fail('Bad argument to -w/--welcome-msg: x', '-w', 'x', '-r', '-',
             'test')
        fail('Bad argument to -a/--admin-notify: maybe', '-a', 'maybe',
             '-r', '-', 'test')
        fail('Setting invite-msg-file requires --invite.', '-m',
             '/nonexistent',
             '-r', '-', 'test')
        # Neither -r nor -d, no list name, two list names.
        self.assert_usage_error(self.run_bin('add_members', 'test'),
                                'add_members')
        self.assert_usage_error(self.run_bin('add_members', '-r', '-'),
                                'add_members')
        self.assert_usage_error(self.run_bin('add_members', '-r', '-', 'test',
                                             'other', stdin=stdin),
                                'add_members')
        self.assertEqual(self.sent(), [])
        # The help text goes to stdout, but only when a list name is given:
        # without one the argument count is checked first.
        res = self.run_ok('add_members', '--help', 'test')
        self.assertTrue(res.out.startswith(USAGE_FIRST_LINES['add_members']))
        self.assert_usage_error(self.run_bin('add_members', '--help'),
                                'add_members')
        # Control: the same arguments without the mistake work.
        res = self.run_ok('add_members', '-r', '-', '-w', 'n', '-a', 'n',
                          'test', stdin=stdin)
        self.assertEqual(res.out, u'Subscribed: b@example.com\n')

    def test_add_members_missing_file_crashes(self):
        # The file is opened without a check: a traceback and exit code 1
        # instead of a message (KNOWN-BUGS: 'add_members shows a traceback
        # for a file that cannot be read').
        self.make_list()
        self.allow_errors = True
        res = self.run_bin('add_members', '-r', '/nonexistent/file', 'test')
        self.assertEqual(res.rc, 1)
        self.assertEqual(res.out, u'')
        # Python 3 names the subclass of IOError (OSError) in the traceback.
        self.assertIn(u"FileNotFoundError: [Errno 2] No such file or "
                      u"directory: '/nonexistent/file'", res.err)
        self.assertEqual(self.members('test'), [])
        # The invite message file likewise.
        res = self.run_bin('add_members', '-i', '-m', '/nonexistent/msg',
                           '-r', self.write('a.txt', u'a@example.com\n'),
                           'test')
        self.assertEqual(res.rc, 1)
        self.assertIn(u'FileNotFoundError', res.err)
        self.assertEqual(self.sent(), [])

    @unittest.expectedFailure
    def test_add_members_missing_file_is_reported(self):
        # See the KNOWN-BUGS entry named in the test above.  (The invite
        # message file is read without a check in the same way.)
        self.make_list()
        self.allow_errors = True
        res = self.run_bin('add_members', '-r', '/nonexistent/file', 'test')
        self.assertNotIn(u'Traceback', res.err)

    def test_add_members_non_ascii(self):
        # Names are read as text in the list's charset, so a file must be
        # in it; the notice and the messages are in the language of the
        # list.
        self.create_list('de', owner=OWNER, language='de')
        self.create_list('test', owner=OWNER)
        latin1 = self.write('latin1.txt', u'Z\xf6e <zoe+tag@Example.COM>\n'
                            .encode('iso-8859-1'))
        res = self.run_ok('add_members', '-r', latin1, '-w', 'y', '-a', 'y',
                          'de')
        self.assertEqual(res.out_bytes,
                         u'Abonniert: Z\xf6e <zoe+tag@Example.COM>\n'
                         .encode('utf-8'))
        # +tag and the domain's case: the stored (case preserved) address
        # has a lower-case domain.
        self.assertEqual(self.member_lines('de', '-p'),
                         ['zoe+tag@example.com'])
        info = self.member_info('de', 'zoe+tag@example.com')
        # Z, o-umlaut, e
        self.assertEqual(info['name_hex'], u'5ac3b665')
        self.assertEqual(info['language'], 'de')
        msgs = self.sent()
        welcome = self.sent_to(msgs, 'zoe+tag@example.com')
        self.assertEqual(len(welcome), 1)
        self.assert_delivered_golden('bin_add_members_de_welcome', welcome[0],
                                     mask=MASK_PASSWORD)
        self.assertEqual(self.mail_password(welcome[0]),
                         self.stored_passwords('de')['zoe+tag@example.com'])
        notice = self.sent_to(msgs, OWNER)
        self.assertEqual(len(notice), 1)
        self.assert_delivered_golden('bin_add_members_de_admin_notice',
                                     notice[0])
        # The notice is encoded in the list's charset.
        msg = email.message_from_bytes(notice[0].data)
        self.assertEqual(msg.get_content_charset(), 'utf-8')
        self.assertIn(u'Abonniert: Z\xf6e <zoe+tag@Example.COM>'.encode(
            'utf-8'), msg.get_payload(decode=True))
        # An English list reads ISO-8859-1: the name in UTF-8 is stored as
        # the two characters that each of its non-ASCII ones makes there,
        # and is printed as the bytes read.
        utf8 = self.write('utf8.txt', u'J\xfcrgen <j@example.com>\n')
        res = self.run_ok('add_members', '-r', utf8, '-w', 'n', '-a', 'n',
                          'test')
        self.assertEqual(res.out_bytes,
                         u'Subscribed: J\xfcrgen <j@example.com>\n'
                         .encode('utf-8'))
        self.assertEqual(self.member_info('test', 'j@example.com')['name_hex'],
                         u'4ac383c2bc7267656e')

    def test_non_ascii_output_in_the_c_locale(self):
        # The same notice with LC_ALL=C: characters outside ASCII become
        # question marks (Mailman.i18n.tolocale uses 'replace').
        self.create_list('de', owner=OWNER, language='de')
        self.env['LC_ALL'] = 'C'
        self.env['LANG'] = 'C'
        latin1 = self.write('latin1.txt', u'Z\xf6e <zoe@example.com>\n'
                            .encode('iso-8859-1'))
        res = self.run_ok('add_members', '-r', latin1, '-w', 'n', '-a', 'n',
                          'de')
        self.assertEqual(res.out_bytes, b'Abonniert: Z?e <zoe@example.com>\n')
        # A German message with an umlaut of its own shows it in UTF-8,
        # and as a question mark in the C locale.
        bad = self.write('bad.txt', u'bad address\n')
        res = self.run_ok('add_members', '-r', bad, '-w', 'n', '-a', 'n',
                          'de')
        self.assertEqual(res.out_bytes,
                         b'Ung?ltige E-Mail-Adresse: bad address\n')
        self.env['LC_ALL'] = 'C.UTF-8'
        res = self.run_ok('add_members', '-r', bad, '-w', 'n', '-a', 'n',
                          'de')
        self.assertEqual(
            res.out_bytes,
            u'Ung\xfcltige E-Mail-Adresse: bad address\n'.encode('utf-8'))

    def test_banned_and_hostile_addresses(self):
        self.make_list(ban_list=['^ban.*@example.com', 'spam@example.net'])
        res = self.run_ok(
            'add_members', '-w', 'n', '-a', 'n', '-r', self.write(
                'r.txt', u'banned@example.com\nspam@example.net\n'
                u'f@exa_mple.com\nbad address\nnodomain\nf@example\n'
                u'ok@example.com\n'), 'test')
        self.assertEqual(res.out, u'''\
banned@example.com: Banned address (matched ^ban.*@example.com)
spam@example.net: Banned address (matched spam@example.net)
Hostile address (illegal characters): f@exa_mple.com
Bad/Invalid email address: bad address
Bad/Invalid email address: nodomain
Bad/Invalid email address: f@example
Subscribed: ok@example.com
''')
        self.assertEqual(self.members('test'), ['ok@example.com'])



class RemoveMembersTest(MembersBase):
    def make_lists(self):
        self.create_list('test', owner=OWNER, admin_notify_mchanges=1)
        self.create_list('other', owner='o2@example.com')
        self.subscribe('test', A, B, C)
        self.subscribe('test', D, digest=True)
        self.subscribe('other', A, B)

    def test_remove_members_options(self):
        self.make_lists()
        res = self.run_ok('remove_members', 'test', A, 'x@example.com')
        self.assertEqual(res.out, u'No such member: x@example.com\n')
        self.assertEqual(self.members('test'), [B, C, D])
        # other lists stay
        self.assertEqual(self.members('other'), [A, B])
        msgs = self.sent()
        # The member's goodbye message and the notice to the owner.
        self.assertEqual(sorted(tuple(m.rcpttos) for m in msgs),
                         [(A,), (OWNER,)])
        self.assert_delivered_golden('bin_remove_members_goodbye',
                                     self.only(msgs, A))
        self.assert_delivered_golden('bin_remove_members_admin_notice',
                                     self.only(msgs, OWNER))

        # -n: no goodbye message; the notice remains.
        self.run_ok('remove_members', '-n', 'test', B)
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[OWNER]])
        # -N: no notice; the goodbye message remains.
        self.run_ok('remove_members', '-N', 'test', C)
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[C]])
        # Both, with the long options, for a digest member.
        self.run_ok('remove_members', '--nouserack', '--noadminack', 'test', D)
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.members('test'), [])

    def test_remove_members_file_and_addresses(self):
        self.make_lists()
        # Addresses of the command line and of the file, case ignored.
        path = self.write('rm.txt', u'  B@Example.com \n\nzz@example.com\n')
        res = self.run_ok('remove_members', '-n', '-N', '-f', path, 'test', A)
        self.assertEqual(res.out, u'No such member: zz@example.com\n')
        self.assertEqual(self.members('test'), [C, D])
        # stdin, and --file.
        res = self.run_ok('remove_members', '-n', '-N', '--file', '-', 'test',
                          stdin=b'c@example.com\n')
        self.assertEqual(res.out, u'')
        self.assertEqual(self.members('test'), [D])
        # A file that cannot be read is reported and the rest is done.
        res = self.run_ok('remove_members', '-n', '-N', '-f',
                          '/nonexistent/rm.txt', 'test', D)
        self.assertEqual(res.out, u'Could not open file for reading: '
                         u'/nonexistent/rm.txt.\n')
        self.assertEqual(self.members('test'), [])
        self.assertEqual(self.sent(), [])

    def test_remove_members_all(self):
        self.make_lists()
        res = self.run_ok('remove_members', '-a', 'test')
        self.assertEqual(res.out, u'')
        self.assertEqual(self.members('test'), [])
        self.assertEqual(self.members('other'), [A, B])
        msgs = self.sent()
        # A goodbye message to each of the four members, one notice per
        # removal to the owner.
        self.assertEqual(sorted(tuple(m.rcpttos) for m in msgs),
                         [(A,), (B,), (C,), (D,)] + [(OWNER,)] * 4)
        # --all with -n -N: silent; the addresses given are not needed.
        self.subscribe('test', A, B)
        self.run_ok('remove_members', '--all', '-n', '-N', 'test')
        self.assertEqual(self.members('test'), [])
        self.assertEqual(self.sent(), [])

    def test_remove_members_fromall(self):
        self.make_lists()
        res = self.run_ok('remove_members', '--fromall', '-n', '-N',
                          A, 'x@example.com', D)
        # The order of the lists is the order of the directory.
        self.assertEqual(sorted(res.out.splitlines()), [
            u"User `a@example.com' removed from list: other.",
            u"User `a@example.com' removed from list: test.",
            u"User `d@example.com' removed from list: test."])
        self.assertEqual(self.members('test'), [B, C])
        self.assertEqual(self.members('other'), [B])
        # Addresses of a file, no list name.
        res = self.run_ok('remove_members', '--fromall', '-n', '-N', '-f', '-',
                          stdin=b'b@example.com\n')
        self.assertEqual(sorted(res.out.splitlines()), [
            u"User `b@example.com' removed from list: other.",
            u"User `b@example.com' removed from list: test."])
        self.assertEqual(self.members('test'), [C])
        self.assertEqual(self.members('other'), [])
        self.assertEqual(self.sent(), [])
        # The default acknowledgements apply: goodbye message and notice.
        self.run_ok('remove_members', '--fromall', C)
        self.assertEqual(sorted(tuple(m.rcpttos) for m in self.sent()),
                         [(C,), (OWNER,)])

    def test_remove_members_errors(self):
        self.make_lists()
        # Unknown list: said on stdout, exit code 0.
        res = self.run_ok('remove_members', 'nolist', A)
        self.assertEqual(res.out, u'Error opening list nolist... skipping.\n')
        # No arguments, a bad option, -a with --fromall.
        for args in ([], ['-x', 'test'], ['-a', '--fromall', A]):
            res = self.run_bin('remove_members', *args)
            self.assertEqual(res.rc, 1, args)
            self.assertEqual(res.out, u'')
            self.assertTrue(res.err.startswith(
                USAGE_FIRST_LINES['remove_members']), res.err[:100])
        self.assertEqual(self.run_bin('remove_members', '-x', 'test').err
                         .rstrip(u'\n').split(u'\n')[-1],
                         u'option -x not recognized')
        # A list name and no address does nothing.
        res = self.run_ok('remove_members', 'test')
        self.assertEqual(res.out, u'')
        self.assertEqual(self.members('test'), [A, B, C, D])
        self.assertEqual(self.sent(), [])
        res = self.run_ok('remove_members', '--help')
        self.assertTrue(res.out.startswith(
            USAGE_FIRST_LINES['remove_members']))

    def test_remove_members_invalid_address_crashes(self):
        # An address that cannot be parsed is in the database but cannot be
        # removed (sync_members works around this): KNOWN-BUGS,
        # 'remove_members crashes on an address with a space'.
        self.create_list('test', owner=OWNER)
        self.add_raw_member('test', 'not an address')
        self.allow_errors = True
        res = self.run_bin('remove_members', 'test', 'not an address')
        self.assertEqual(res.rc, 1)
        self.assertIn(u'NotAMemberError', res.err)
        self.assertEqual(self.members('test'), ['not an address'])

    @unittest.expectedFailure
    def test_remove_members_invalid_address_is_removed(self):
        self.create_list('test', owner=OWNER)
        self.add_raw_member('test', 'not an address')
        self.allow_errors = True
        self.run_bin('remove_members', 'test', 'not an address')
        self.assertEqual(self.members('test'), [])



class SyncMembersTest(MembersBase):
    def make_list(self, **attrs):
        attrs.setdefault('admin_notify_mchanges', 1)
        self.create_list('test', owner=OWNER, **attrs)
        self.subscribe('test', A, B, realnames={B: u'Bob B'})

    def test_sync_members_dry_run_and_real(self):
        self.make_list()
        data = (u'# a comment\n\n  A@EXAMPLE.com  \n'
                u'New N <new@example.com>\n')
        path = self.write('sync.txt', data)
        # -n: it says what it would do, and does nothing.  There is one
        # address to add and one to remove: the order of several comes from
        # dictionaries (see test_sync_members_several_changes).
        res = self.run_ok('sync_members', '-n', '-f', path, 'test')
        self.golden('sync_members_dry_run', res.out)
        self.assertEqual(self.members('test'), [A, B])
        self.assertEqual(self.sent(), [])
        # The same for real, with the long option names: A matches a@
        # in any case, so a@ stays and B goes.
        res = self.run_ok('sync_members', '--file', path, 'test')
        self.golden('sync_members_real', res.out)
        self.assertEqual(self.members('test'), [A, 'new@example.com'])
        self.assertEqual(self.member_lines('test', '-f'),
                         [A, 'New N <new@example.com>'])
        msgs = self.sent()
        # Welcome message to the new member, goodbye to the removed one,
        # and (the list notifies its owner of changes) two notices.
        self.assertEqual(sorted(tuple(m.rcpttos) for m in msgs),
                         [(B,), ('new@example.com',), (OWNER,), (OWNER,)])
        welcome = self.only(msgs, 'new@example.com')
        self.assert_delivered_golden('bin_sync_members_welcome', welcome,
                                     mask=MASK_PASSWORD)
        self.assertEqual(self.mail_password(welcome),
                         self.stored_passwords('test')['new@example.com'])
        self.assert_delivered_golden('bin_sync_members_goodbye',
                                     self.only(msgs, B))
        notices = sorted(self.sent_to(msgs, OWNER), key=lambda m: m.data)
        self.assert_each_delivered_golden('bin_sync_members_notice', notices,
                                          expect=2)
        # A second run finds nothing to do (also with the file on stdin).
        res = self.run_ok('sync_members', '-f', '-', 'test',
                          stdin=to_bytes(data))
        self.assertEqual(res.out, u'Ignore  :  %30s\n' % u'' +
                         u'Ignore  :  %30s\n' % u'# a comment' +
                         u'Nothing to do.\n')
        self.assertEqual(self.sent(), [])

    def test_sync_members_several_changes(self):
        self.make_list(admin_notify_mchanges=0)
        self.subscribe('test', C, D)
        path = self.write('sync.txt', u'a@example.com\nx@example.com\n'
                          u'y@example.com\nz@example.com\nx@example.com\n')
        res = self.run_ok('sync_members', '-n', '-f', path, 'test')
        lines = res.out.splitlines()
        self.assertEqual(lines[0], u'Dry run mode')
        self.assertEqual(sorted(lines[1:]), [
            u'Added  : x@example.com', u'Added  : y@example.com',
            u'Added  : z@example.com',
            u'Removed: Bob B <b@example.com>', u'Removed: c@example.com',
            u'Removed: d@example.com'])
        self.assertEqual(self.members('test'), [A, B, C, D])
        res = self.run_ok('sync_members', '-f', path, 'test')
        self.assertEqual(len(res.out.splitlines()), 6)
        self.assertEqual(self.members('test'), [A, 'x@example.com',
                                                'y@example.com',
                                                'z@example.com'])
        # Welcome and goodbye messages only (no owner notices here).
        self.assertEqual(
            sorted(r for m in self.sent() for r in m.rcpttos),
            [B, C, D, 'x@example.com', 'y@example.com', 'z@example.com'])

    def test_sync_members_options(self):
        self.make_list()
        path = self.write('sync.txt', u'a@example.com\nnew@example.com\n')
        # -w=no -g=no -a=no: no mail at all, whatever the list says; -d=yes
        # makes the new member a digest member.
        res = self.run_ok('sync_members', '-w=no', '-g=no', '-a=no', '-d=yes',
                          '-f', path, 'test')
        self.assertEqual(res.out, u'Added  : new@example.com\n'
                         u'Removed: Bob B <b@example.com>\n')
        self.assertEqual(self.members('test', 'digest'), ['new@example.com'])
        self.assertEqual(self.sent(), [])
        # Bare -w -g -a -d (yes) and the long forms of the =no options.
        path = self.write('sync2.txt', u'a@example.com\nz@example.com\n')
        res = self.run_ok('sync_members', '-w', '-g', '-a', '-d', '-f', path,
                          'test')
        self.assertEqual(res.out, u'Added  : z@example.com\n'
                         u'Removed: new@example.com\n')
        msgs = self.sent()
        self.assertEqual(sorted(tuple(m.rcpttos) for m in msgs),
                         [('new@example.com',), (OWNER,), (OWNER,),
                          ('z@example.com',)])
        self.assertEqual(self.members('test', 'digest'), ['z@example.com'])
        # The goodbye message is not the welcome message.
        subject = lambda m: re.search(br'^Subject: (.*)$', m.data,
                                      re.M).group(1)
        self.assertEqual(
            subject(self.only(msgs, 'z@example.com')),
            b'Welcome to the "Test" mailing list (Digest mode)')
        self.assertEqual(subject(self.only(msgs, 'new@example.com')),
                         b'You have been unsubscribed from the Test mailing '
                         b'list')
        path = self.write('sync3.txt', u'a@example.com\nb@example.com\n')
        res = self.run_ok('sync_members', '--welcome-msg=no',
                          '--goodbye-msg=no', '--notifyadmin=no',
                          '--digest=no', '-f', path, 'test')
        self.assertEqual(res.out, u'Added  : b@example.com\n'
                         u'Removed: z@example.com\n')
        self.assertEqual(self.members('test', 'regular'), [A, B])
        self.assertEqual(self.sent(), [])
        path = self.write('sync4.txt', u'a@example.com\nc@example.com\n')
        res = self.run_ok('sync_members', '--welcome-msg=yes',
                          '--goodbye-msg=y', '--notifyadmin=yes',
                          '--digest', '-f', path, 'test')
        self.assertEqual(res.out, u'Added  : c@example.com\n'
                         u'Removed: b@example.com\n')
        self.assertEqual(self.members('test', 'digest'), [C])
        self.assertEqual(sorted(tuple(m.rcpttos) for m in self.sent()),
                         [(B,), (C,), (OWNER,), (OWNER,)])

    def test_sync_members_invalid_and_banned(self):
        self.make_list(ban_list=['banned@example.com'])
        path = self.write('sync.txt', u'a@example.com\nbad address\n'
                          u'nodomain\nb@example.com\n')
        res = self.run_bin('sync_members', '-f', path, 'test')
        self.assertEqual(res.rc, 1)
        self.assertEqual(res.out, u'''\
Invalid :                             bad
Invalid :                        nodomain
You must fix the preceding invalid addresses first.
''')
        self.assertEqual(self.members('test'), [A, B])
        # Banned addresses are not added; the others are.
        path = self.write('sync2.txt', u'a@example.com\nbanned@example.com\n'
                          u'c@example.com\n')
        res = self.run_ok('sync_members', '-w=no', '-g=no', '-a=no',
                          '-f', path, 'test')
        self.assertEqual(sorted(res.out.splitlines()), [
            u'Added  : c@example.com',
            u'Removed: Bob B <b@example.com>',
            u'banned@example.com: Banned address (matched '
            u'banned@example.com)'])
        self.assertEqual(self.members('test'), [A, C])

    def test_sync_members_non_ascii(self):
        self.make_list(admin_notify_mchanges=0)
        self.subscribe('test', 'u@example.com',
                       realnames={'u@example.com': u'J\xfcrgen'})
        path = self.write('sync.txt', u'a@example.com\n'
                          u'Zo\xeb <zoe@example.com>\n')
        res = self.run_ok('sync_members', '-w=no', '-g=no', '-f', path,
                          'test')
        # Names are printed in ASCII: characters that are not are shown as
        # question marks (two for a UTF-8 character, which an English
        # list reads as ISO-8859-1).
        self.assertEqual(sorted(res.out_bytes.splitlines()), [
            b'Added  : Zo?? <zoe@example.com>',
            b'Removed: Bob B <b@example.com>',
            b'Removed: J??rgen <u@example.com>'])
        self.assertEqual(
            self.member_info('test', 'zoe@example.com')['name_hex'],
            u'5a6fc383c2ab')   # Z o, the two bytes of e-diaeresis
        self.assertEqual(self.members('test'), [A, 'zoe@example.com'])

    def test_sync_members_errors(self):
        self.make_list()
        path = self.write('sync.txt', u'a@example.com\n')
        cases = [
            ('Bad choice: maybe', ['-w=maybe', '-f', path, 'test']),
            ('Bad choice: x', ['-d=x', '-f', path, 'test']),
            ('Illegal option: -x', ['-x', '-f', path, 'test']),
            ('Only one -f switch allowed', ['-f', path, '-f', path, 'test']),
            ('No argument to -f given', ['-f']),
            ('Must have a listname and a filename', ['test']),
            ('Must have a listname and a filename', ['-f', path]),
            ('Cannot read address file: /nonexistent: No such file or '
             'directory', ['-f', '/nonexistent', 'test']),
        ]
        for message, args in cases:
            res = self.run_bin('sync_members', *args)
            self.assertEqual(res.rc, 1, args)
            self.assertEqual(res.out, u'', args)
            self.assertTrue(res.err.startswith(
                USAGE_FIRST_LINES['sync_members']), args)
            self.assertEqual(res.err.rstrip(u'\n').split(u'\n')[-1], message,
                             args)
        # An unknown list is said on stdout, with exit code 1; the dry run
        # line does not appear without -n.
        res = self.run_bin('sync_members', '-f', path, 'nolist')
        self.assertEqual((res.rc, res.out, res.err),
                         (1, u'No such list: nolist\n', u''))
        res = self.run_bin('sync_members', '-n', '-f', path, 'nolist')
        self.assertEqual((res.rc, res.out),
                         (1, u'Dry run mode\nNo such list: nolist\n'))
        self.assertEqual(self.members('test'), [A, B])
        res = self.run_ok('sync_members', '--help')
        self.assertTrue(res.out.startswith(USAGE_FIRST_LINES['sync_members']))
        self.assertEqual(self.sent(), [])



class FindMemberTest(MembersBase):
    def make_lists(self):
        self.create_list('test', owner=OWNER)
        self.create_list('other', owner='o2@example.com')
        self.configure('other', owner=['o2@example.com', OWNER])
        self.subscribe('test', 'Alice@Example.com', B, C,
                       realnames={'Alice@Example.com': u'Alice A'})
        self.subscribe('other', B, D)

    def found(self, res):
        """{address: sorted entries} of find_member's output."""
        found, current = {}, None
        for line in res.out.splitlines():
            if line.endswith(u' found in:'):
                current = line[:-len(u' found in:')]
                found[current] = []
            else:
                self.assertTrue(line.startswith(u'     '), line)
                found[current].append(line.strip())
        return dict((k, sorted(v)) for k, v in found.items())

    def test_find_member_regex_owners(self):
        self.make_lists()
        # A pattern is searched, not matched; case is ignored, and the
        # address is shown as it was stored.
        res = self.run_ok('find_member', 'ALICE')
        self.assertEqual(res.out, u'Alice@example.com found in:\n     test\n')
        # Several patterns; the addresses are sorted, an address in two
        # lists lists both (their order is not defined).
        res = self.run_ok('find_member', '^b@', '^d@', 'nomatch')
        self.assertEqual([l for l in res.out.splitlines()
                          if l.endswith(u'found in:')],
                         [u'b@example.com found in:', u'd@example.com found '
                          u'in:'])
        self.assertEqual(self.found(res), {
            'b@example.com': ['other', 'test'], 'd@example.com': ['other']})
        # An address that two patterns match is shown once.
        res = self.run_ok('find_member', 'alice', '^a')
        self.assertEqual(self.found(res),
                         {'Alice@example.com': ['test']})
        # No match: no output.
        res = self.run_ok('find_member', 'nobody')
        self.assertEqual(res.out, u'')
        # Owners are only searched with -w / --owners.
        res = self.run_ok('find_member', 'owner')
        self.assertEqual(res.out, u'')
        res = self.run_ok('find_member', '-w', '^owner@')
        self.assertEqual(self.found(res), {
            'owner@example.com': ['other (as owner)', 'test (as owner)']})
        res = self.run_ok('find_member', '--owners', 'o2@|^b@')
        self.assertEqual(self.found(res), {
            'b@example.com': ['other', 'test'],
            'o2@example.com': ['other (as owner)']})
        # The site list's owner is found as well, and is a member of none.
        res = self.run_ok('find_member', '-w', 'site-owner')
        self.assertEqual(res.out, u'site-owner@localhost.localdomain found '
                         u'in:\n     mailman (as owner)\n')
        # A member who is also an owner is listed for both.
        self.subscribe('test', OWNER)
        res = self.run_ok('find_member', '-w', '^owner@')
        self.assertEqual(self.found(res), {
            'owner@example.com': ['other (as owner)', 'test',
                                  'test (as owner)']})

    def test_find_member_list_selection(self):
        self.make_lists()
        # -l: only that list (and several), by name in any case.
        res = self.run_ok('find_member', '-l', 'TEST', '^b@')
        self.assertEqual(res.out, u'b@example.com found in:\n     test\n')
        res = self.run_ok('find_member', '--listname=other', '-l', 'test',
                          '^b@')
        self.assertEqual(self.found(res), {'b@example.com': ['other', 'test']})
        # -x: all but these.
        res = self.run_ok('find_member', '-x', 'test', '^b@')
        self.assertEqual(res.out, u'b@example.com found in:\n     other\n')
        res = self.run_ok('find_member', '--exclude=test', '-x', 'other',
                          '-w', '^owner@')
        self.assertEqual(res.out, u'')
        # With -l, -x takes names out of the -l selection.
        res = self.run_ok('find_member', '-l', 'test', '-l', 'other', '-x',
                          'test', '^b@')
        self.assertEqual(res.out, u'b@example.com found in:\n     other\n')
        # Excluding everything, and a name that is no list.
        res = self.run_ok('find_member', '-x', 'test', '-x', 'other', '-x',
                          'mailman', '^b@')
        self.assertEqual(res.out, u'No lists to search\n')
        res = self.run_ok('find_member', '-x', 'nolist', '^d@')
        self.assertEqual(self.found(res), {'d@example.com': ['other']})
        # An unknown list is reported and the search goes on.
        res = self.run_ok('find_member', '-l', 'nolist', '-l', 'test', '^b@')
        self.assertEqual(res.out, u'No such list: nolist\n'
                         u'b@example.com found in:\n     test\n')

    def test_find_member_errors(self):
        self.make_lists()
        res = self.run_bin('find_member')
        self.assert_usage_error(res, 'find_member',
                                'Search regular expression required')
        res = self.run_bin('find_member', '--bogus', 'x')
        self.assert_usage_error(res, 'find_member',
                                'option --bogus not recognized')
        res = self.run_ok('find_member', '--help')
        self.assertTrue(res.out.startswith(USAGE_FIRST_LINES['find_member']))

    def test_find_member_bad_regex_crashes(self):
        # A regular expression that does not compile ends in a traceback
        # (KNOWN-BUGS, 'find_member shows a traceback for a bad regular
        # expression').
        self.make_lists()
        self.allow_errors = True
        res = self.run_bin('find_member', '[')
        self.assertEqual(res.rc, 1)
        self.assertEqual(res.out, u'')
        # Python 3 names the exception re.error (re.PatternError from 3.13).
        self.assertRegex(res.err, u'\nre\\.(error|PatternError): ')

    @unittest.expectedFailure
    def test_find_member_bad_regex_is_reported(self):
        self.make_lists()
        res = self.run_bin('find_member', '[')
        self.assertNotIn(u'Traceback', res.err)



class ListMembersTest(MembersBase):
    def make_list(self):
        self.create_list('test', owner=OWNER)
        self.subscribe('test', 'alice@example.com', 'bob@example.com',
                       'carol@example.com', 'dave@example.com',
                       'erin@example.com', 'Frank@Example.com',
                       realnames={'alice@example.com': u'Alice A'})
        self.subscribe('test', 'dig1@example.com', 'dig2@example.com',
                       digest=True, realnames={
                           'dig2@example.com': u'Digest Two'})
        self.set_member_option('test', 'alice@example.com', 'Moderate')
        self.set_member_option('test', 'dig2@example.com', 'Moderate')
        self.set_member_option('test', 'dig1@example.com', 'DisableMime', 0)
        self.set_delivery_status('test', 'bob@example.com', 'BYUSER')
        self.set_delivery_status('test', 'carol@example.com', 'BYADMIN')
        self.set_delivery_status('test', 'dave@example.com', 'BYBOUNCE')
        self.set_delivery_status('test', 'erin@example.com', 'UNKNOWN')
        self.set_delivery_status('test', 'dig2@example.com', 'BYUSER')

    def test_list_members_all_options(self):
        self.make_list()
        # Output is sorted, so it is recorded as it is.
        text = self.transcript(
            ['list_members', 'test'],
            ['list_members', '-r', 'test'],
            ['list_members', '--regular', 'test'],
            ['list_members', '-d', 'test'],
            ['list_members', '--digest', 'test'],
            ['list_members', '-d', 'mime', 'test'],
            ['list_members', '--digest=mime', 'test'],
            ['list_members', '-d', 'plain', 'test'],
            ['list_members', '--digest=plain', 'test'],
            ['list_members', '-n', 'test'],
            ['list_members', '--nomail', 'test'],
            ['list_members', '-n', 'byuser', 'test'],
            ['list_members', '--nomail=byadmin', 'test'],
            ['list_members', '-n', 'bybounce', 'test'],
            ['list_members', '--nomail=unknown', 'test'],
            ['list_members', '-n', 'enabled', 'test'],
            ['list_members', '--nomail=enabled', '-r', 'test'],
            ['list_members', '-r', '-n', 'test'],
            ['list_members', '-d', '-n', 'test'],
            ['list_members', '-d', 'plain', '-n', 'byuser', 'test'],
            ['list_members', '-f', 'test'],
            ['list_members', '--fullnames', '-d', 'test'],
            ['list_members', '-p', 'test'],
            ['list_members', '--preserve', '-f', 'test'],
            ['list_members', '-m', 'test'],
            ['list_members', '--moderated', '-f', 'test'],
            ['list_members', '-M', 'test'],
            ['list_members', '--non-moderated', '-p', 'test'],
            ['list_members', '-m', '-r', '-n', 'test'],
            ['list_members', '-i', 'test'],
            ['list_members', '--invalid', 'test'],
            ['list_members', '-u', 'test'],
            ['list_members', '--unicode', 'test'],
        )
        self.golden('list_members_options', text)
        # Names: only with -f; sorted by address, regular before digest.
        self.assertEqual(self.member_lines('test', '-f'), [
            'Alice A <alice@example.com>', 'bob@example.com',
            'carol@example.com', 'dave@example.com', 'erin@example.com',
            'frank@example.com', 'dig1@example.com',
            'Digest Two <dig2@example.com>'])

    def test_list_members_output_file(self):
        self.make_list()
        out = os.path.join(self.tmpdir, 'members.txt')
        res = self.run_ok('list_members', '-o', out, '-d', '-f', 'test')
        self.assertEqual(res.out, u'')
        with io.open(out, encoding='utf-8') as f:
            self.assertEqual(f.read(), u'dig1@example.com\n'
                             u'Digest Two <dig2@example.com>\n')
        res = self.run_ok('list_members', '--output', out, '-m', 'test')
        with io.open(out, encoding='utf-8') as f:
            self.assertEqual(f.read(), u'alice@example.com\n'
                             u'dig2@example.com\n')
        # The same text on stdout.
        self.assertEqual(self.member_lines('test', '-m'),
                         ['alice@example.com', 'dig2@example.com'])

    def test_list_members_errors(self):
        self.make_list()
        res = self.run_bin('list_members', 'nolist')
        self.assertEqual((res.rc, res.out, res.err),
                         (1, u'', u'No such list: nolist\n'))
        # no options after
        res = self.run_bin('list_members', 'TEST', '-r')
        self.assert_usage_error(res, 'list_members')
        cases = [
            ('Bad --digest option: zz', ['--digest=zz', 'test']),
            ('Bad --nomail option: zz', ['--nomail=zz', 'test']),
            ('Only one of -m, -M, -i or -u may be specified.',
             ['-m', '-M', 'test']),
            ('Only one of -m, -M, -i or -u may be specified.',
             ['-i', '-m', 'test']),
            ('Only one of -m, -M, -i or -u may be specified.',
             ['-u', '-i', 'test']),
            ('Only one of -m, -M, -i or -u may be specified.',
             ['-M', '-u', 'test']),
        ]
        for message, args in cases:
            res = self.run_bin('list_members', *args)
            self.assert_usage_error(res, 'list_members', message)
        # No list, two lists, an option that needs an argument, an unknown
        # option: usage and exit code 1; nothing at all prints the usage
        # and exits with 0.
        for args in (['-r'], ['-r', 'test', 'other'], ['test', '-o'],
                     ['--bogus', 'test']):
            res = self.run_bin('list_members', *args)
            self.assert_usage_error(res, 'list_members')
        res = self.run_bin('list_members')
        self.assert_ok(res)
        self.assertTrue(res.out.startswith(USAGE_FIRST_LINES['list_members']))
        res = self.run_ok('list_members', '-h')
        self.assertTrue(res.out.startswith(USAGE_FIRST_LINES['list_members']))
        res = self.run_ok('list_members', '--help')
        self.assertEqual(res.out[:20], u'List all the members')
        # An output file that cannot be written.
        res = self.run_bin('list_members', '-o', '/nonexistent/dir/x', 'test')
        self.assertEqual((res.rc, res.out, res.err), (
            1, u'', u'Could not open file for writing: /nonexistent/dir/x\n'))
        # Control: the member listing itself works.
        self.assertEqual(len(self.member_lines('test')), 8)

    def test_list_members_invalid_and_unicode(self):
        # Old databases can hold addresses that are not valid, or are
        # stored as text objects; no tool makes such members today.
        self.create_list('test', owner=OWNER)
        self.subscribe('test', A)
        self.add_raw_member('test', 'not an address')
        self.add_raw_member('test', 'x@exa_mple.com', digest=True)
        self.add_raw_member('test', u'uni@example.com', text=True)
        self.assertEqual(self.member_lines('test', '-i'),
                         ['not an address', 'x@exa_mple.com'])
        self.assertEqual(self.member_lines('test', '--invalid', '-f'),
                         ['not an address', 'x@exa_mple.com'])
        # (-u finds only what is not ASCII, see the next test)
        self.assertEqual(self.member_lines('test', '-u'), [])
        self.assertEqual(self.member_lines('test', '--unicode'), [])
        # They are listed as the others are, regular before digest.
        self.assertEqual(self.member_lines('test'), [
            'a@example.com', 'not an address', 'uni@example.com',
            'x@exa_mple.com'])
        self.assertEqual(self.member_lines('test', '-d'), ['x@exa_mple.com'])

    def test_list_members_non_ascii_unicode_address_crashes(self):
        # An address stored as text with a character outside ASCII ends
        # list_members in a UnicodeEncodeError, after printing the sorted
        # members that come first (KNOWN-BUGS, 'list_members crashes on a
        # member address stored as text with non-ASCII characters').
        self.create_list('test', owner=OWNER)
        self.subscribe('test', A)
        self.add_raw_member('test', u'j\xfc@example.com', text=True)
        self.allow_errors = True
        for args in (['test'], ['-r', 'test'], ['-u', 'test']):
            res = self.run_bin('list_members', *args)
            self.assertEqual(res.rc, 1, args)
            self.assertIn(u'UnicodeEncodeError', res.err)
        # -d lists no regular member, so nothing is lost to the crash...
        self.assertEqual(self.run_bin('list_members', '-d', 'test').out, u'')
        # ...but the addresses before the bad one in the sort order are
        # printed, the others are not.
        res = self.run_bin('list_members', 'test')
        self.assertEqual(res.out_bytes, b'a@example.com\n')

    @unittest.expectedFailure
    def test_list_members_non_ascii_unicode_address_is_listed(self):
        self.create_list('test', owner=OWNER)
        self.subscribe('test', A)
        self.add_raw_member('test', u'j\xfc@example.com', text=True)
        self.allow_errors = True
        res = self.run_bin('list_members', 'test')
        self.assertEqual(res.rc, 0)

    def test_names_are_printed_in_ascii(self):
        # One question mark per character outside ASCII, whatever the
        # charset of the list, and one per byte that is no text in it.
        # UTF-8
        self.create_list('ru', owner=OWNER, language='ru')
        # EUC-JP
        self.create_list('ja', owner=OWNER, language='ja')
        self.subscribe('ru', A, B, realnames={
            A: u'\u0418\u0432\u0430\u043d', B: u'\u041e\u043b\u044f'})
        self.subscribe('ja', A, realnames={A: u'\u65e5\u672c\u8a9e'},
                       charset='euc-jp')
        self.assert_ok(self.run_bin(
            'add_members', '-r', '-', '-w', 'n', '-a', 'n', 'ja',
            stdin=b'Caf\xe9 \xff <c@example.com>\n'))
        self.assertEqual(self.run_ok('list_members', '-f', 'ru').out_bytes,
                         b'???? <a@example.com>\n'
                         b'??? <b@example.com>\n')
        self.assertEqual(self.run_ok('list_members', '-f', 'ja').out_bytes,
                         b'??? <a@example.com>\n'
                         b'Caf? ? <c@example.com>\n')
        # sync_members prints the names of the members it removes alike
        # (after a label in the list's language).
        path = self.write('empty.txt', u'c@example.com\n')
        res = self.run_ok('sync_members', '-w=no', '-g=no', '-a=no',
                          '-f', path, 'ru')
        lines = res.out_bytes.splitlines()
        self.assertEqual(len(lines), 3, lines)
        for shown in (b' ???? <a@example.com>', b' ??? <b@example.com>'):
            self.assertEqual(len([l for l in lines if l.endswith(shown)]), 1,
                             lines)

    def test_list_members_non_ascii_names(self):
        # --fullnames prints names in ASCII: a character outside it is
        # shown as a question mark, whatever the list's language and
        # charset.  (An English list reads the UTF-8 name as ISO-8859-1.)
        self.create_list('test', owner=OWNER)
        self.create_list('de', owner=OWNER, language='de')     # ISO-8859-1
        self.create_list('ja', owner=OWNER, language='ja')     # EUC-JP
        jm = u'J\xfcrgen M\xfcller'
        self.subscribe('test', A, realnames={A: jm})
        self.subscribe('de', A, realnames={A: jm}, charset='iso-8859-1')
        self.subscribe('ja', A, realnames={A: u'日本語'},
                       charset='euc-jp')
        self.assertEqual(self.member_info('test', A)['name_hex'],
                         u'4ac383c2bc7267656e204dc383c2bc6c6c6572')
        self.assertEqual(self.member_info('de', A)['name_hex'],
                         u'4ac3bc7267656e204dc3bc6c6c6572')
        self.assertEqual(self.member_info('ja', A)['name_hex'],
                         u'e697a5e69cace8aa9e')
        for listname, expected in (
                ('test', b'J??rgen M??ller <a@example.com>\n'),
                ('de', b'J?rgen M?ller <a@example.com>\n'),
                ('ja', b'??? <a@example.com>\n')):
            res = self.run_ok('list_members', '-f', listname)
            self.assertEqual(res.out_bytes, expected, listname)
            out = os.path.join(self.tmpdir, listname + '.txt')
            self.run_ok('list_members', '-f', '-o', out, listname)
            with open(out, 'rb') as f:
                self.assertEqual(f.read(), expected)
            # Without --fullnames the names do not matter.
            self.assertEqual(
                self.run_ok('list_members', listname).out_bytes,
                b'a@example.com\n')



class CloneMemberTest(MembersBase):
    def make_lists(self):
        self.create_list('test', owner=OWNER)
        self.create_list('other', owner='o2@example.com')
        self.subscribe('test', A, realnames={A: u'Ann A'})
        self.subscribe('test', D, digest=True)
        self.subscribe('other', A)
        self.set_member_option('test', A, 'Moderate')
        self.set_member_option('test', A, 'DontReceiveOwnPosts')
        self.set_member_password('test', A, 'apw')

    def test_clone_member(self):
        self.make_lists()
        # -n: says what would be done, nothing is done.
        res = self.run_ok('clone_member', '-n', '-l', 'test', A,
                          'new@example.com')
        self.assertEqual(res.out, u'processing mailing list: test\n'
                         u'    clone address added: new@example.com\n')
        self.assertEqual(self.members('test'), [A, D])
        # The clone has the options, name, password and kind of delivery of
        # the original; the original is kept; other lists are not touched.
        res = self.run_ok('clone_member', '-l', 'test', A, 'new@example.com')
        self.assertEqual(res.out, u'processing mailing list: test\n'
                         u'    clone address added: new@example.com\n')
        self.assertEqual(self.members('test'), [A, D, 'new@example.com'])
        self.assertEqual(self.members('other'), [A])
        self.assertEqual(self.member_info('test', 'new@example.com'),
                         self.member_info('test', A))
        self.assertIn('Moderate', self.member_info('test', A)['options'])
        self.assertEqual(self.member_lines('test', '-f', '-r'),
                         [u'Ann A <a@example.com>',
                          u'Ann A <new@example.com>'])
        passwords = self.stored_passwords('test')
        self.assertEqual(passwords['new@example.com'], 'apw')
        self.assertEqual(self.member_lines('test', '-m'),
                         [A, 'new@example.com'])
        # Several lists, in the order of the -l options, with the long
        # option; one of them is not a list.
        res = self.run_ok('clone_member', '--listname=other', '--listname',
                          'test', '-l', 'nolist', A, 'a2@example.com')
        self.golden('clone_member_lists', res.out)
        self.assertEqual(self.members('test'), ['a2@example.com', A, D,
                                                'new@example.com'])
        self.assertEqual(self.members('other'), ['a2@example.com', A])
        # A digest member is cloned as a digest member.
        self.run_ok('clone_member', '-q', '-l', 'test', D, 'd2@example.com')
        self.assertEqual(self.members('test', 'digest'), ['d2@example.com', D])
        # -q is quiet, and the address of the original is read in any case.
        res = self.run_ok('clone_member', '--quiet', '-l', 'test',
                          'D@EXAMPLE.COM',
                          'd3@example.com')
        self.assertEqual(res.out, u'')
        self.assertEqual(self.members('test', 'digest'),
                         ['d2@example.com', 'd3@example.com', D])

    def test_clone_member_remove(self):
        self.make_lists()
        res = self.run_ok('clone_member', '-r', '-l', 'test', A,
                          'new@example.com')
        self.assertEqual(res.out, u'processing mailing list: test\n'
                         u'    clone address added: new@example.com\n'
                         u'    original address removed: a@example.com\n')
        self.assertEqual(self.members('test'), [D, 'new@example.com'])
        self.assertEqual(self.members('other'), [A])
        self.assertEqual(self.stored_passwords('test')['new@example.com'],
                         'apw')
        self.assertEqual(self.member_lines('test', '-f', '-r'),
                         [u'Ann A <new@example.com>'])
        self.assertIn('Moderate', self.member_info('test', 'new@example.com')[
            'options'])
        # --remove with --nomodify: it says so, and does nothing.
        res = self.run_ok('clone_member', '--remove', '--nomodify', '-l',
                          'other', A, 'b@example.com')
        self.assertEqual(res.out, u'processing mailing list: other\n'
                         u'    clone address added: b@example.com\n'
                         u'    original address removed: a@example.com\n')
        self.assertEqual(self.members('other'), [A])
        # -q does not silence the "removed" line.
        res = self.run_ok('clone_member', '-q', '-r', '-l', 'other', A,
                          'b@example.com')
        self.assertEqual(res.out, u'    original address removed: '
                         u'a@example.com\n')
        self.assertEqual(self.members('other'), ['b@example.com'])

    @unittest.expectedFailure
    def test_clone_member_quiet_remove_is_quiet(self):
        # Bugs file, 'clone_member --quiet still prints the removal'.
        self.make_lists()
        res = self.run_ok('clone_member', '-q', '-r', '-l', 'other', A,
                          'b@example.com')
        self.assertEqual(res.out, u'')

    def test_clone_member_all_lists(self):
        self.make_lists()
        # Without -l every list is scanned (the site list too); the order
        # of the lists is not defined.
        res = self.run_ok('clone_member', A, 'new@example.com')
        self.assertEqual(sorted(res.out.splitlines()), [
            u'    address not found: a@example.com',
            u'    clone address added: new@example.com',
            u'    clone address added: new@example.com',
            u'processing mailing list: mailman',
            u'processing mailing list: other',
            u'processing mailing list: test'])
        self.assertEqual(self.members('test'), [A, D, 'new@example.com'])
        self.assertEqual(self.members('other'), [A, 'new@example.com'])

    def test_clone_member_admin(self):
        self.make_lists()
        self.configure('test', owner=[OWNER, 'o3@example.com'])
        # -a: the address is looked for among the owners too; a member who
        # is not an owner (and the owner who is no member) give notes.
        res = self.run_ok('clone_member', '-a', '-l', 'test', OWNER,
                          'newowner@example.com')
        self.golden('clone_member_admin', res.out)
        self.assertEqual(self.owners('test'), [
            'newowner@example.com', 'o3@example.com', OWNER])
        # -r removes the old owner.
        res = self.run_ok('clone_member', '-a', '-r', '-l', 'test', OWNER,
                          'second@example.com')
        self.assertEqual(res.out, u'''\
processing mailing list: test
    scanning list owners: newowner@example.com o3@example.com owner@example.com

    new list owners: newowner@example.com o3@example.com second@example.com
    address not found: owner@example.com
''')
        self.assertEqual(self.owners('test'), [
            'newowner@example.com', 'o3@example.com', 'second@example.com'])
        # -n changes nothing.
        res = self.run_ok('clone_member', '-a', '-n', '-l', 'test',
                          'o3@example.com', 'o4@example.com')
        self.assertIn(u'    new list owners: newowner@example.com '
                      u'o3@example.com o4@example.com second@example.com',
                      res.out)
        self.assertEqual(self.owners('test'), [
            'newowner@example.com', 'o3@example.com', 'second@example.com'])
        # An address that is not an owner: no change.
        res = self.run_ok('clone_member', '-a', '-l', 'other', A,
                          'z@example.com')
        self.assertEqual(res.out, u'''\
processing mailing list: other
    scanning list owners: o2@example.com
(no change)
    clone address added: z@example.com
''')
        self.assertEqual(self.owners('other'), ['o2@example.com'])
        # Without -a the owners are left alone.
        res = self.run_ok('clone_member', '-l', 'test', 'o3@example.com',
                          'o5@example.com')
        self.assertEqual(res.out, u'processing mailing list: test\n'
                         u'    address not found: o3@example.com\n')

    def test_clone_member_problems(self):
        self.make_lists()
        self.configure('test', ban_list=['banned@example.com'])
        res = self.run_ok('clone_member', '-l', 'test', 'nosuch@example.com',
                          'x@example.com')
        self.assertEqual(res.out, u'processing mailing list: test\n'
                         u'    address not found: nosuch@example.com\n')
        res = self.run_ok('clone_member', '-l', 'test', D,
                          'banned@example.com')
        self.assertEqual(res.out, u'processing mailing list: test\n'
                         u'    Banned address (matched banned@example.com)\n')
        res = self.run_ok('clone_member', '-l', 'test', D, A)
        self.assertEqual(res.out, u'processing mailing list: test\n'
                         u'    clone address is already a member: '
                         u'a@example.com\n')
        self.assertEqual(self.members('test'), [A, D])
        # Unknown list: said on stdout, exit code 0.
        res = self.run_ok('clone_member', '-l', 'nolist', A, 'x@example.com')
        self.assertEqual(res.out,
                         u'Error opening list "nolist", skipping.\n\n')
        # A bad new address, wrong argument counts, bad option.
        res = self.run_bin('clone_member', '-l', 'test', D, 'bad')
        self.assert_usage_error(res, 'clone_member',
                                'Not a valid email address: bad')
        for args in (['x@example.com'], [A, B, C], ['-x', A, B]):
            self.assert_usage_error(self.run_bin('clone_member', *args),
                                    'clone_member')
        res = self.run_ok('clone_member', '-h')
        self.assertTrue(res.out.startswith(USAGE_FIRST_LINES['clone_member']))
        self.assertEqual(self.members('test'), [A, D])
        self.assertEqual(self.members('other'), [A])



class PasswordToolsTest(MembersBase):
    def test_change_pw_non_ascii_password(self):
        # The password is the bytes typed (UTF-8 here), printed back as
        # they are; the list's password is the digest of those bytes.
        self.create_list('test', owner=OWNER)
        res = self.run_ok('change_pw', '-q', '-l', 'test', '-p',
                          u'geh\xebim')
        self.assertEqual(res.out_bytes,
                         b'New test password: geh\xc3\xabim\n')
        self.assertTrue(self.list_password_ok('test', u'geh\xebim'))

    def make_lists(self):
        self.create_list('test', owner=OWNER)
        self.create_list('de', owner=OWNER, language='de')
        self.create_list('other', owner='o2@example.com')
        self.configure('other', owner=['o2@example.com', 'o3@example.com'])

    def test_change_pw(self):
        self.make_lists()
        self.assertTrue(self.list_password_ok('test', 'adminpw'))
        res = self.run_ok('change_pw', '-l', 'test', '-p', 'newpw')
        self.assertEqual(res.out, u'New test password: newpw\n')
        self.assertTrue(self.list_password_ok('test', 'newpw'))
        self.assertFalse(self.list_password_ok('test', 'adminpw'))
        self.assertTrue(self.list_password_ok('other', 'adminpw'))
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[OWNER]])
        self.assert_delivered_golden('bin_change_pw_notice', msgs[0])
        # -q: no mail (the control above shows that there is one).
        res = self.run_ok('change_pw', '--quiet', '--listname=test',
                          '--password=newer')
        self.assertEqual(res.out, u'New test password: newer\n')
        self.assertTrue(self.list_password_ok('test', 'newer'))
        self.assertEqual(self.sent(), [])
        # The notice goes to every owner, in the list's language.
        res = self.run_ok('change_pw', '-l', 'de', '-l', 'OTHER', '-p', 'pw')
        self.assertEqual(sorted(res.out.splitlines()), [
            u'New de password: pw', u'New other password: pw'])
        msgs = self.sent()
        self.assertEqual(sorted(tuple(m.rcpttos) for m in msgs),
                         [('o2@example.com', 'o3@example.com'), (OWNER,)])
        self.assert_delivered_golden('bin_change_pw_notice_de',
                                     self.only(msgs, OWNER))
        self.assert_delivered_golden(
            'bin_change_pw_notice_two_owners',
            [m for m in msgs if len(m.rcpttos) == 2][0])
        self.assertTrue(self.list_password_ok('de', 'pw'))
        self.assertTrue(self.list_password_ok('other', 'pw'))
        self.assertTrue(self.list_password_ok('test', 'newer'))

    def test_change_pw_all_and_domain(self):
        self.make_lists()
        self.configure('other', host_name='other.example')
        res = self.run_ok('change_pw', '-q', '-a', '-p', 'allpw')
        self.assertEqual(sorted(res.out.splitlines()), [
            u'New de password: allpw', u'New mailman password: allpw',
            u'New other password: allpw', u'New test password: allpw'])
        for name in ('test', 'de', 'other', 'mailman'):
            self.assertTrue(self.list_password_ok(name, 'allpw'), name)
        res = self.run_ok('change_pw', '-q', '--all', '-p', 'x')
        self.assertEqual(len(res.out.splitlines()), 4)
        # -d: the lists of the virtual domain (host_name) only.
        res = self.run_ok('change_pw', '-q', '-d', 'other.example', '-p',
                          'dompw')
        self.assertEqual(res.out, u'New other password: dompw\n')
        self.assertTrue(self.list_password_ok('other', 'dompw'))
        self.assertTrue(self.list_password_ok('test', 'x'))
        res = self.run_ok('change_pw', '-q', '--domain=localhost.localdomain',
                          '-d', 'other.example', '-p', 'both')
        self.assertEqual(len(res.out.splitlines()), 4)
        # A domain without lists, and no selection: nothing to do.
        for args in (['-d', 'nowhere.example'], [], ['-p', 'x']):
            res = self.run_bin('change_pw', *args)
            self.assertEqual((res.rc, res.out, res.err),
                             (0, u'', u'Nothing to do.\n'), args)
        self.assertEqual(self.sent(), [])

    def test_change_pw_random(self):
        self.make_lists()
        res = self.run_ok('change_pw', '-l', 'test')
        found = re.match(r'New test password: ([a-z]{10})\n$', res.out)
        self.assertTrue(found, res.out)
        password = found.group(1)
        self.assertTrue(self.list_password_ok('test', password))
        self.assertFalse(self.list_password_ok('test', 'adminpw'))
        msgs = self.sent()
        self.assertEqual([m.rcpttos for m in msgs], [[OWNER]])
        # The generated password is the one in the notice.  It is the
        # only value that differs between runs and is masked.
        self.assertEqual(
            re.findall(br'(?m)^    ([a-z]{10})$', msgs[0].data),
            [to_bytes(password)])
        self.assert_delivered_golden(
            'bin_change_pw_notice_random', msgs[0],
            mask=[(r'(?m)^    [a-z]{10}$', '    <PASSWORD>')])
        self.golden('change_pw_random', res.out.replace(
            password, u'<PASSWORD>'))
        # Two runs give two passwords.
        res = self.run_ok('change_pw', '-q', '-a')
        passwords = [re.match(r'New \w+ password: ([a-z]{10})$', l).group(1)
                     for l in res.out.splitlines()]
        self.assertEqual(len(passwords), 4)
        self.assertEqual(len(set(passwords)), 4)
        self.assertNotIn(password, passwords)
        for line in res.out.splitlines():
            name, pw = re.match(r'New (\w+) password: (\w+)$', line).groups()
            self.assertTrue(self.list_password_ok(name, pw), name)

    def test_change_pw_errors(self):
        self.make_lists()
        res = self.run_bin('change_pw', '-l', 'nolist')
        self.assertEqual((res.rc, res.out), (1, u''))
        self.assertTrue(res.err.startswith(USAGE_FIRST_LINES['change_pw']))
        self.assertIn(u'No such list "nolist"', res.err)
        res = self.run_bin('change_pw', '-l', 'test', '-p', '')
        self.assert_usage_error(res, 'change_pw',
                                'Empty list passwords are not allowed')
        res = self.run_bin('change_pw', 'extra', 'args')
        self.assert_usage_error(res, 'change_pw', 'Bad arguments: extra args')
        res = self.run_bin('change_pw', '-x')
        self.assert_usage_error(res, 'change_pw', 'option -x not recognized')
        # Nothing was changed or sent; a good run follows.
        for name in ('test', 'de', 'other'):
            self.assertTrue(self.list_password_ok(name, 'adminpw'), name)
        self.assertEqual(self.sent(), [])
        res = self.run_ok('change_pw', '-h')
        self.assertTrue(res.out.startswith(USAGE_FIRST_LINES['change_pw']))

    def test_reset_pw(self):
        self.create_list('test', owner=OWNER)
        self.subscribe('test', A, B)
        self.subscribe('test', D, digest=True)
        self.set_member_password('test', A, 'apw')
        before = self.stored_passwords('test')
        self.assertEqual(before[A], 'apw')

        # Without -v nothing is printed (the withlist messages are off).
        res = self.run_ok('withlist', '-l', '-q', '-r', 'reset_pw', 'test')
        self.assertEqual(res.out, u'')
        after = self.stored_passwords('test')
        self.assertEqual(sorted(after), [A, B, D])
        for member in after:
            self.assertTrue(MEMBER_PW.match(after[member]), member)
            self.assertNotEqual(after[member], before[member], member)

        # -v / --verbose: the header, then a line per member (dictionary
        # order) with the new password, in a column of 40.
        for option in ('-v', '--verbose'):
            res = self.run_ok('withlist', '-l', '-q', '-r', 'reset_pw',
                              'test', option)
            lines = res.out.splitlines()
            self.assertEqual(lines[0], u'Changing passwords for list: test')
            shown = {}
            for line in lines[1:]:
                found = re.match(r'New password for member +(\S+): '
                                 r'([a-z]{8})$', line)
                self.assertTrue(found, line)
                self.assertEqual(len(line.split(u':')[0]),
                                 len(u'New password for member ') + 40)
                shown[found.group(1)] = found.group(2)
            self.assertEqual(shown, self.stored_passwords('test'))
            self.assertNotEqual(shown[A], after[A])
        self.golden('reset_pw_verbose', u'\n'.join(
            [lines[0]] + sorted(
                re.sub(r'[a-z]{8}$', '<PASSWORD>', l) for l in lines[1:])))
        # Nothing is mailed.
        self.assertEqual(self.sent(), [])

    def test_reset_pw_errors(self):
        self.create_list('test', owner=OWNER)
        self.subscribe('test', A)
        before = self.stored_passwords('test')
        res = self.run_bin('withlist', '-l', '-q', '-r', 'reset_pw', 'test',
                           '-x')
        self.assertEqual((res.rc, res.out), (1, u''))
        self.assertTrue(res.err.startswith(
            u'Reset the passwords for members of a mailing list.'))
        self.assertEqual(res.err.rstrip(u'\n').split(u'\n')[-1],
                         u'option -x not recognized')
        self.assertEqual(self.stored_passwords('test'), before)
        # Run by itself, the script only prints its usage.
        res = self.run_ok('reset_pw.py')
        self.assertTrue(res.out.startswith(
            u'Reset the passwords for members of a mailing list.'))
        self.assertEqual(self.stored_passwords('test'), before)



class OwnersAdminsListsTest(MembersBase):
    def make_lists(self):
        self.create_list('test', owner=OWNER)
        self.create_list('other', owner='o2@example.com')
        self.create_list('de', owner='o1@example.com', language='de')
        self.configure('test', moderator=['mod@example.com'])
        self.configure('other', owner=['o2@example.com', OWNER])

    def groups(self, res):
        """{list: sorted addresses} from list_owners -w output."""
        found, current = {}, None
        for line in res.out.splitlines():
            if line.startswith(u'\t'):
                found[current].append(line[1:])
            else:
                current = line
                found[current] = []
        return dict((k, sorted(v)) for k, v in found.items())

    def test_list_owners_admins(self):
        self.make_lists()
        # list_owners: unique addresses, sorted, over the lists named (names
        # in any case); -m adds the moderators.
        res = self.run_ok('list_owners', 'test', 'OTHER')
        self.assertEqual(res.out, u'o2@example.com\nowner@example.com\n')
        res = self.run_ok('list_owners', '--moderators', 'test')
        self.assertEqual(res.out, u'mod@example.com\nowner@example.com\n')
        res = self.run_ok('list_owners', '-m', 'other', 'test')
        self.assertEqual(res.out, u'mod@example.com\no2@example.com\n'
                         u'owner@example.com\n')
        # -w: by list, in the order given, each list's addresses sorted.
        res = self.run_ok('list_owners', '-w', 'test', 'other')
        self.golden('list_owners_with_listnames', res.out)
        res = self.run_ok('list_owners', '--with-listnames', '-m', 'other',
                          'test')
        self.assertEqual(res.out, u'other\n\to2@example.com\n'
                         u'\towner@example.com\ntest\n\tmod@example.com\n'
                         u'\towner@example.com\n')
        # No list names: all the lists of the site (order of the lists is
        # the directory's).
        res = self.run_ok('list_owners')
        self.assertEqual(res.out.splitlines(), [
            'o1@example.com', 'o2@example.com', 'owner@example.com',
            'site-owner@localhost.localdomain'])
        res = self.run_ok('list_owners', '-w', '-m')
        self.assertEqual(self.groups(res), {
            'de': ['o1@example.com'], 'mailman': [
                'site-owner@localhost.localdomain'],
            'other': ['o2@example.com', OWNER],
            'test': ['mod@example.com', OWNER]})
        res = self.run_ok('list_owners', '-h')
        self.assertTrue(res.out.startswith(USAGE_FIRST_LINES['list_owners']))
        res = self.run_bin('list_owners', '-x')
        self.assert_usage_error(res, 'list_owners', 'option -x not recognized')

        # list_admins: one line per list in the order given.
        res = self.run_ok('list_admins', 'test', 'OTHER', 'de')
        self.golden('list_admins', res.out)
        res = self.run_ok('list_admins', '-a')
        self.assertEqual(sorted(res.out.splitlines()), [
            u'List: de, \tOwners: o1@example.com',
            u'List: mailman, \tOwners: site-owner@localhost.localdomain',
            u'List: other, \tOwners: o2@example.com, owner@example.com',
            u'List: test, \tOwners: owner@example.com'])
        res = self.run_ok('list_admins', '--all')
        self.assertEqual(len(res.out.splitlines()), 4)
        # Virtual hosts: by the list's host_name.
        self.configure('other', host_name='other.example')
        res = self.run_ok('list_admins', '-v', 'other.example')
        self.assertEqual(res.out, u'List: other, \tOwners: o2@example.com, '
                         u'owner@example.com\n')
        res = self.run_ok('list_admins', '--all-vhost=localhost.localdomain')
        self.assertEqual(sorted(res.out.splitlines()), [
            u'List: de, \tOwners: o1@example.com',
            u'List: mailman, \tOwners: site-owner@localhost.localdomain',
            u'List: test, \tOwners: owner@example.com'])
        res = self.run_ok('list_admins', '-v', 'nowhere.example')
        self.assertEqual(res.out, u'')
        # An unknown list is said on stdout and the rest goes on; no names
        # print nothing; a bad option is a usage error.
        res = self.run_ok('list_admins', 'nolist', 'test')
        self.assertEqual(res.out, u'No such list: nolist\n'
                         u'List: test, \tOwners: owner@example.com\n')
        res = self.run_ok('list_admins')
        self.assertEqual(res.out, u'')
        res = self.run_bin('list_admins', '-x')
        self.assert_usage_error(res, 'list_admins', 'option -x not recognized')
        res = self.run_ok('list_admins', '-h')
        self.assertTrue(res.out.startswith(USAGE_FIRST_LINES['list_admins']))

    def test_list_owners_unknown_list_crashes(self):
        # Bugs file, 'list_owners shows a traceback for an unknown list'.
        self.make_lists()
        self.allow_errors = True
        res = self.run_bin('list_owners', 'nolist')
        self.assertEqual((res.rc, res.out), (1, u''))
        self.assertIn(u'MMUnknownListError', res.err)
        # The lists before it are not printed.
        res = self.run_bin('list_owners', 'test', 'nolist')
        self.assertEqual((res.rc, res.out), (1, u''))

    @unittest.expectedFailure
    def test_list_owners_unknown_list_is_reported(self):
        self.make_lists()
        res = self.run_bin('list_owners', 'nolist')
        self.assertNotIn(u'Traceback', res.err)

    def test_list_lists_options(self):
        self.make_lists()
        self.configure('test', description='A test list')
        self.configure('other', description='The other list, kept private',
                       advertised=0, archive_private=1,
                       web_page_url='http://lists.other.example/mailman/')
        # Sorted by name; the real names are right-aligned.
        text = self.transcript(
            ['list_lists'],
            ['list_lists', '-a'],
            ['list_lists', '--advertised'],
            ['list_lists', '-b'],
            ['list_lists', '--bare', '-a'],
            ['list_lists', '-p'],
            ['list_lists', '--public-archive', '-b'],
            ['list_lists', '-a', '-p'],
            ['list_lists', '-V', 'lists.other.example'],
            ['list_lists', '--virtual-host-overview=localhost.localdomain'],
            ['list_lists', '-b', '-V', 'lists.other.example'],
            ['list_lists', '-V', 'nowhere.example'],
            ['list_lists', '-b', '-V', 'nowhere.example'],
            ['list_lists', '-b', '-p', '-V', 'lists.other.example'],
        )
        self.golden('list_lists_options', text)
        res = self.run_bin('list_lists', '-x')
        self.assert_usage_error(res, 'list_lists', 'option -x not recognized')
        res = self.run_ok('list_lists', '-h')
        self.assertTrue(res.out.startswith(USAGE_FIRST_LINES['list_lists']))
        # Arguments are ignored.
        self.assertEqual(self.run_ok('list_lists', '-b', 'whatever').out,
                         u'de\nmailman\nother\ntest\n')

    def test_list_lists_descriptions(self):
        self.create_list('test', owner=OWNER)
        self.create_list('de', owner=OWNER, language='de')
        self.create_list('longname', owner=OWNER)
        self.configure('test', description='x' * 100)
        self.configure('de', description=u'Liste f\xfcr \xc4nderungen')
        self.configure('longname', real_name='Longname',
                       description='description of the list')
        # The descriptions are written in the charset of the locale:
        # under C.UTF-8 as under en_US.UTF-8, whose output Python
        # encodes strictly.
        expected = [
            b'4 matching mailing lists found:',
            b'          De - Liste f\xc3\xbcr \xc3\x84nderungen',
            b'    Longname - description of the list',
            b'     Mailman - [no description available]',
            b'        Test - ' + b'x' * 69,
            b'']
        # The real names take the width of the longest (8): the description
        # is cut to 77 - 8 characters, the one of a list without one is
        # '[no description available]'.
        self.assertEqual(self.run_ok('list_lists').out_bytes.split(b'\n'),
                         expected)
        self.env['PYTHONIOENCODING'] = 'utf-8:strict'
        self.assertEqual(self.run_ok('list_lists').out_bytes.split(b'\n'),
                         expected)
        # In an ISO-8859-1 locale (de_DE) they are its bytes.
        self.env['PYTHONIOENCODING'] = 'iso-8859-1:strict'
        self.assertEqual(
            self.run_ok('list_lists').out_bytes.split(b'\n')[1],
            b'          De - Liste f\xfcr \xc4nderungen')

    RU_WORD = u'\u0420\u0443\u0441\u0441\u043a\u0438\u0439'

    def test_list_lists_description_outside_the_locale(self):
        # A Russian description on an output whose charset (ISO-8859-1,
        # as under a locale such as de_DE) cannot hold it: one '?' for
        # each character.  2.1.39 printed the stored bytes.
        self.create_list('ru', owner=OWNER, language='ru')
        self.configure('ru', description=self.RU_WORD)
        self.env['PYTHONIOENCODING'] = 'iso-8859-1:strict'
        res = self.run_ok('list_lists')
        self.assertEqual(res.out_bytes.split(b'\n')[2],
                         b'         Ru - ???????')



class AddressFormsTest(MembersBase):
    def test_address_case_handling(self):
        self.create_list('test', owner='Owner@Example.COM')
        self.create_list('other', owner='o2@example.com')
        # Cases, plus signs and display names are accepted the same way by
        # every tool.  The key of a member is the lower-case address; the
        # address is stored as given with the domain in lower case.
        path = self.write('members.txt',
                          u'Member@Example.COM\n'
                          u'Zoe <Zoe+Tag@Example.COM>\n'
                          u'"Doe, John" <John.Doe@EXAMPLE.com>\n')
        res = self.run_ok('add_members', '-w', 'n', '-a', 'n', '-r', path,
                          'test')
        self.assertEqual(res.out, u'''\
Subscribed: Member@Example.COM
Subscribed: Zoe <Zoe+Tag@Example.COM>
Subscribed: "Doe, John" <John.Doe@EXAMPLE.com>
''')
        self.assertEqual(self.members('test'), [
            'john.doe@example.com', 'member@example.com',
            'zoe+tag@example.com'])
        self.assertEqual(self.member_lines('test'), [
            'john.doe@example.com', 'member@example.com',
            'zoe+tag@example.com'])
        self.assertEqual(self.member_lines('test', '-p'), [
            'John.Doe@example.com', 'Member@example.com',
            'Zoe+Tag@example.com'])
        self.assertEqual(self.member_lines('test', '-f', '-p'), [
            '"Doe, John" <John.Doe@example.com>', 'Member@example.com',
            'Zoe <Zoe+Tag@example.com>'])
        # The same member in another case: already a member.
        res = self.run_ok('add_members', '-w', 'n', '-a', 'n', '-r', '-',
                          'TEST', stdin=b'MEMBER@example.com\n'
                          b'zoe+tag@EXAMPLE.COM\nZoe+TAG@example.com\n')
        self.assertEqual(res.out, u'Already a member: MEMBER@example.com\n'
                         u'Already a member: zoe+tag@EXAMPLE.COM\n'
                         u'Already a member: Zoe+TAG@example.com\n')
        self.assertEqual(len(self.members('test')), 3)
        # find_member ignores the case and shows the stored address.
        res = self.run_ok('find_member', 'MEMBER@', r'zoe\+TAG', 'JOHN')
        self.assertEqual(res.out, u'''\
John.Doe@example.com found in:
     test
Member@example.com found in:
     test
Zoe+Tag@example.com found in:
     test
''')
        res = self.run_ok('find_member', '-w', '-l', 'test', '^owner@')
        self.assertEqual(res.out, u'Owner@Example.COM found in:\n'
                         u'     test (as owner)\n')
        # sync_members: the same addresses, in other cases, change nothing.
        res = self.run_ok('sync_members', '-f', '-', 'test', stdin=
                          b'MEMBER@EXAMPLE.COM\nzoe+tag@example.com\n'
                          b'john.doe@example.com\n')
        self.assertEqual(res.out, u'Nothing to do.\n')
        # clone_member: the old address in any case, the new one as given
        # (domain in lower case); -a finds the owner in any case.
        res = self.run_ok('clone_member', '-a', '-l', 'test',
                          'OWNER@example.com', 'New.Owner@Example.COM')
        self.assertEqual(self.owners('test'), ['New.Owner@Example.COM',
                                               'Owner@Example.COM'])
        res = self.run_ok('clone_member', '-l', 'test', 'MEMBER@EXAMPLE.COM',
                          'Clone+x@Example.COM')
        self.assertEqual(res.out, u'processing mailing list: test\n'
                         u'    clone address added: Clone+x@Example.COM\n')
        # (unlike add_members, clone_member keeps the case of the new
        # address's domain: KNOWN-BUGS, 'clone_member keeps the case of the
        # domain')
        # (pinned here; the correct behaviour is asserted by the
        # expectedFailure test test_clone_member_domain_case_is_folded)
        self.assertEqual(self.member_lines('test', '-p'), [
            'Clone+x@Example.COM', 'John.Doe@example.com',
            'Member@example.com',
            'Zoe+Tag@example.com'])
        # The member is found in any case too.
        self.assertEqual(self.member_info('test', 'ZOE+TAG@EXAMPLE.COM')[
            'delivery'], 'ENABLED')
        # remove_members in any case; the goodbye message goes to the
        # address as it was typed.
        self.run_ok('remove_members', 'test', 'MEMBER@Example.com',
                    'ZOE+tag@example.com')
        self.assertEqual(self.members('test'), [
            'clone+x@example.com', 'john.doe@example.com'])
        msgs = self.sent()
        self.assertEqual(sorted(m.rcpttos[0] for m in msgs),
                         ['MEMBER@Example.com', 'ZOE+tag@example.com'])
        # change_pw's list name is case-insensitive as well.
        res = self.run_ok('change_pw', '-q', '-l', 'TEST', '-p', 'pw')
        self.assertEqual(res.out, u'New test password: pw\n')



class CloneDomainCaseTest(MembersBase):
    @unittest.expectedFailure
    def test_clone_member_domain_case_is_folded(self):
        # Bugs file, 'clone_member keeps the case of the new address's
        # domain': add_members stores Member@example.com.
        self.create_list('test', owner=OWNER)
        self.subscribe('test', A)
        self.run_ok('clone_member', '-l', 'test', A, 'Clone+x@Example.COM')
        self.assertIn('Clone+x@example.com',
                      self.member_lines('test', '-p'))



class CLocaleTest(MembersBase):
    def setUp(self):
        super(CLocaleTest, self).setUp()
        self.env['LC_ALL'] = 'C'
        self.env['LANG'] = 'C'

    def test_list_members_fullnames_in_the_c_locale(self):
        # list_members encodes with the default encoding, not the locale,
        # so the output is the same as in C.UTF-8.
        self.create_list('test', owner=OWNER)
        self.subscribe('test', A, realnames={A: u'J\xfcrgen'})
        res = self.run_ok('list_members', '-f', 'test')
        self.assertEqual(res.out_bytes, b'J??rgen <a@example.com>\n')

    def test_list_lists_latin1_description_in_the_c_locale(self):
        # Python writes UTF-8 in the C locale.
        self.create_list('de', owner=OWNER, language='de')
        self.configure('de', description=b'Liste f\xfcr \xc4nderungen')
        res = self.run_ok('list_lists')
        self.assertEqual(res.out_bytes, (
            b'2 matching mailing lists found:\n'
            b'         De - Liste f\xc3\xbcr \xc3\x84nderungen\n'
            b'    Mailman - [no description available]\n'))



class HelpTextsTest(MembersBase):
    def test_help_texts(self):
        # The usage text of each tool, with the form that prints it: they
        # print it on stdout and exit with 0.
        commands = [
            ('add_members', ['add_members', '-h', 'test']),
            ('remove_members', ['remove_members', '-h']),
            ('sync_members', ['sync_members', '-h']),
            ('find_member', ['find_member', '-h']),
            ('list_members', ['list_members', '-h']),
            ('clone_member', ['clone_member', '-h']),
            ('change_pw', ['change_pw', '-h']),
            ('list_owners', ['list_owners', '-h']),
            ('list_admins', ['list_admins', '-h']),
            ('list_lists', ['list_lists', '-h']),
            ('reset_pw', ['reset_pw.py']),
        ]
        self.create_list('test', owner=OWNER)
        for name, args in commands:
            res = self.run_ok(*args)
            self.golden('help_' + name, res.out)
