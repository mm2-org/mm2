# -*- coding: utf-8 -*-
"""Who gets a post (Handlers/CalcRecips.py) beyond the plain member list,
and held posts approved or discarded by mail (MailList.ProcessConfirmation
for a held message, reached through the confirm command).

regular_exclude_lists and regular_include_lists name other lists of the
installation ("sibling lists"): the members of an exclude list do not get
a post that is also addressed (To: or Cc:) to that list, as they get the
list's own copy; the members of an include list get a post that is not
addressed to it, as if they were members."""
from __future__ import print_function

from mmtest.mailflow import HOST
from mmtest.moderation import ModerationBase

A = 'a@example.com'
B = 'b@example.com'
C = 'c@example.com'
D = 'd@example.com'
OTHER = 'other@' + HOST



class SiblingBase(ModerationBase):
    def setUp(self):
        super(SiblingBase, self).setUp()
        self.create_list('test')
        self.subscribe('test', A, B)
        self.create_list('other')
        self.subscribe('other', B, C)

    def rcpts(self, msgs):
        return sorted(r for m in msgs for r in m.rcpttos)

    def post_to_test(self, sender=A, cc=None):
        headers = (u'Cc: %s' % cc,) if cc else ()
        return self.rcpts(self.flow('test', self.raw(
            u'Body\n', sender=sender, headers=headers)))



class ExcludeListTest(SiblingBase):
    def test_members_of_a_list_in_cc_are_left_out(self):
        # regular_exclude_ignore is on by default (see below).
        self.configure('test', regular_exclude_lists=[OTHER],
                       regular_exclude_ignore=False)
        # Not addressed to the other list: everybody.
        self.assertEqual(self.post_to_test(), [A, B])
        # Cc: other: B gets other's copy instead.
        self.assertEqual(self.post_to_test(cc=OTHER), [A])
        # The comparison ignores case.
        self.assertEqual(self.post_to_test(cc=OTHER.upper()), [A])

    def test_disabled_members_of_the_exclude_list_are_not_left_out(self):
        # Only members with delivery enabled are taken away: a member who
        # gets nothing from the other list still gets this list's copy.
        self.configure('test', regular_exclude_lists=[OTHER],
                       regular_exclude_ignore=False)
        self.set_delivery_status('other', B, 'BYUSER')
        self.assertEqual(self.post_to_test(cc=OTHER), [A, B])

    def test_exclude_ignore_needs_a_sender_of_the_other_list(self):
        # regular_exclude_ignore (the default): exclude only if the sender
        # is a member of the other list, too.
        self.configure('test', regular_exclude_lists=[OTHER])
        self.assertEqual(self.post_to_test(sender=A, cc=OTHER), [A, B])
        self.subscribe('other', A)
        self.assertEqual(self.post_to_test(sender=A, cc=OTHER), [])
        # B is in both lists, and is the sender: excluded as well.
        self.assertEqual(self.post_to_test(sender=B, cc=OTHER), [])

    def test_exclude_ignore_with_an_equivalent_domain(self):
        # The sender's address in an equivalent domain counts as the member.
        self.configure('test', regular_exclude_lists=[OTHER],
                       regular_exclude_ignore=True)
        self.configure('other', equivalent_domains=u'example.com,example.net')
        self.subscribe('test', 'c@example.net')
        self.assertEqual(self.post_to_test(sender='c@example.net', cc=OTHER),
                         [A, 'c@example.net'])

    def test_bad_exclude_lists_are_logged_and_skipped(self):
        self.allow_errors = True
        self.create_list('far')
        self.configure('far', host_name=u'far.example')
        self.configure('test', regular_exclude_lists=[
            'test@' + HOST, 'nosuch@' + HOST, 'far@' + HOST],
            regular_exclude_ignore=False)
        cc = u'test@%s, nosuch@%s, far@%s' % (HOST, HOST, HOST)
        self.assertEqual(self.post_to_test(cc=cc), [A, B])
        log = self.log('error')
        self.assertIn(u'Exclude list test@%s is a self reference.' % HOST,
                      log)
        self.assertIn(u'Exclude list nosuch@%s not found.' % HOST, log)
        self.assertIn(u'Exclude list far@%s is not in the same domain.' % HOST,
                      log)



