# -*- coding: utf-8 -*-
from __future__ import print_function

import os
import unittest

from mmtest import env
from mmtest.mailflow import HOST
from mmtest.moderation import ModerationBase



class NonMemberTest(ModerationBase):
    def setUp(self):
        super(NonMemberTest, self).setUp()
        self.create_list('test')
        self.subscribe('test', 'a@example.com', 'b@example.com')

    def test_nonmember_hold(self):
        raw = self.make_message(sender='stranger@example.org',
                                subject='Let me in')
        msgs = self.flow('test', raw)
        self.assertEqual(len(self.held('test')), 1)
        self.assertTrue(os.path.exists(
            os.path.join(env.VAR, 'lists', 'test', 'request.pck')))
        # Only the sender notice and the owner notice went out.
        self.assertEqual(len(msgs), 2)
        sender_notice = self.only(msgs, 'stranger@example.org')
        owner_notice = self.only(msgs, self.owner())
        self.assertIn(u'awaits moderator approval',
                      self.subject_of(sender_notice))
        self.assert_delivered_golden('moderation_nonmember_hold_sender',
                                     sender_notice)
        self.assert_delivered_golden('moderation_nonmember_hold_owner',
                                     owner_notice)
        self.assertIn(u'held, message-id=', self.log('vette'))

    def test_nonmember_hold_notice_to_an_8bit_address(self):
        # A raw UTF-8 address in From: (common in spam) goes to the MTA
        # as the bytes it came in, as Python 2's smtplib sent it, rather
        # than the notice being shunted.
        sender = u'b\xe9@example.org'
        raw = self.raw(u'Body\n', sender=sender, subject=u'Let me in')
        msgs = self.flow('test', raw)
        self.assertEqual(len(self.held('test')), 1)
        self.assertEqual(self.queue_all('shunt'), [])
        notice = self.only(msgs, sender.encode('utf-8').decode('latin-1'))
        self.assertIn(u'awaits moderator approval', self.subject_of(notice))
        self.only(msgs, self.owner())

    def test_nonmember_hold_without_notices(self):
        # respond_to_post_requests and admin_immed_notify switched off:
        # held silently.
        self.create_list('quiet', respond_to_post_requests=False,
                         admin_immed_notify=False)
        raw = self.make_message(sender='stranger@example.org',
                                to='quiet@' + HOST)
        msgs = self.flow('quiet', raw)
        self.assertEqual(len(self.held('quiet')), 1)
        self.assertEqual(msgs, [])

    def test_nonmember_accept_reject_discard(self):
        # generic_nonmember_action: 0 accept, 1 hold, 2 reject, 3 discard.
        outcomes = {}
        for action in (0, 1, 2, 3):
            name = 'gen%d' % action
            self.create_list(name, generic_nonmember_action=action)
            self.subscribe(name, 'a@example.com')
            raw = self.make_message(sender='stranger@example.org',
                                    to='%s@%s' % (name, HOST),
                                    subject='Action %d' % action)
            msgs = self.flow(name, raw)
            outcomes[action] = msgs
            if action == 0:
                self.assertEqual(len(msgs), 1)
                self.assertEqual(msgs[0].rcpttos, ['a@example.com'])
                self.assertEqual(self.held(name), [])
            elif action == 1:
                self.assertEqual(len(self.held(name)), 1)
                self.assertEqual(len(msgs), 2)
            elif action == 2:
                self.assertEqual(self.held(name), [])
                self.assertEqual(len(msgs), 1)
                self.assertIn(u'Message rejected', self.log('vette'))
                rej = self.only(msgs, 'stranger@example.org')
                self.assert_delivered_golden(
                    'moderation_nonmember_reject', rej)
            else:
                self.assertEqual(self.held(name), [])
                # forward_auto_discards: only the owner hears about it.
                self.assertEqual(len(msgs), 1)
                note = self.only(msgs, self.owner(name))
                self.assertIn(u'Auto-discard notification',
                              self.subject_of(note))
                self.assert_delivered_golden(
                    'moderation_nonmember_discard', note)
                self.assertIn(u'Message discarded', self.log('vette'))

    def test_nonmember_discard_not_forwarded(self):
        self.create_list('quietdis', generic_nonmember_action=3,
                         forward_auto_discards=False)
        raw = self.make_message(sender='stranger@example.org',
                                to='quietdis@' + HOST)
        self.assertEqual(self.flow('quietdis', raw), [])
        self.assertEqual(self.held('quietdis'), [])

    def test_nonmember_reject_custom_notice(self):
        self.create_list('custom', generic_nonmember_action=2,
                         nonmember_rejection_notice=u'Go away, please.')
        raw = self.make_message(sender='stranger@example.org',
                                to='custom@' + HOST)
        msgs = self.flow('custom', raw)
        rej = self.only(msgs, 'stranger@example.org')
        self.assertIn(u'Go away, please.', self.raw_str(rej))
        self.assert_delivered_golden('moderation_nonmember_reject_custom',
                                     rej)

    def test_nonmember_address_lists(self):
        # accept_/hold_/reject_/discard_these_nonmembers, with a ^regex.
        self.create_list(
            'pat', generic_nonmember_action=1,
            accept_these_nonmembers=['friend@example.org',
                                     '^.*@trusted\\.example\\.org$'],
            reject_these_nonmembers=['^bad.*@example\\.org'],
            discard_these_nonmembers=['spam@example.org'])
        self.subscribe('pat', 'a@example.com')
        to = 'pat@' + HOST

        def post(sender):
            return self.flow('pat', self.make_message(sender=sender, to=to))

        for sender in ('friend@example.org', 'anyone@trusted.example.org',
                       'Friend@Example.ORG'):
            msgs = post(sender)
            self.assertEqual([m.rcpttos for m in msgs],
                             [['a@example.com']], sender)
        self.assertEqual(self.held('pat'), [])
        # rejected by regex
        msgs = post('badguy@example.org')
        self.assertEqual(len(msgs), 1)
        rej = self.only(msgs, 'badguy@example.org')
        self.assert_delivered_golden('moderation_address_list_reject', rej)
        # discarded explicitly
        msgs = post('spam@example.org')
        self.assertEqual([m.rcpttos for m in msgs], [[self.owner('pat')]])
        self.assertIn(u'Auto-discard notification',
                      self.subject_of(msgs[0]))
        # none of the lists matches: generic action (hold)
        msgs = post('other@example.org')
        self.assertEqual(len(self.held('pat')), 1)
        self.assertEqual(len(msgs), 2)

    def test_hold_these_nonmembers(self):
        self.create_list('hld', generic_nonmember_action=0,
                         hold_these_nonmembers=['held@example.org'])
        self.subscribe('hld', 'a@example.com')
        to = 'hld@' + HOST
        msgs = self.flow('hld', self.make_message(
            sender='held@example.org', to=to))
        self.assertEqual(len(self.held('hld')), 1)
        self.assertEqual(len(msgs), 2)
        msgs = self.flow('hld', self.make_message(
            sender='free@example.org', to=to))
        self.assertEqual([m.rcpttos for m in msgs], [['a@example.com']])
        self.assertEqual(len(self.held('hld')), 1)



class ModeratedMemberTest(ModerationBase):
    def make(self, action, **attrs):
        name = 'mod%d' % action
        self.create_list(name, member_moderation_action=action, **attrs)
        self.subscribe(name, 'a@example.com', 'b@example.com')
        self.set_member_option(name, 'a@example.com', 'Moderate', 1)
        return name

    def test_moderated_member_hold_reject_discard(self):
        # member_moderation_action: 0 hold, 1 reject, 2 discard.
        name = self.make(0)
        to = '%s@%s' % (name, HOST)
        msgs = self.flow(name, self.make_message(
            sender='a@example.com', to=to, subject='Moderated'))
        self.assertEqual(len(self.held(name)), 1)
        self.assertEqual(len(msgs), 2)
        self.assert_delivered_golden(
            'moderation_member_hold_sender',
            self.only(msgs, 'a@example.com'))
        self.assert_delivered_golden(
            'moderation_member_hold_owner', self.only(msgs, self.owner(name)))
        # an unmoderated member passes
        msgs = self.flow(name, self.make_message(
            sender='b@example.com', to=to))
        self.assert_posted(msgs)
        self.assertEqual(len(self.held(name)), 1)

        name = self.make(1)
        to = '%s@%s' % (name, HOST)
        msgs = self.flow(name, self.make_message(
            sender='a@example.com', to=to))
        self.assertEqual(self.held(name), [])
        self.assertEqual(len(msgs), 1)
        self.assert_delivered_golden('moderation_member_reject',
                                     self.only(msgs, 'a@example.com'))

        name = self.make(2)
        to = '%s@%s' % (name, HOST)
        msgs = self.flow(name, self.make_message(
            sender='a@example.com', to=to))
        self.assertEqual(self.held(name), [])
        self.assertEqual(msgs, [])
        self.assertIn(u'Message discarded', self.log('vette'))

    def test_moderated_member_reject_custom_notice(self):
        self.create_list('modnote', member_moderation_action=1,
                         member_moderation_notice=u'You are moderated.')
        self.subscribe('modnote', 'a@example.com')
        self.set_member_option('modnote', 'a@example.com', 'Moderate', 1)
        msgs = self.flow('modnote', self.make_message(
            sender='a@example.com', to='modnote@' + HOST))
        self.assertIn(u'You are moderated.',
                      self.raw_str(self.only(msgs, 'a@example.com')))

    def test_default_member_moderation(self):
        self.create_list('defmod', default_member_moderation=True)
        self.subscribe('defmod', 'a@example.com')
        msgs = self.flow('defmod', self.make_message(
            sender='a@example.com', to='defmod@' + HOST))
        self.assertEqual(len(self.held('defmod')), 1)
        self.assertEqual(len(msgs), 2)