class IncludeListTest(SiblingBase):
    def test_members_of_an_include_list_get_the_post(self):
        self.configure('test', regular_include_lists=[OTHER])
        self.assertEqual(self.post_to_test(), [A, B, C])
        # Addressed to the other list as well: they get its copy instead.
        self.assertEqual(self.post_to_test(cc=OTHER), [A, B])
        # Disabled members of the other list do not.
        self.set_delivery_status('other', C, 'BYUSER')
        self.assertEqual(self.post_to_test(), [A, B])

    def test_digest_members_of_the_include_list_are_left_out(self):
        self.configure('test', regular_include_lists=[OTHER])
        self.subscribe('other', D, digest=True)
        self.assertEqual(self.post_to_test(), [A, B, C])

    def test_bad_include_lists_are_logged_and_skipped(self):
        self.allow_errors = True
        self.create_list('far')
        self.subscribe('far', D)
        self.configure('far', host_name=u'far.example')
        # The post must not be addressed to the list itself for its self
        # reference to be looked at.
        self.configure('test', regular_include_lists=[
            'test@' + HOST, 'nosuch@' + HOST, 'far@' + HOST],
            require_explicit_destination=False)
        msgs = self.flow('test', self.raw(u'Body\n', sender=A,
                                          to='someone@example.com'))
        self.assertEqual(self.rcpts(msgs), [A, B])
        log = self.log('error')
        self.assertIn(u'Include list test@%s is a self reference.' % HOST,
                      log)
        self.assertIn(u'Include list nosuch@%s not found.' % HOST, log)
        self.assertIn(u'Include list far@%s is not in the same domain.' % HOST,
                      log)



class NotMetooTest(SiblingBase):
    def test_not_metoo_sender_with_delivery_disabled(self):
        # The sender does not want their own posts and gets no mail at all:
        # there is no copy to take away, and the others get the post.
        self.set_member_option('test', A, 'DontReceiveOwnPosts', 1)
        self.set_delivery_status('test', A, 'BYUSER')
        self.assertEqual(self.post_to_test(sender=A), [B])



class HeldPostConfirmedByMailTest(ModerationBase):
    """The notice of a held post to the moderators carries a message to
    <list>-request with "Subject: confirm <cookie>".  Sent back with an
    Approved: password it approves the post, without one it discards it."""

    STRANGER = 'stranger@example.org'

    def setUp(self):
        super(HeldPostConfirmedByMailTest, self).setUp()
        self.create_list('test')
        self.subscribe('test', A, B)
        self.configure('test', respond_to_post_requests=False)

    def hold(self):
        msgs = self.flow('test', self.make_message(sender=self.STRANGER,
                                                   subject='Held one'))
        self.assertEqual(len(self.held('test')), 1)
        return self.confirm_cookie(self.only(msgs, self.owner()))

    def confirm(self, cookie, body=u'\n', headers=()):
        raw = self.raw(body, sender='mod@example.com',
                       to='test-request@' + HOST,
                       subject=u'confirm ' + cookie, headers=headers)
        return self.flow('test', raw, script='request')

    def reply_text(self, msgs):
        return self.raw_str(self.only(msgs, 'mod@example.com'))

    def test_approved_header_approves(self):
        cookie = self.hold()
        msgs = self.confirm(cookie, headers=(u'Approved: adminpw',))
        self.assertEqual(self.held('test'), [])
        self.assert_posted(msgs)
        self.assertIn(u'Confirmation succeeded (Approve)',
                      self.reply_text(msgs))
        self.assertIn(u'held message approved', self.log('vette'))
        # The cookie is used up.
        msgs = self.confirm(cookie, headers=(u'Approved: adminpw',))
        self.assertIn(u'Invalid confirmation string', self.reply_text(msgs))

    def test_approve_header_approves(self):
        cookie = self.hold()
        msgs = self.confirm(cookie, headers=(u'Approve: adminpw',))
        self.assert_posted(msgs)

    def test_approved_line_in_the_body(self):
        cookie = self.hold()
        msgs = self.confirm(cookie, body=u'\n\nApproved: adminpw\nmore\n')
        self.assert_posted(msgs)
        self.assertIn(u'Confirmation succeeded (Approve)',
                      self.reply_text(msgs))

    def test_only_the_first_body_line_counts(self):
        cookie = self.hold()
        msgs = self.confirm(cookie, body=u'Hello\nApproved: adminpw\n')
        # The first non-blank line is not an Approved: line: a discard.
        self.assertEqual(self.held('test'), [])
        self.assertIn(u'Confirmation succeeded (Discard)',
                      self.reply_text(msgs))
        self.assertEqual([m for m in msgs if A in m.rcpttos], [])

    def test_no_password_discards(self):
        cookie = self.hold()
        msgs = self.confirm(cookie)
        self.assertEqual(self.held('test'), [])
        self.assertEqual([m.rcpttos for m in msgs], [['mod@example.com']])
        self.assertIn(u'Confirmation succeeded (Discard)',
                      self.reply_text(msgs))
        self.assertIn(u'Discarded posting', self.log('vette'))

    def test_wrong_password_keeps_the_post_held(self):
        cookie = self.hold()
        msgs = self.confirm(cookie, headers=(u'Approved: wrong',))
        self.assertIn(u'Bad approval password given.  Held message is still '
                      u'being held.', self.reply_text(msgs))
        self.assertEqual(len(self.held('test')), 1)
        # The cookie stays valid.
        msgs = self.confirm(cookie, headers=(u'Approved: adminpw',))
        self.assert_posted(msgs)