class HoldReasonsTest(ModerationBase):
    def listing(self, name='test', **attrs):
        self.create_list(name, **attrs)
        self.subscribe(name, 'a@example.com', 'b@example.com')
        return '%s@%s' % (name, HOST)

    def test_emergency_hold(self):
        to = self.listing(emergency=True)
        msgs = self.flow('test', self.make_message(
            sender='a@example.com', to=to))
        self.assertEqual(len(self.held('test')), 1)
        # Held without any notices.
        self.assertEqual(msgs, [])
        # An administrator-approved post gets through the emergency hold.
        msgs = self.flow('test', self.make_message(
            sender='a@example.com', to=to,
            headers={'Approved': 'adminpw'}))
        self.assert_posted(msgs)
        self.assertEqual(len(self.held('test')), 1)

    def test_max_message_size_hold(self):
        to = self.listing(max_message_size=1)
        big = 'x' * 79 + '\n'
        msgs = self.flow('test', self.make_message(
            sender='a@example.com', to=to, subject='Big one',
            body=big * 14))
        self.assertEqual(len(self.held('test')), 1)
        self.assertEqual(len(msgs), 2)
        self.assertIn(u'too big', self.raw_str(self.only(msgs, self.owner())))
        self.assert_delivered_golden('moderation_max_size_sender',
                                     self.only(msgs, 'a@example.com'))
        self.assert_delivered_golden('moderation_max_size_owner',
                                     self.only(msgs, self.owner()))
        # A small message is fine.
        msgs = self.flow('test', self.make_message(
            sender='a@example.com', to=to))
        self.assert_posted(msgs)

    def test_implicit_destination_hold(self):
        to = self.listing()
        raw = self.make_message(sender='a@example.com',
                                to='someone@example.net', subject='Bcc')
        msgs = self.flow('test', raw)
        self.assertEqual(len(self.held('test')), 1)
        self.assertEqual(len(msgs), 2)
        self.assert_delivered_golden('moderation_implicit_destination',
                                     self.only(msgs, self.owner()))
        # Listed in Cc: explicit enough.
        raw = self.make_message(sender='a@example.com',
                                to='someone@example.net',
                                headers={'Cc': to})
        msgs = self.flow('test', raw)
        self.assertEqual(len(self.held('test')), 1)
        self.assertEqual(len([m for m in msgs
                              if sorted(m.rcpttos) ==
                              ['a@example.com', 'b@example.com']]), 1)

    def test_implicit_destination_allowed(self):
        self.listing(require_explicit_destination=False)
        raw = self.make_message(sender='a@example.com',
                                to='someone@example.net')
        msgs = self.flow('test', raw)
        self.assertEqual(self.held('test'), [])
        self.assert_posted(msgs)

    def test_too_many_recipients(self):
        to = self.listing(max_num_recipients=3)
        raw = self.make_message(
            sender='a@example.com',
            to=', '.join([to, 'x@example.net', 'y@example.net']))
        msgs = self.flow('test', raw)
        self.assertEqual(len(self.held('test')), 1)
        self.assertEqual(len(msgs), 2)
        self.assert_delivered_golden('moderation_too_many_recipients',
                                     self.only(msgs, self.owner()))
        raw = self.make_message(
            sender='a@example.com', to=', '.join([to, 'x@example.net']))
        msgs = self.flow('test', raw)
        self.assertEqual(len(self.held('test')), 1)
        self.assert_posted(msgs)

    def test_suspicious_header_hold(self):
        to = self.listing(bounce_matching_headers=u'X-Spam-Flag: yes')
        msgs = self.flow('test', self.make_message(
            sender='a@example.com', to=to,
            headers={'X-Spam-Flag': 'yes'}))
        self.assertEqual(len(self.held('test')), 1)
        self.assertEqual(len(msgs), 2)

    def test_administrivia_hold(self):
        to = self.listing()
        msgs = self.flow('test', self.make_message(
            sender='a@example.com', to=to, subject='unsubscribe',
            body='unsubscribe\n'))
        self.assertEqual(len(self.held('test')), 1)
        self.assertEqual(len(msgs), 2)



class ApprovedTest(ModerationBase):
    def setUp(self):
        super(ApprovedTest, self).setUp()
        self.create_list('test')
        self.subscribe('test', 'a@example.com', 'b@example.com')
        self.to = 'test@' + HOST

    def test_approved_header_password(self):
        raw = self.make_message(sender='stranger@example.org', to=self.to,
                                headers={'Approved': 'adminpw'})
        msgs = self.flow('test', raw)
        self.assertEqual(self.held('test'), [])
        copy = self.assert_posted(msgs)
        # The password does not leak to the members.
        self.assertNotIn(b'adminpw', copy.data)
        self.assertNotIn(b'pproved', copy.data)
        self.assert_delivered_golden('moderation_approved_header', copy)

    def test_approved_header_variants_and_wrong_password(self):
        for header in ('Approve', 'X-Approved', 'X-Approve'):
            raw = self.make_message(sender='stranger@example.org',
                                    to=self.to, headers={header: 'adminpw'})
            msgs = self.flow('test', raw)
            copy = self.assert_posted(msgs)
            self.assertNotIn(b'adminpw', copy.data)
        self.assertEqual(self.held('test'), [])
        raw = self.make_message(sender='stranger@example.org', to=self.to,
                                headers={'Approved': 'wrong'})
        msgs = self.flow('test', raw)
        self.assertEqual(len(self.held('test')), 1)
        # Not delivered to the list, and the bad password is not repeated
        # to the members.
        self.assertEqual([m for m in msgs if 'a@example.com' in m.rcpttos],
                         [])

    def test_approved_pseudo_header_in_body(self):
        raw = self.make_message(
            sender='stranger@example.org', to=self.to,
            body='Approved: adminpw\nThe real text.\n')
        msgs = self.flow('test', raw)
        self.assertEqual(self.held('test'), [])
        copy = self.assert_posted(msgs)
        self.assertNotIn(b'adminpw', copy.data)
        self.assertIn(b'The real text.', copy.data)
        self.assert_delivered_golden('moderation_approved_pseudo_header',
                                     copy)

    def test_approved_pseudo_header_position(self):
        # Blank lines before the pseudo-header are skipped ...
        raw = self.make_message(
            sender='stranger@example.org', to=self.to,
            body='\n\nApproved:    adminpw\nText.\n')
        copy = self.assert_posted(self.flow('test', raw))
        self.assertNotIn(b'adminpw', copy.data)
        self.assertEqual(self.held('test'), [])
        # ... but an indented one is not recognised (and not stripped).
        raw = self.make_message(
            sender='stranger@example.org', to=self.to,
            body='  Approved: adminpw\nText.\n')
        msgs = self.flow('test', raw)
        self.assertEqual(len(self.held('test')), 1)
        self.assertEqual(len(msgs), 2)



class DeliveryOptionsTest(ModerationBase):
    def setUp(self):
        super(DeliveryOptionsTest, self).setUp()
        self.to = 'test@' + HOST

    def test_acknowledge_poster(self):
        self.create_list('test')
        self.subscribe('test', 'a@example.com', 'b@example.com')
        self.set_member_option('test', 'a@example.com',
                               'AcknowledgePosts', 1)
        msgs = self.flow('test', self.make_message(
            sender='a@example.com', to=self.to, subject='Ack me'))
        self.assert_posted(msgs)
        ack = self.only(msgs, 'a@example.com')
        self.assertIn(u'post acknowledgement', self.subject_of(ack))
        self.assert_delivered_golden('moderation_acknowledge', ack)
        # The other member does not get one.
        msgs = self.flow('test', self.make_message(
            sender='b@example.com', to=self.to))
        self.assertEqual(self.sent_to(msgs, 'b@example.com'), [])
        self.assert_posted(msgs)

    def test_autorespond_postings(self):
        self.create_list('test', autorespond_postings=True,
                         autoresponse_postings_text=u'Thanks, %(listname)s.')
        self.subscribe('test', 'a@example.com', 'b@example.com')
        msgs = self.flow('test', self.make_message(
            sender='a@example.com', to=self.to))
        self.assert_posted(msgs)
        reply = self.only(msgs, 'a@example.com')
        self.assertIn(u'Auto-response', self.subject_of(reply))
        self.assertIn(b'Thanks, Test.', reply.data)
        self.assert_delivered_golden('moderation_autorespond', reply)
        # Within the grace period there is no second response.
        msgs = self.flow('test', self.make_message(
            sender='a@example.com', to=self.to))
        self.assert_posted(msgs)
        self.assertEqual(self.sent_to(msgs, 'a@example.com'), [])
        # X-Ack: yes forces one.
        msgs = self.flow('test', self.make_message(
            sender='a@example.com', to=self.to,
            headers={'X-Ack': 'yes'}))
        self.assertEqual(len(self.sent_to(msgs, 'a@example.com')), 1)
        # X-Ack: no and bulk mail never get one.
        self.create_list('other', autorespond_postings=True,
                         autoresponse_graceperiod=0)
        self.subscribe('other', 'a@example.com', 'b@example.com')
        # Positive control: a plain post to the same list is answered.
        msgs = self.flow('other', self.make_message(
            sender='a@example.com', to='other@' + HOST))
        self.assertEqual(len(self.sent_to(msgs, 'a@example.com')), 1)
        for hdr in ({'X-Ack': 'no'}, {'Precedence': 'bulk'}):
            msgs = self.flow('other', self.make_message(
                sender='a@example.com', to='other@' + HOST, headers=hdr))
            self.assertEqual(self.sent_to(msgs, 'a@example.com'), [], hdr)

    def test_not_metoo(self):
        self.create_list('test')
        self.subscribe('test', 'a@example.com', 'b@example.com',
                       'c@example.com')
        self.set_member_option('test', 'a@example.com',
                               'DontReceiveOwnPosts', 1)
        msgs = self.flow('test', self.make_message(
            sender='a@example.com', to=self.to))
        self.assert_posted(msgs, ('b@example.com', 'c@example.com'))
        # Posts by others still reach a.
        msgs = self.flow('test', self.make_message(
            sender='b@example.com', to=self.to))
        self.assert_posted(msgs, ('a@example.com', 'b@example.com',
                                  'c@example.com'))

    def test_not_metoo_with_display_name_and_case(self):
        self.create_list('test')
        self.subscribe('test', 'a@example.com', 'b@example.com')
        self.set_member_option('test', 'a@example.com',
                               'DontReceiveOwnPosts', 1)
        msgs = self.flow('test', self.make_message(
            sender='Alice <A@Example.COM>', to=self.to))
        self.assert_posted(msgs, ('b@example.com',))

    def test_member_case_insensitive(self):
        self.create_list('test')
        self.subscribe('test', 'a@example.com', 'b@example.com')
        for sender in ('A@Example.COM', 'Alice <a@EXAMPLE.com>',
                       '"B, Bob" <B@example.com>'):
            msgs = self.flow('test', self.make_message(
                sender=sender, to=self.to))
            self.assertEqual(self.held('test'), [], sender)
            self.assert_posted(msgs)
        # and the stored address keeps the subscribed form
        self.assertEqual(self.members('test'),
                         ['a@example.com', 'b@example.com'])

    def test_member_mixed_case_subscription(self):
        self.create_list('test')
        self.subscribe('test', 'MixedCase@Example.com')
        msgs = self.flow('test', self.make_message(
            sender='mixedcase@example.com', to=self.to))
        self.assertEqual(self.held('test'), [])
        self.assertEqual(len(msgs), 1)
        self.assertEqual([r.lower() for r in msgs[0].rcpttos],
                         ['mixedcase@example.com'])

    def test_plus_address_member(self):
        self.create_list('test')
        self.subscribe('test', 'a+tag@example.com', 'b@example.com')
        msgs = self.flow('test', self.make_message(
            sender='a+tag@example.com', to=self.to))
        self.assertEqual(self.held('test'), [])
        self.assert_posted(msgs, ('a+tag@example.com', 'b@example.com'))
        # a different plus tag is a different, non-member address
        msgs = self.flow('test', self.make_message(
            sender='a+other@example.com', to=self.to))
        self.assertEqual(len(self.held('test')), 1)



class NonAsciiTest(ModerationBase):
    def posted(self, listname, charset, subject, body, sender, members=None,
               **kw):
        raw = self.make_message(sender=sender,
                                to='%s@%s' % (listname, HOST),
                                subject=subject, body=body,
                                charset=charset, **kw)
        return self.flow(listname, raw)

    def test_nonascii_subject_and_body(self):
        self.create_list('test')
        self.subscribe('test', 'a@example.com', 'b@example.com',
                       realnames={'a@example.com': u'Zoë Müller'})
        msgs = self.posted('test', 'utf-8', u'Grüße aus Köln ☃',
                           u'Zeile eins: ünïcödé ☃\nZeile zwei\n',
                           'a@example.com', None)
        copy = self.assert_posted(msgs)
        self.assert_delivered_golden('moderation_nonascii_utf8', copy)

    def test_nonascii_de_latin1(self):
        self.create_list('de', language='de')
        self.subscribe('de', 'a@example.com', 'b@example.com')
        msgs = self.posted('de', 'iso-8859-1', u'Grüße aus Köln',
                           u'Schöne Grüße, Käse und Brötchen\n',
                           'a@example.com', None)
        self.assert_delivered_golden('moderation_nonascii_de_latin1',
                                     self.assert_posted(msgs))
        # utf-8 on a latin-1 list as well
        msgs = self.posted('de', 'utf-8', u'Größe ☃', u'Größe ☃\n',
                           'b@example.com', None)
        self.assert_delivered_golden('moderation_nonascii_de_utf8',
                                     self.assert_posted(msgs))

    def test_nonascii_ja_iso2022jp(self):
        self.create_list('ja', language='ja')
        self.subscribe('ja', 'a@example.com', 'b@example.com')
        msgs = self.posted('ja', 'iso-2022-jp', u'日本語の件名',
                           u'こんにちは、世界。\nテストです。\n',
                           'a@example.com', None)
        self.assert_delivered_golden('moderation_nonascii_ja_jis',
                                     self.assert_posted(msgs))
        msgs = self.posted('ja', 'utf-8', u'日本語の件名その二',
                           u'こんにちは、世界。\n', 'b@example.com', None)
        self.assert_delivered_golden('moderation_nonascii_ja_utf8',
                                     self.assert_posted(msgs))

    def test_nonascii_hold_notices(self):
        self.create_list('de', language='de')
        self.subscribe('de', 'a@example.com')
        msgs = self.posted('de', 'iso-8859-1', u'Grüße von außen',
                           u'Bitte freischalten: äöü\n',
                           'stranger@example.org', None)
        self.assertEqual(len(self.held('de')), 1)
        self.assertEqual(len(msgs), 2)
        self.assert_delivered_golden(
            'moderation_nonascii_de_hold_sender',
            self.only(msgs, 'stranger@example.org'))
        self.assert_delivered_golden(
            'moderation_nonascii_de_hold_owner',
            self.only(msgs, self.owner('de')))
        self.create_list('ja', language='ja')
        self.subscribe('ja', 'a@example.com')
        msgs = self.posted('ja', 'iso-2022-jp', u'日本語の件名',
                           u'保留してください。\n', 'stranger@example.org',
                           None)
        self.assertEqual(len(self.held('ja')), 1)
        self.assertEqual(len(msgs), 2)
        self.assert_delivered_golden(
            'moderation_nonascii_ja_hold_owner',
            self.only(msgs, self.owner('ja')))

    def test_nonascii_realname_member_posts(self):
        self.create_list('test', description=u'Liste für Tëst')
        self.subscribe('test', 'a@example.com', 'b@example.com',
                       realnames={'a@example.com': u'Jürgen Ørsted',
                                  'b@example.com': u'田中太郎'})
        self.assertEqual(self.members('test'),
                         ['a@example.com', 'b@example.com'])
        msgs = self.posted('test', 'utf-8', u'Ørsted', u'Hallo\n',
                           'a@example.com', None)
        self.assert_posted(msgs)



class MalformedTest(ModerationBase):
    def setUp(self):
        super(MalformedTest, self).setUp()
        self.create_list('test')
        self.subscribe('test', 'a@example.com', 'b@example.com')

    BASE = (b'From: a@example.com\nTo: test@localhost.localdomain\n'
            b'Subject: Hi\nMessage-ID: <m1@example.com>\n')

    def test_no_message_id(self):
        raw = (b'From: a@example.com\nTo: test@localhost.localdomain\n'
               b'Subject: Hi\n\nBody\n')
        copy = self.assert_posted(self.flow('test', raw))
        self.assertEqual(self.held('test'), [])
        # Mailman does not supply one.
        self.assertNotIn(b'Message-ID', copy.data)
        self.assert_delivered_golden('moderation_malformed_no_message_id',
                                     copy)

    def test_no_from(self):
        # Without a sender nobody is a member, so the post is held.  The
        # held-notice is addressed to the empty address.
        raw = (b'To: test@localhost.localdomain\nSubject: Hi\n'
               b'Message-ID: <m1@example.com>\n\nBody\n')
        msgs = self.flow('test', raw)
        self.assertEqual(len(self.held('test')), 1)
        self.assertEqual(len(msgs), 2)
        self.assert_delivered_golden('moderation_malformed_no_from_sender',
                                     self.only(msgs, ''))
        self.assert_delivered_golden('moderation_malformed_no_from_owner',
                                     self.only(msgs, self.owner()))

    # Bug: see "Held-message notice sent to an empty envelope recipient" in
    # tests/KNOWN-BUGS.
    @unittest.expectedFailure
    def test_no_from_no_notice_to_empty_recipient(self):
        raw = (b'To: test@localhost.localdomain\nSubject: Hi\n'
               b'Message-ID: <m1@example.com>\n\nBody\n')
        msgs = self.flow('test', raw)
        self.assertEqual(len(self.held('test')), 1)
        self.assertEqual(self.sent_to(msgs, ''), [])

    def test_no_headers_at_all(self):
        for raw in (b'\n\nBody only\n', b''):
            msgs = self.flow('test', raw)
            self.assertEqual(len(msgs), 2)
            self.only(msgs, '')
            self.only(msgs, self.owner())
        self.assertEqual(len(self.held('test')), 2)

    def test_8bit_raw_header(self):
        raw = (b'From: a@example.com\nTo: test@localhost.localdomain\n'
               b'Subject: H\xe4llo w\xf6rld\nMessage-ID: <m1@example.com>\n'
               b'\nBody\n')
        copy = self.assert_posted(self.flow('test', raw))
        self.assertEqual(self.held('test'), [])
        # The raw bytes pass through untouched, and the subject prefix is
        # not added.
        self.assertIn(b'Subject: H\xe4llo w\xf6rld\n', copy.data)
        self.assert_delivered_golden('moderation_malformed_8bit_header',
                                     copy)

    def test_broken_boundary(self):
        raw = (self.BASE + b'MIME-Version: 1.0\n'
               b'Content-Type: multipart/mixed; boundary="XX"\n\n'
               b'--XX\nContent-Type: text/plain\n\npart one\n--YY--\n'
               b'never closed\n')
        copy = self.assert_posted(self.flow('test', raw))
        self.assertEqual(self.held('test'), [])
        self.assert_delivered_golden('moderation_malformed_boundary', copy)

    def test_empty_body(self):
        copy = self.assert_posted(self.flow('test', self.BASE + b'\n'))
        self.assertEqual(self.held('test'), [])
        self.assert_delivered_golden('moderation_malformed_empty_body', copy)

    def test_bad_rfc2047_subject(self):
        raw = (self.BASE.replace(
            b'Subject: Hi',
            b'Subject: =?utf-8?q?bad=ZZ?= =?nosuch?q?x?= =?utf-8?b?!!!?=') +
            b'\nBody\n')
        copy = self.assert_posted(self.flow('test', raw))
        self.assertEqual(self.held('test'), [])
        self.assert_delivered_golden('moderation_malformed_rfc2047', copy)
