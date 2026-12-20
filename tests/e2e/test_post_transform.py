# -*- coding: utf-8 -*-
"""Posts that Mailman rewrites on the way out: Subject prefix, Reply-To and
From munging, header/footer, topics, content filtering, DMARC, scrubbing."""
from __future__ import print_function

import base64
import email
import glob
import io
import json
import mimetypes
import os
import re
import sys
import tempfile
import unittest

from mmtest import env
from mmtest.compat import to_bytes, to_text
from mmtest.normalize import normalize_message
from mmtest.mailflow import HOST
from mmtest.moderation import ModerationBase

A = 'a@example.com'
B = 'b@example.com'
MEMBERS = (A, B)



class TransformBase(ModerationBase):
    """Helpers: build raw messages, post them, pick out the list copy."""

    def mp_raw(self, subtype, parts, **kw):
        ctype, body = self.multipart(subtype, parts)
        return self.raw(body, ctype=ctype, **kw)

    def copy(self, name, raw, members=MEMBERS):
        """Post ``raw``, run the queues and return the list copy.  The
        copies sent (one per recipient domain group) must cover exactly
        ``members``, be identical, and be the only mail sent."""
        msgs = self.flow(name, raw)
        got = sorted(r for m in msgs for r in m.rcpttos)
        self.assertEqual(got, sorted(members), 'envelopes: %r' %
                         [m.rcpttos for m in msgs])
        for m in msgs:
            self.assertEqual(m.data, msgs[0].data)
        # deterministic: the group of the first address
        return sorted(msgs, key=lambda m: sorted(m.rcpttos))[0]

    def parts(self, captured):
        """(Content-Type, Content-Transfer-Encoding) of every leaf part,
        as sent: the normaliser decodes payloads and hides these."""
        msg = email.message_from_string(
            to_text(captured.data, 'latin-1').encode('latin-1')
            if sys.version_info[0] == 2 else
            to_text(captured.data, 'latin-1'))
        return [(p.get('Content-Type'), p.get('Content-Transfer-Encoding'))
                for p in msg.walk() if not p.is_multipart()]

    def kinds(self, captured):
        return [c.split(';')[0] for c, _ in self.parts(captured)]

    def norm(self, captured):
        return normalize_message(captured.data)

    def header(self, captured, name):
        """Raw (undecoded, unfolded) value of the last ``name`` header."""
        msg = email.message_from_string(
            to_text(captured.data, 'latin-1').encode('latin-1')
            if sys.version_info[0] == 2 else
            to_text(captured.data, 'latin-1'))
        values = msg.get_all(name, [])
        return u' '.join(to_text(values[-1], 'latin-1').split()) \
            if values else None

    def lists(self, name='test', members=MEMBERS, **attrs):
        self.create_list(name, **attrs)
        self.subscribe(name, *members)
        return name



class SubjectPrefixTest(TransformBase):
    def test_subject_prefix(self):
        self.lists()
        got = self.copy('test', self.raw(u'Body\n'))
        self.assertEqual(self.header(got, 'Subject'), u'[Test] Hello')
        self.assertEqual(self.header(got, 'X-BeenThere'),
                         u'test@' + HOST)
        self.assertEqual(self.header(got, 'Precedence'), u'list')
        self.assert_delivered_golden('transform_subject_plain', got)

    def test_subject_prefix_variants(self):
        self.lists()
        # empty prefix: the Subject is untouched
        self.create_list('nopfx', subject_prefix=u'')
        self.subscribe('nopfx', *MEMBERS)
        got = self.copy('nopfx', self.raw(u'Body\n', to='nopfx@' + HOST))
        self.assertEqual(self.header(got, 'Subject'), u'Hello')
        # a reply: OLD_STYLE_PREFIXING is on, so Re: stays in front of the
        # prefix (a prefix with %d switches to the new style, see below)
        got = self.copy('test', self.raw(u'Body\n', subject=u'Re: Hello'))
        self.assertEqual(self.header(got, 'Subject'), u'Re: [Test] Hello')
        # prefix already present, in a reply: kept once
        got = self.copy('test', self.raw(
            u'Body\n', subject=u'Re: [Test] Hello'))
        self.assertEqual(self.header(got, 'Subject'), u'Re: [Test] Hello')
        got = self.copy('test', self.raw(
            u'Body\n', subject=u'[Test] [Test] Hello'))
        self.assertEqual(self.header(got, 'Subject'), u'[Test] Hello')
        # AW:/SV: count as Re:, several of them collapse
        got = self.copy('test', self.raw(
            u'Body\n', subject=u'AW: Re: SV: Hello'))
        self.assertEqual(self.header(got, 'Subject'), u'Re: [Test] Hello')
        self.assert_delivered_golden('transform_subject_reply', got)
        # an empty subject gets (no subject)
        got = self.copy('test', self.raw(u'Body\n', subject=u''))
        self.assertEqual(self.header(got, 'Subject'),
                         u'[Test] (no subject)')

    def test_subject_prefix_post_id(self):
        self.lists('numbered', subject_prefix=u'[Numbered %d] ')
        to = 'numbered@' + HOST
        got = self.copy('numbered', self.raw(u'Body\n', to=to))
        self.assertEqual(self.header(got, 'Subject'), u'[Numbered 1] Hello')
        got = self.copy('numbered', self.raw(u'Body\n', to=to,
                                             subject=u'second'))
        self.assertEqual(self.header(got, 'Subject'),
                         u'[Numbered 2] second')
        # the number in an existing prefix is replaced, not stacked
        got = self.copy('numbered', self.raw(
            u'Body\n', to=to, subject=u'Re: [Numbered 2] second'))
        self.assertEqual(self.header(got, 'Subject'),
                         u'[Numbered 3] Re: second')
        self.assert_delivered_golden('transform_subject_post_id', got)
        # zero padded form
        self.lists('padded', subject_prefix=u'[P%05d] ')
        got = self.copy('padded', self.raw(u'Body\n', to='padded@' + HOST))
        self.assertEqual(self.header(got, 'Subject'), u'[P00001] Hello')

    def test_subject_prefix_nonascii(self):
        # a German list: the list charset is ISO-8859-1
        self.lists('de', language='de', subject_prefix=u'[K\xe4se] ',
                   description=u'K\xe4se-Liste')
        to = 'de@' + HOST
        got = self.copy('de', self.raw(u'Hallo\n', to=to))
        self.assertIn(u'subject: [K\xe4se] Hello', self.norm(got))
        # raw: the prefix is sent as an RFC 2047 UTF-8 word
        self.assertEqual(self.header(got, 'Subject'),
                         u'=?utf-8?b?W0vDpHNlXSA=?= Hello')
        self.assert_delivered_golden('transform_subject_nonascii_prefix',
                                     got)
        # non-ASCII subject (RFC 2047 UTF-8) under the same prefix
        got = self.copy('de', self.raw(
            u'Hallo\n', to=to, subject=u'=?utf-8?q?Gr=C3=BC=C3=9Fe?='))
        self.assertIn(u'subject: [K\xe4se] Gr\xfc\xdfe', self.norm(got))
        self.assert_delivered_golden('transform_subject_nonascii_subject',
                                     got)
        # the prefix in an existing encoded Subject is recognised
        got = self.copy('de', self.raw(
            u'Hallo\n', to=to,
            subject=u'Re: =?iso-8859-1?q?[K=E4se]_Gr=FC=DFe?='))
        self.assertIn(u'subject: Re: [K\xe4se] Gr\xfc\xdfe', self.norm(got))

    def test_subject_prefix_japanese(self):
        self.lists('ja', language='ja', subject_prefix=u'[テスト] ')
        to = 'ja@' + HOST
        body = u'こんにちは\n'.encode('iso-2022-jp')
        raw = self.raw(body, to=to,
                       subject=u'=?iso-2022-jp?b?GyRCJDMkcyRLJEEkTxsoQg==?=',
                       ctype=u'text/plain; charset="iso-2022-jp"',
                       headers=(u'Content-Transfer-Encoding: 7bit',))
        got = self.copy('ja', raw)
        self.assertIn(u'subject: [テスト] '
                      u'こんにちは', self.norm(got))
        self.assert_delivered_golden('transform_subject_japanese', got)



class ReplyToTest(TransformBase):
    def test_reply_goes_to_list_and_strip(self):
        self.lists(reply_to_address=u'replies@example.com')
        # (reply_goes_to_list, first_strip_reply_to) -> Reply-To for a
        # post that has Reply-To: r@example.org / has none
        cases = [
            (0, False, u'r@example.org', None),
            (0, True, None, None),
            (1, False, u'r@example.org, test@' + HOST,
             u'test@' + HOST),
            (1, True, u'test@' + HOST, u'test@' + HOST),
            (2, False, u'replies@example.com, r@example.org',
             u'replies@example.com'),
            (2, True, u'replies@example.com',
             u'replies@example.com'),
        ]
        for rgtl, strip, with_rt, without_rt in cases:
            self.configure('test', reply_goes_to_list=rgtl,
                           first_strip_reply_to=strip)
            got = self.copy('test', self.raw(
                u'Body\n', headers=(u'Reply-To: r@example.org',)))
            self.assertEqual(self.header(got, 'Reply-To'), with_rt,
                             (rgtl, strip, self.header(got, 'Reply-To')))
            got = self.copy('test', self.raw(u'Body\n'))
            self.assertEqual(self.header(got, 'Reply-To'), without_rt,
                             (rgtl, strip))
            self.assertIsNone(self.header(got, 'Cc'))
        # the last combination, with an original Reply-To, as a golden
        self.configure('test', reply_goes_to_list=2,
                       first_strip_reply_to=False)
        got = self.copy('test', self.raw(
            u'Body\n', headers=(u'Reply-To: r@example.org',)))
        self.assert_delivered_golden('transform_reply_to_explicit', got)

    def test_reply_to_list_with_description(self):
        self.lists(reply_goes_to_list=1, description=u'The Test List')
        got = self.copy('test', self.raw(u'Body\n'))
        self.assertEqual(self.header(got, 'Reply-To'),
                         u'The Test List <test@%s>' % HOST)
        # an original Reply-To that is the list itself is not doubled
        got = self.copy('test', self.raw(
            u'Body\n', headers=(u'Reply-To: Test@%s' % HOST,)))
        self.assertEqual(self.header(got, 'Reply-To'),
                         u'Test@%s' % HOST)
        self.assert_delivered_golden('transform_reply_to_list', got)



class AnonymousListTest(TransformBase):
    HEADERS = (u'Organization: Secret Inc',
               u'Sender: a-sender@example.com',
               u'Reply-To: a-reply@example.com',
               u'X-Originating-Email: [a@example.com]',
               u'X-Envelope-From: a@example.com',
               u'Return-Path: <a@example.com>',
               u'Received: from secret.example.com by mx.example.com',
               u'Return-Receipt-To: a@example.com',
               u'X-Custom-Header: custom',
               u'Urgent: adminpw')

    def test_anonymous_list(self):
        # control: an ordinary list passes all of these on
        self.lists('plain')
        got = self.copy('plain', self.raw(u'Body\n', to='plain@' + HOST,
                                          headers=self.HEADERS))
        for needle in (b'Organization: Secret Inc', b'X-Custom-Header',
                       b'X-Originating-Email', b'Received: from secret',
                       b'From: a@example.com'):
            self.assertIn(needle, got.data)
        # Return-Receipt-To: and Urgent: never survive
        self.assertNotIn(b'Return-Receipt-To', got.data)
        self.assertNotIn(b'Urgent:', got.data)
        self.assertNotIn(b'adminpw', got.data)

        self.lists('anon', anonymous_list=True,
                   description=u'Anonymous Talk')
        got = self.copy('anon', self.raw(u'Body\n', to='anon@' + HOST,
                                         headers=self.HEADERS))
        self.assertEqual(self.header(got, 'From'),
                         u'Anonymous Talk <anon@%s>' % HOST)
        self.assertEqual(self.header(got, 'Reply-To'), u'anon@' + HOST)
        self.assertEqual(self.header(got, 'Subject'), u'[Anon] Hello')
        self.assertNotIn(b'a@example.com', got.data)
        self.assertNotIn(b'a-reply', got.data)
        self.assertNotIn(b'a-sender', got.data)
        for needle in (b'Organization', b'Secret', b'X-Originating',
                       b'X-Envelope-From', b'Received', b'custom',
                       b'Return-Receipt-To', b'Urgent', b'adminpw',
                       b'mmtest-0001'):
            self.assertNotIn(needle, got.data)
        # the original sender is still known to the list for acks etc.
        self.assertIn(u'post to anon from a@example.com anonymized',
                      self.log('post'))
        self.assert_delivered_golden('transform_anonymous', got)


C = 'c@nodmarc.example.org'



class DMARCTest(TransformBase):
    """SpamDetect's DMARC check with DNS answers from MMTEST_DNS_FILE."""

    RECORDS = {
        '_dmarc.example.com': ['v=DMARC1; p=reject'],
        '_dmarc.quarantine.example.net': ['v=DMARC1; p=quarantine'],
        '_dmarc.none.example.net': ['v=DMARC1; p=none'],
        # only the organizational domain (example.net: without a public
        # suffix list it is the last two labels) publishes a record
        '_dmarc.example.net': ['v=DMARC1; p=none; sp=reject'],
    }

    def setUp(self):
        super(DMARCTest, self).setUp()
        fd, path = tempfile.mkstemp(suffix='.dns')
        self.addCleanup(os.remove, path)
        with os.fdopen(fd, 'wb') as f:
            f.write(to_bytes(json.dumps(self.RECORDS)))
        self.env['MMTEST_DNS_FILE'] = path

    def dmarc_list(self, action, members=MEMBERS + (C,), **attrs):
        return self.lists('test', members=members,
                          dmarc_moderation_action=action, **attrs)

    def everyone(self, sender):
        return tuple(m for m in MEMBERS + (C,) if m != sender)

    def test_no_mitigation_by_default(self):
        # dmarc_moderation_action 0 accepts even from a p=reject domain
        self.dmarc_list(0)
        got = self.copy('test', self.raw(u'Body\n'),
                        members=MEMBERS + (C,))
        self.assertEqual(self.header(got, 'From'), u'a@example.com')

    def test_munge_from(self):
        self.dmarc_list(1)
        members = MEMBERS + (C,)
        got = self.copy('test', self.raw(
            u'Body\n', headers=(u'DKIM-Signature: v=1; a=rsa-sha256',)),
            members=members)
        self.assertEqual(self.header(got, 'From'),
                         u'a--- via Test <test@%s>' % HOST)
        # the original address stays visible in Reply-To:
        self.assertEqual(self.header(got, 'Reply-To'), u'a@example.com')
        self.assertEqual(self.header(got, 'Subject'), u'[Test] Hello')
        self.assertEqual(self.log('vette').count(u'found p=reject'), 1)
        self.assert_delivered_golden('transform_dmarc_munge', got)
        # control: a domain without a DMARC record (NXDOMAIN) is untouched
        got = self.copy('test', self.raw(u'Body\n', sender=C),
                        members=members)
        self.assertEqual(self.header(got, 'From'), C)
        self.assertIsNone(self.header(got, 'Reply-To'))
        self.assertEqual(self.log('vette').count(u'found p=reject'), 1)
        # an original Reply-To is kept and the From: address is added first
        # only when there is none; with one, the address goes to Cc:
        got = self.copy('test', self.raw(
            u'Body\n', headers=(u'Reply-To: r@example.org',)),
            members=members)
        self.assertEqual(self.header(got, 'Reply-To'), u'r@example.org')
        self.assertEqual(self.header(got, 'Cc'), u'a@example.com')
        self.assert_delivered_golden('transform_dmarc_munge_reply_to', got)

    def test_munge_from_with_real_name(self):
        self.dmarc_list(1)
        got = self.copy('test', self.raw(
            u'Body\n', sender=u'"Anna Alpha" <a@example.com>'),
            members=MEMBERS + (C,))
        self.assertEqual(self.header(got, 'From'),
                         u'Anna Alpha via Test <test@%s>' % HOST)
        self.assertEqual(self.header(got, 'Reply-To'),
                         u'Anna Alpha <a@example.com>')

    def test_munge_from_nonascii_real_name(self):
        self.dmarc_list(1, language='de', real_name=u'Test')
        got = self.copy('test', self.raw(
            u'Body\n', sender=u'=?utf-8?q?J=C3=B6rg_M=C3=BCller?= '
            u'<a@example.com>'), members=MEMBERS + (C,))
        self.assertIn(u'from: J\xf6rg M\xfcller via Test <test@%s>' % HOST,
                      self.norm(got))
        self.assertIn(b'=?iso-8859-1?', got.data)
        self.assert_delivered_golden('transform_dmarc_munge_nonascii', got)

    def test_wrap_message(self):
        self.dmarc_list(2)
        members = MEMBERS + (C,)
        got = self.copy('test', self.raw(u'Body\n'), members=members)
        self.assertEqual(self.header(got, 'From'),
                         u'a--- via Test <test@%s>' % HOST)
        # the wrapper is message/rfc822, but the list footer is added to it
        # when the message is sent, which makes it multipart/mixed
        self.assertTrue(self.header(got, 'Content-Type').startswith(
            u'multipart/mixed'))
        self.assertIn(u'--- embedded message', self.norm(got))
        self.assertIn(u'from: a@example.com', self.norm(got))
        self.assert_delivered_golden('transform_dmarc_wrap', got)
        # without a footer the bare message/rfc822 wrapper is sent
        self.configure('test', msg_footer=u'')
        got = self.copy('test', self.raw(u'Body\n'), members=members)
        self.assertEqual(self.header(got, 'Content-Type'), u'message/rfc822')
        self.assertEqual(self.header(got, 'Content-Disposition'), u'inline')
        self.assert_delivered_golden('transform_dmarc_wrap_bare', got)
        # with explanatory text the wrapper is multipart/mixed
        self.configure('test', dmarc_wrapped_message_text=u'This was wrapped.')
        got = self.copy('test', self.raw(u'Body\n'), members=members)
        self.assertTrue(self.header(got, 'Content-Type').startswith(
            u'multipart/mixed'))
        self.assertIn(u'This was wrapped.', self.norm(got))
        self.assert_delivered_golden('transform_dmarc_wrap_text', got)
        # control: C has no record, so no wrapping
        got = self.copy('test', self.raw(u'Body\n', sender=C),
                        members=members)
        self.assertEqual(self.header(got, 'From'), C)
        self.assertNotIn(u'--- embedded message', self.norm(got))

    def test_reject(self):
        self.dmarc_list(3)
        msgs = self.flow('test', self.raw(u'Body\n'))
        self.assertEqual(len(msgs), 1)
        notice = self.only(msgs, A)
        self.assertIn(u'publishes a DMARC policy of reject or quarantine',
                      self.raw_str(notice))
        self.assert_delivered_golden('transform_dmarc_reject', notice)
        self.assertEqual(self.held('test'), [])
        # a custom notice replaces the text
        self.configure('test', dmarc_moderation_notice=u'No DMARC here.')
        msgs = self.flow('test', self.raw(u'Body\n'))
        self.assertIn(u'No DMARC here.', self.raw_str(self.only(msgs, A)))
        # control: no record, delivered
        got = self.copy('test', self.raw(u'Body\n', sender=C),
                        members=MEMBERS + (C,))
        self.assertEqual(self.header(got, 'From'), C)

    def test_discard(self):
        self.dmarc_list(4)
        msgs = self.flow('test', self.raw(u'Body\n'))
        self.assertEqual(msgs, [])
        self.assertEqual(self.held('test'), [])
        self.assertIn(u'Message discarded', self.log('vette'))
        # control: no record, delivered
        self.copy('test', self.raw(u'Body\n', sender=C),
                  members=MEMBERS + (C,))

    def test_policies(self):
        # quarantine counts (dmarc_quarantine_moderation_action), none only
        # with dmarc_none_moderation_action; org domain policy via sp=
        self.dmarc_list(1, members=(A, B, 'q@quarantine.example.net',
                                    'n@none.example.net',
                                    's@sub.example.net',
                                    'o@example.net'))
        everyone = (A, B, 'q@quarantine.example.net', 'n@none.example.net',
                    's@sub.example.net', 'o@example.net')

        def sender_of(sender):
            got = self.copy('test', self.raw(u'Body\n', sender=sender),
                            members=everyone)
            return self.header(got, 'From')

        def munged(sender):
            return sender_of(sender) != sender

        self.assertTrue(munged('q@quarantine.example.net'))
        self.assertFalse(munged('n@none.example.net'))
        # the subdomain has no record: the org domain's sp=reject applies
        self.assertTrue(munged('s@sub.example.net'))
        # ... but the org domain itself is p=none
        self.assertFalse(munged('o@example.net'))
        self.configure('test', dmarc_quarantine_moderation_action=False)
        self.assertFalse(munged('q@quarantine.example.net'))
        self.configure('test', dmarc_quarantine_moderation_action=True,
                       dmarc_none_moderation_action=True)
        self.assertTrue(munged('n@none.example.net'))
        # an address pattern mitigates without any DNS record
        self.configure('test', dmarc_none_moderation_action=False,
                       dmarc_moderation_addresses=[u'^b@example\\.com$'])
        self.assertTrue(munged(B))
        self.assertFalse(munged('n@none.example.net'))

    def test_from_is_list(self):
        # from_is_list applies to every post, with or without DNS
        self.lists('munge', members=MEMBERS, from_is_list=1)
        got = self.copy('munge', self.raw(u'Body\n', sender=B,
                                          to='munge@' + HOST),
                        members=(A, B))
        self.assertEqual(self.header(got, 'From'),
                         u'b--- via Munge <munge@%s>' % HOST)
        self.assertEqual(self.header(got, 'Reply-To'), u'b@example.com')
        self.assert_delivered_golden('transform_from_is_list_munge', got)
        self.lists('wrap', members=MEMBERS, from_is_list=2)
        got = self.copy('wrap', self.raw(u'Body\n', sender=B,
                                         to='wrap@' + HOST),
                        members=(A, B))
        self.assertIn(u'--- embedded message', self.norm(got))
        self.assertEqual(self.header(got, 'From'),
                         u'b--- via Wrap <wrap@%s>' % HOST)
        self.assert_delivered_golden('transform_from_is_list_wrap', got)


FOOTER = u'-- \nFooter of %(real_name)s (%(list_name)s)\n'
HEADER = u'Header of %(real_name)s\n'



class DecorationTest(TransformBase):
    def test_header_footer_plain_text(self):
        self.lists(msg_header=HEADER, msg_footer=FOOTER)
        got = self.copy('test', self.raw(u'Body\n'))
        self.assertIn(b'\n\nHeader of Test\nBody\n-- \n'
                      b'Footer of Test (test)\n', got.data)
        self.assertEqual(self.parts(got), [(u'text/plain; charset="us-ascii"',
                                            u'7bit')])
        self.assert_delivered_golden('transform_decorate_plain', got)
        # a body without trailing newline gets one before the footer
        got = self.copy('test', self.raw(u'No newline'))
        self.assertIn(b'\n\nHeader of Test\nNo newline\n-- \nFooter of',
                      got.data)
        # header and footer both empty: the body is untouched
        self.configure('test', msg_header=u'', msg_footer=u'')
        got = self.copy('test', self.raw(u'Body\n'))
        self.assertTrue(got.data.endswith(b'\n\nBody\n'))

    def test_header_footer_multipart(self):
        self.lists(msg_header=HEADER, msg_footer=FOOTER)
        # multipart/mixed: header and footer become extra parts
        ctype, body = self.multipart('mixed', [
            u'Content-Type: text/plain; charset="us-ascii"\n\nBody\n',
            u'Content-Type: application/octet-stream\n'
            u'Content-Disposition: attachment; filename="a.bin"\n\nDATA\n'])
        got = self.copy('test', self.raw(body, ctype=ctype))
        text = self.norm(got)
        self.assertLess(text.index(u'Header of Test'), text.index(u'Body'))
        self.assertLess(text.index(u'<binary '), text.index(u'Footer of Test'))
        self.assertEqual([c.split(';')[0] for c, _ in self.parts(got)],
                         ['text/plain', 'text/plain',
                          'application/octet-stream', 'text/plain'])
        self.assert_delivered_golden('transform_decorate_mixed', got)
        # multipart/alternative: the whole message is wrapped
        ctype, body = self.multipart('alternative', [
            u'Content-Type: text/plain; charset="us-ascii"\n\nPlain\n',
            u'Content-Type: text/html; charset="us-ascii"\n\n<p>Html</p>\n'])
        got = self.copy('test', self.raw(body, ctype=ctype))
        self.assertTrue(self.header(got, 'Content-Type').startswith(
            u'multipart/mixed'))
        kinds = [c.split(';')[0] for c, _ in self.parts(got)]
        self.assertEqual(kinds, ['text/plain', 'text/plain', 'text/html',
                                 'text/plain'])
        self.assert_delivered_golden('transform_decorate_alternative', got)
        # text/html is wrapped too
        got = self.copy('test', self.raw(u'<p>Html</p>\n',
                                         ctype=u'text/html; charset=us-ascii'))
        self.assertEqual([c.split(';')[0] for c, _ in self.parts(got)],
                         ['text/plain', 'text/html', 'text/plain'])

    def test_header_footer_charsets(self):
        # German list: the list charset is ISO-8859-1
        self.lists('de', language='de', msg_header=u'',
                   msg_footer=u'-- \nFu\xdfzeile \xfcber %(real_name)s\n')
        to = 'de@' + HOST

        # base64 UTF-8 body: re-encoded in ISO-8859-1, as the footer needs
        raw = self.raw(base64.b64encode(u'Gr\xfc\xdfe\n'.encode('utf-8')) +
                       b'\n', to=to, subject=u'x',
                       ctype=u'text/plain; charset="utf-8"',
                       headers=(u'Content-Transfer-Encoding: base64',))
        got = self.copy('de', raw)
        self.assertEqual(self.parts(got), [
            (u'text/plain; charset="iso-8859-1"', u'quoted-printable')])
        self.assertIn(b'Gr=FC=DFe', got.data)
        self.assertIn(b'Fu=DFzeile =FCber De', got.data)
        self.assertNotIn(b'base64', got.data)
        self.assert_delivered_golden('transform_decorate_base64_utf8_latin1',
                                     got)

        # characters that ISO-8859-1 cannot hold: the footer is added in the
        # message's own charset, UTF-8, and sent as base64 again
        raw = self.raw(base64.b64encode(u'Preis: 5 €\n'.encode('utf-8')) +
                       b'\n', to=to, subject=u'x',
                       ctype=u'text/plain; charset="utf-8"',
                       headers=(u'Content-Transfer-Encoding: base64',))
        got = self.copy('de', raw)
        self.assertEqual(self.parts(got), [(u'text/plain; charset="utf-8"',
                                            u'base64')])
        self.assertIn(u'Preis: 5 €\n-- \nFu\xdfzeile \xfcber De',
                      self.norm(got).replace(u'--\nFu', u'-- \nFu'))
        self.assert_delivered_golden('transform_decorate_utf8_euro', got)

        # 7bit ASCII body: the footer's ISO-8859-1 charset is adopted
        got = self.copy('de', self.raw(u'Hallo\n', to=to, subject=u'x'))
        self.assertEqual(self.parts(got), [
            (u'text/plain; charset="iso-8859-1"', u'quoted-printable')])

        # multipart/mixed: the footer part is its own ISO-8859-1 part
        ctype, body = self.multipart('mixed', [
            u'Content-Type: text/plain; charset="utf-8"\n'
            u'Content-Transfer-Encoding: 8bit\n\nGr\xfc\xdfe\n'])
        got = self.copy('de', self.raw(body, to=to, subject=u'x', ctype=ctype))
        self.assertEqual(self.parts(got), [
            (u'text/plain; charset="utf-8"', u'8bit'),
            (u'text/plain; charset="iso-8859-1"', u'quoted-printable')])
        self.assert_delivered_golden('transform_decorate_mixed_latin1', got)

    def test_header_footer_message_charset_differs(self):
        # English list (us-ascii footer) and an ISO-8859-1 message: ASCII
        # cannot hold the body, so the message charset is kept
        self.lists(msg_footer=FOOTER)
        raw = self.raw(u'Gr\xfc\xdfe\n'.encode('iso-8859-1'),
                       subject=u'x', ctype=u'text/plain; charset="iso-8859-1"',
                       headers=(u'Content-Transfer-Encoding: 8bit',))
        got = self.copy('test', raw)
        self.assertEqual(self.parts(got), [
            (u'text/plain; charset="iso-8859-1"', u'quoted-printable')])
        self.assertIn(b'Gr=FC=DFe', got.data)
        self.assertIn(b'Footer of Test', got.data)
        self.assert_delivered_golden('transform_decorate_latin1_message', got)

    def test_header_footer_japanese(self):
        self.lists('ja', language='ja',
                   msg_footer=u'-- \nフッター %(real_name)s\n')
        body = u'こんにちは\n'.encode('iso-2022-jp')
        raw = self.raw(body, to='ja@' + HOST, subject=u'x',
                       ctype=u'text/plain; charset="iso-2022-jp"',
                       headers=(u'Content-Transfer-Encoding: 7bit',))
        got = self.copy('ja', raw)
        self.assertEqual(self.parts(got), [
            (u'text/plain; charset="iso-2022-jp"', u'7bit')])
        self.assertIn(u'こんにちは\n-- \n'
                      u'フッター Ja',
                      self.norm(got).replace(u'--\nフ', u'-- \nフ'))
        self.assert_delivered_golden('transform_decorate_japanese', got)



class PersonalizedDeliveryTest(TransformBase):
    FOOTER = (u'-- \nSent to %(user_address)s (%(user_name)s)\n'
              u'Options: %(user_optionsurl)s\n')

    def setup_list(self, name, personalize, **attrs):
        self.create_list(name, personalize=personalize,
                         msg_footer=self.FOOTER, **attrs)
        self.subscribe(name, A, B, realnames={A: u'Anna Alpha'})
        return name

    def test_personalize_off(self):
        self.setup_list('test', 0)
        msgs = self.flow('test', self.raw(u'Body\n'))
        # one transaction for both members, no per-member values
        self.assertEqual([sorted(m.rcpttos) for m in msgs], [[A, B]])
        # no per-member values: the template keys are left visibly missing
        self.assertIn(u"Sent to <Missing key: u'user_address'> ",
                      self.raw_str(msgs[0]))
        self.assertEqual(self.header(msgs[0], 'To'), u'test@' + HOST)

    def test_personalize_1(self):
        self.setup_list('test', 1)
        msgs = self.flow('test', self.raw(u'Body\n'))
        self.assertEqual(sorted(m.rcpttos[0] for m in msgs), [A, B])
        self.assertEqual([len(m.rcpttos) for m in msgs], [1, 1])
        for m in msgs:
            rcpt = m.rcpttos[0]
            self.assertIn(u'Sent to %s (' % rcpt, self.raw_str(m))
            # the To: header is the list's, there is no Cc:
            self.assertEqual(self.header(m, 'To'), u'test@' + HOST)
            self.assertIsNone(self.header(m, 'Cc'))
        by_rcpt = dict((m.rcpttos[0], m) for m in msgs)
        self.assertIn(u'Sent to a@example.com (Anna Alpha)',
                      self.raw_str(by_rcpt[A]))
        self.assertIn(u'Sent to b@example.com (b@example.com)',
                      self.raw_str(by_rcpt[B]))
        self.assertIn(u'Options: http://%s/mailman/options/test/'
                      u'a%%40example.com' % HOST, self.raw_str(by_rcpt[A]))
        self.assert_delivered_golden('transform_personalize_1_a', by_rcpt[A])
        self.assert_delivered_golden('transform_personalize_1_b', by_rcpt[B])

    def test_personalize_2(self):
        self.setup_list('test', 2)
        msgs = self.flow('test', self.raw(u'Body\n'))
        self.assertEqual(sorted(m.rcpttos[0] for m in msgs), [A, B])
        self.assertEqual([len(m.rcpttos) for m in msgs], [1, 1])
        by_rcpt = dict((m.rcpttos[0], m) for m in msgs)
        # To: is the recipient (with the real name if known), the list
        # address moves to Cc:
        self.assertEqual(self.header(by_rcpt[A], 'To'),
                         u'Anna Alpha <a@example.com>')
        self.assertEqual(self.header(by_rcpt[B], 'To'), u'b@example.com')
        for m in msgs:
            self.assertEqual(self.header(m, 'Cc'), u'test@' + HOST)
        self.assertIn(u'Sent to a@example.com (Anna Alpha)',
                      self.raw_str(by_rcpt[A]))
        self.assert_delivered_golden('transform_personalize_2_a', by_rcpt[A])
        self.assert_delivered_golden('transform_personalize_2_b', by_rcpt[B])

    def test_personalize_2_with_reply_to_list(self):
        # with reply_goes_to_list == 1 the list is already in Reply-To:, so
        # no Cc: is added
        self.setup_list('test', 2, reply_goes_to_list=1)
        msgs = self.flow('test', self.raw(u'Body\n'))
        self.assertEqual(len(msgs), 2)
        for m in msgs:
            self.assertIsNone(self.header(m, 'Cc'))
            self.assertEqual(self.header(m, 'Reply-To'), u'test@' + HOST)

    def test_personalize_2_nonascii_name(self):
        self.setup_list('de', 2, language='de')
        self.configure('de', msg_footer=self.FOOTER)
        self.subscribe('de', 'c@example.com',
                       realnames={'c@example.com': u'J\xf6rg M\xfcller'},
                       charset='iso-8859-1')
        msgs = self.flow('de', self.raw(u'Body\n', to='de@' + HOST))
        by_rcpt = dict((m.rcpttos[0], m) for m in msgs)
        c = by_rcpt['c@example.com']
        self.assertIn(u'to: J\xf6rg M\xfcller <c@example.com>', self.norm(c))
        self.assertIn(b'=?iso-8859-1?q?J=F6rg_M=FCller?=', c.data)
        # %(user_name)s falls back to the address, see
        # test_user_name_nonascii_in_footer
        self.assertIn(u'Sent to c@example.com (c@example.com)', self.norm(c))
        self.assert_delivered_golden('transform_personalize_2_nonascii', c)

    # Bug: tests/KNOWN-BUGS, "Decorate loses a non-ASCII member name".
    @unittest.expectedFailure
    def test_user_name_nonascii_in_footer(self):
        self.setup_list('de', 1, language='de')
        self.subscribe('de', 'c@example.com',
                       realnames={'c@example.com': u'J\xf6rg M\xfcller'},
                       charset='iso-8859-1')
        msgs = self.flow('de', self.raw(u'Body\n', to='de@' + HOST))
        c = [m for m in msgs if m.rcpttos == ['c@example.com']][0]
        self.assertIn(u'Sent to c@example.com (J\xf6rg M\xfcller)',
                      self.norm(c))



class TopicsTest(TransformBase):
    TOPICS = [(u'bugs', u'bug\ndefect', u'Bug reports', False),
              (u'ads', u'^sale$', u'Advertising', False)]
    C3 = 'c@example.com'

    def setup_list(self, **attrs):
        self.lists(members=(A, B, self.C3), topics=self.TOPICS,
                   topics_enabled=True, **attrs)

    def rcpts(self, msgs):
        return sorted(r for m in msgs for r in m.rcpttos)

    def test_x_topics_header(self):
        self.setup_list()
        got = self.copy('test', self.raw(u'Body\n', subject=u'A BUG report'),
                        members=(A, B, self.C3))
        self.assertEqual(self.header(got, 'X-Topics'), u'bugs')
        # Keywords: header, several patterns of one topic, two topics
        got = self.copy('test', self.raw(
            u'Body\n', subject=u'Defect and more',
            headers=(u'Keywords: sale',)), members=(A, B, self.C3))
        self.assertEqual(sorted(self.header(got, 'X-Topics').split()),
                         [u'ads', u'bugs'])
        self.assert_delivered_golden('transform_topics_two_hits', got)
        # no hit, no header
        got = self.copy('test', self.raw(u'Body\n', subject=u'Nothing'),
                        members=(A, B, self.C3))
        self.assertIsNone(self.header(got, 'X-Topics'))

    def test_body_lines(self):
        self.setup_list()
        # header-like lines at the top of the body are scanned
        raw = self.raw(u'Keywords: defect\nSubject: more\n\nrest\n',
                       subject=u'Nothing')
        got = self.copy('test', raw, members=(A, B, self.C3))
        self.assertEqual(self.header(got, 'X-Topics'), u'bugs')
        self.assert_delivered_golden('transform_topics_body', got)
        # ... unless topics_bodylines_limit is 0
        self.configure('test', topics_bodylines_limit=0)
        got = self.copy('test', raw, members=(A, B, self.C3))
        self.assertIsNone(self.header(got, 'X-Topics'))
        self.configure('test', topics_bodylines_limit=5)
        # only header-like lines count: an intro line stops the scan; a
        # Unix From_ line, continued headers and (as the standard library
        # parser has it) a stray leading continuation line are fine
        for body, hit in ((u'Some intro\nKeywords: defect\n', False),
                          (u' indented\nKeywords: defect\n', True),
                          (u'From someone Mon Jan  1 12:00:00 2024\n'
                           u'Keywords: defect\n', True),
                          (u'Subject: nothing\n\tabout a bug\n\nrest\n',
                           True),
                          (u'\n\nKeywords: defect\n', True)):
            got = self.copy('test', self.raw(body, subject=u'Nothing'),
                            members=(A, B, self.C3))
            self.assertEqual(self.header(got, 'X-Topics'),
                             u'bugs' if hit else None, body)
        # multipart/alternative: the text/plain part is scanned
        ctype, body = self.multipart('alternative', [
            u'Content-Type: text/plain\n\nKeywords: sale\n',
            u'Content-Type: text/html\n\n<p>x</p>\n'])
        got = self.copy('test', self.raw(body, ctype=ctype, subject=u'x'),
                        members=(A, B, self.C3))
        self.assertEqual(self.header(got, 'X-Topics'), u'ads')

    def test_topics_disabled(self):
        self.setup_list()
        self.configure('test', topics_enabled=False)
        got = self.copy('test', self.raw(u'Body\n', subject=u'A bug'),
                        members=(A, B, self.C3))
        self.assertIsNone(self.header(got, 'X-Topics'))

    def test_member_topic_selection(self):
        self.setup_list()
        self.set_member_topics('test', A, 'bugs')
        self.set_member_topics('test', self.C3, 'ads')
        self.set_member_option('test', A, 'ReceiveNonmatchingTopics', 0)
        self.set_member_option('test', self.C3, 'ReceiveNonmatchingTopics', 1)
        # a bug report: A (bugs) and B (no interests) get it, C does not
        msgs = self.flow('test', self.raw(u'Body\n', subject=u'a bug'))
        self.assertEqual(self.rcpts(msgs), [A, B])
        # an ad: B and C
        msgs = self.flow('test', self.raw(u'Body\n', subject=u'Hi',
                                          headers=(u'Keywords: sale',)))
        self.assertEqual(self.rcpts(msgs), [B, self.C3])
        # no topic hit: only members without interests, or who asked for
        # non-matching posts (C)
        msgs = self.flow('test', self.raw(u'Body\n', subject=u'Hi'))
        self.assertEqual(self.rcpts(msgs), [B, self.C3])
        # and with the flag the other way round
        self.set_member_option('test', A, 'ReceiveNonmatchingTopics', 1)
        self.set_member_option('test', self.C3, 'ReceiveNonmatchingTopics', 0)
        msgs = self.flow('test', self.raw(u'Body\n', subject=u'Hi'))
        self.assertEqual(self.rcpts(msgs), [A, B])
        # topics disabled: everyone, whatever they selected
        self.configure('test', topics_enabled=False)
        msgs = self.flow('test', self.raw(u'Body\n', subject=u'a bug'))
        self.assertEqual(self.rcpts(msgs), [A, B, self.C3])


TEXT_PART = u'Content-Type: text/plain; charset="us-ascii"\n\nBody text\n'
HTML_PART = (u'Content-Type: text/html; charset="us-ascii"\n\n'
             u'<p>Html <b>text</b></p>\n')



def attachment(ctype, filename, data=u'DATA\n', disposition=u'attachment'):
    return (u'Content-Type: %s\nContent-Disposition: %s; filename="%s"\n\n%s'
            % (ctype, disposition, filename, data))



class ContentFilterTest(TransformBase):
    """Handlers/MimeDel (and Moderate/Hold interplay through dispose())."""

    def setUp(self):
        super(ContentFilterTest, self).setUp()
        # lynx is not installed; use a tiny converter
        self.env['MMTEST_HTML2TEXT'] = u' '.join([
            env.PYTHON, os.path.join(env.SRC, 'tests', 'mmtest',
                                     'html2text.py')])

    def cf_list(self, **attrs):
        settings = dict(filter_content=True, filter_mime_types=[],
                        pass_mime_types=[], filter_filename_extensions=[],
                        pass_filename_extensions=[],
                        convert_html_to_plaintext=False,
                        collapse_alternatives=False, filter_action=0,
                        msg_footer=u'')
        settings.update(attrs)
        return self.lists(**self.as_text_lists(settings))

    LIST_SETTINGS = ('filter_mime_types', 'pass_mime_types',
                     'filter_filename_extensions', 'pass_filename_extensions')

    def as_text_lists(self, settings):
        # config_list -i wants these as one entry per line
        return dict((k, u'\n'.join(v) if k in self.LIST_SETTINGS else v)
                    for k, v in settings.items())

    def reconfigure(self, **attrs):
        self.configure('test', **self.as_text_lists(attrs))

    def mixed(self, *parts, **kw):
        return self.mp_raw('mixed', list(parts), **kw)

    def test_filter_mime_types(self):
        self.cf_list(filter_mime_types=[u'image/gif', u'audio'])
        # a filtered attachment goes, the rest is recast to the one part left
        got = self.copy('test', self.mixed(
            TEXT_PART, attachment(u'image/gif', u'a.gif')))
        self.assertEqual(self.kinds(got), [u'text/plain'])
        self.assertEqual(self.header(got, 'X-Content-Filtered-By'),
                         u'Mailman/MimeDel 2.1.39')
        self.assertNotIn(b'image/gif', got.data)
        self.assertIn(u'Body text', self.norm(got))
        self.assert_delivered_golden('transform_filter_gif_removed', got)
        # a main type filters all subtypes; unfiltered types stay
        got = self.copy('test', self.mixed(
            TEXT_PART, attachment(u'audio/mpeg', u'a.mp3'),
            attachment(u'image/png', u'a.png')))
        self.assertEqual(self.kinds(got), [u'text/plain', u'image/png'])
        self.assertIn(b'X-Content-Filtered-By', got.data)
        # nothing to filter: no marker header
        got = self.copy('test', self.mixed(
            TEXT_PART, attachment(u'image/png', u'a.png')))
        self.assertEqual(self.kinds(got), [u'text/plain', u'image/png'])
        self.assertIsNone(self.header(got, 'X-Content-Filtered-By'))
        # the outer type: the message is disposed of (filter_action 0)
        msgs = self.flow('test', self.raw(u'GIF89a\n', ctype=u'image/gif'))
        self.assertEqual(msgs, [])
        self.assertIn(u'Message discarded', self.log('vette'))

    def test_pass_mime_types(self):
        self.cf_list(pass_mime_types=[u'multipart', u'text/plain'])
        got = self.copy('test', self.mixed(TEXT_PART, HTML_PART))
        self.assertEqual(self.kinds(got), [u'text/plain'])
        self.assertNotIn(b'text/html', got.data)
        self.assertIsNotNone(self.header(got, 'X-Content-Filtered-By'))
        # the outer type is not allowed: discarded
        msgs = self.flow('test', self.raw(u'<p>x</p>\n',
                                          ctype=u'text/html'))
        self.assertEqual(msgs, [])
        # control: plain text passes, unchanged
        got = self.copy('test', self.raw(u'Body\n'))
        self.assertIsNone(self.header(got, 'X-Content-Filtered-By'))

    def test_filename_extensions(self):
        self.cf_list(filter_filename_extensions=[u'exe', u'pdf'])
        got = self.copy('test', self.mixed(
            TEXT_PART,
            attachment(u'application/octet-stream', u'Setup.EXE'),
            attachment(u'application/octet-stream', u'ok.dat')))
        self.assertEqual(self.kinds(got), [u'text/plain',
                                           u'application/octet-stream'])
        self.assertIn(b'ok.dat', got.data)
        self.assertNotIn(b'Setup', got.data)
        # the extension of a name= parameter and of an RFC 2047 encoded
        # file name count as well
        got = self.copy('test', self.mixed(
            TEXT_PART,
            u'Content-Type: application/x-foo; name="run.exe"\n\nDATA\n',
            attachment(u'application/x-bar',
                       u'=?utf-8?q?r=C3=A9sum=C3=A9.pdf?=')))
        self.assertEqual(self.kinds(got), [u'text/plain'])
        self.assert_delivered_golden('transform_filter_extensions', got)

    def test_pass_filename_extensions(self):
        self.cf_list(pass_filename_extensions=[u'txt'])
        got = self.copy('test', self.mixed(
            TEXT_PART,
            attachment(u'text/plain', u'notes.TXT'),
            attachment(u'text/plain', u'notes.doc')))
        self.assertEqual(self.kinds(got), [u'text/plain', u'text/plain'])
        self.assertIn(b'notes.TXT', got.data)
        self.assertNotIn(b'notes.doc', got.data)

    def test_empty_body_and_one_attachment(self):
        # an empty first part and one attachment: the attachment becomes
        # the message
        self.cf_list(filter_mime_types=[u'image'])
        got = self.copy('test', self.mixed(
            u'Content-Type: text/plain; charset="us-ascii"\n\n',
            attachment(u'application/pdf', u'a.pdf')))
        self.assertEqual(self.kinds(got), [u'application/pdf'])
        self.assertIsNotNone(self.header(got, 'X-Content-Filtered-By'))
        self.assert_delivered_golden('transform_filter_attachment_only', got)

    def test_collapse_alternatives(self):
        alt_ctype, alt_body = self.multipart('alternative', [
            TEXT_PART, HTML_PART], boundary='ALT')
        outer_parts = [u'Content-Type: %s\n\n%s' % (alt_ctype, alt_body),
                       attachment(u'image/png', u'a.png')]
        self.cf_list(collapse_alternatives=True)
        got = self.copy('test', self.mixed(*outer_parts))
        self.assertEqual(self.kinds(got), [u'text/plain', u'image/png'])
        self.assertIn(b'X-Content-Filtered-By', got.data)
        self.assert_delivered_golden('transform_filter_collapse', got)
        # the outer part being multipart/alternative itself
        ctype, body = self.multipart('alternative', [TEXT_PART, HTML_PART])
        got = self.copy('test', self.raw(body, ctype=ctype))
        self.assertEqual(self.kinds(got), [u'text/plain'])
        self.assertTrue(self.header(got, 'Content-Type').startswith(
            u'text/plain'))
        # control: without collapsing both alternatives stay
        self.reconfigure(collapse_alternatives=False)
        got = self.copy('test', self.raw(body, ctype=ctype))
        self.assertEqual(self.kinds(got), [u'text/plain', u'text/html'])

    def test_convert_html_to_plaintext(self):
        self.cf_list(convert_html_to_plaintext=True,
                     pass_mime_types=[u'multipart', u'text'])
        got = self.copy('test', self.raw(u'<p>Html <b>text</b></p>\n',
                                         ctype=u'text/html; charset=us-ascii'))
        self.assertEqual(self.kinds(got), [u'text/plain'])
        self.assertIn(u'CONVERTED: Html text', self.norm(got))
        self.assertIsNotNone(self.header(got, 'X-Content-Filtered-By'))
        self.assert_delivered_golden('transform_filter_html_to_text', got)
        got = self.copy('test', self.mixed(TEXT_PART, HTML_PART))
        self.assertEqual(self.kinds(got), [u'text/plain', u'text/plain'])
        self.assertIn(u'CONVERTED: Html text', self.norm(got))
        # control: switched off, the HTML is kept
        self.reconfigure(convert_html_to_plaintext=False)
        got = self.copy('test', self.mixed(TEXT_PART, HTML_PART))
        self.assertEqual(self.kinds(got), [u'text/plain', u'text/html'])
        self.assertNotIn(u'CONVERTED', self.norm(got))

    def test_filter_content_off(self):
        # control for everything above: the same message passes unfiltered
        self.cf_list(filter_content=False, filter_mime_types=[u'image'])
        got = self.copy('test', self.mixed(
            TEXT_PART, attachment(u'image/gif', u'a.gif')))
        self.assertEqual(self.kinds(got), [u'text/plain', u'image/gif'])
        self.assertIsNone(self.header(got, 'X-Content-Filtered-By'))

    def bad(self):
        return sorted(glob.glob(os.path.join(env.VAR, 'qfiles', 'bad',
                                             '*.pck')))

    def test_filter_action(self):
        bad_msg = lambda: self.mixed(  # noqa: E731
            attachment(u'image/gif', u'a.gif'))
        good_msg = lambda: self.raw(u'Body\n')  # noqa: E731
        # 0: discard silently
        self.cf_list(filter_mime_types=[u'image'], filter_action=0)
        msgs = self.flow('test', bad_msg())
        self.assertEqual(msgs, [])
        self.assertEqual(self.bad(), [])
        self.assertIn(u'Message discarded', self.log('vette'))
        # positive control
        self.copy('test', good_msg())

        # 1: reject, the sender gets the reason
        self.reconfigure(filter_action=1)
        msgs = self.flow('test', bad_msg())
        self.assertEqual(len(msgs), 1)
        notice = self.only(msgs, A)
        self.assertIn(u'After content filtering, the message was empty',
                      self.raw_str(notice))
        self.assert_delivered_golden('transform_filter_reject_empty', notice)
        msgs = self.flow('test', self.raw(u'GIF89a\n', ctype=u'image/gif'))
        notice = self.only(msgs, A)
        self.assertIn(u"The message's content type was explicitly "
                      u"disallowed", self.raw_str(notice))
        self.assert_delivered_golden('transform_filter_reject_type', notice)
        # positive control
        self.copy('test', good_msg())

        # 2: forward to the list owner, nothing to the members
        self.reconfigure(filter_action=2)
        msgs = self.flow('test', self.raw(u'GIF89a\n', ctype=u'image/gif'))
        self.assertEqual(len(msgs), 1)
        fwd = self.only(msgs, 'owner@example.com')
        self.assertIn(u'Content filtered message notification',
                      self.raw_str(fwd))
        self.assertEqual(self.bad(), [])
        self.assert_delivered_golden('transform_filter_forward_owner', fwd)
        # positive control
        self.copy('test', good_msg())

        # 3: preserved in the bad queue
        self.reconfigure(filter_action=3)
        msgs = self.flow('test', self.raw(u'GIF89a\n', ctype=u'image/gif'))
        self.assertEqual(msgs, [])
        self.assertEqual(len(self.bad()), 1)
        # positive control
        self.copy('test', good_msg())

    def test_filter_action_reasons(self):
        self.cf_list(filter_action=1, pass_mime_types=[u'multipart',
                                                       u'text/plain'],
                     filter_filename_extensions=[u'exe'],
                     pass_filename_extensions=[u'txt'])
        for raw, reason in (
                (self.raw(u'<p>x</p>\n', ctype=u'text/html'),
                 u"content type was not explicitly allowed"),
                (self.raw(u'x\n', ctype=u'text/plain; name="a.exe"'),
                 u"file extension was explicitly disallowed"),
                (self.raw(u'x\n', ctype=u'text/plain; name="a.doc"'),
                 u"file extension was not explicitly allowed")):
            msgs = self.flow('test', raw)
            self.assertIn(reason, self.raw_str(self.only(msgs, A)))


DEFER, REJECT, DISCARD, ACCEPT, HOLD = 0, 2, 3, 6, 7



class HeaderFilterTest(TransformBase):
    """SpamDetect: header_filter_rules, and Hold: bounce_matching_headers."""

    def rules(self, *rules, **attrs):
        self.lists(header_filter_rules=list(rules), **attrs)

    def test_discard_rule(self):
        self.rules((u'^x-spam: yes', DISCARD, False))
        msgs = self.flow('test', self.raw(u'Body\n', headers=(
            u'X-Spam: yes',)))
        self.assertEqual(msgs, [])
        self.assertEqual(self.held('test'), [])
        self.assertIn(u'Message discarded', self.log('vette'))
        # control: the same message without the header goes through
        self.copy('test', self.raw(u'Body\n'))

    def test_reject_rule(self):
        self.rules((u'^x-spam: yes', REJECT, False))
        msgs = self.flow('test', self.raw(u'Body\n', headers=(
            u'X-Spam: yes',)))
        notice = self.only(msgs, A)
        self.assertEqual(len(msgs), 1)
        self.assertIn(u'Message rejected by filter rule match',
                      self.raw_str(notice))
        self.assert_delivered_golden('transform_header_rule_reject', notice)
        self.copy('test', self.raw(u'Body\n'))

    def test_hold_rule(self):
        self.rules((u'^x-spam: yes', HOLD, False))
        msgs = self.flow('test', self.raw(u'Body\n', headers=(
            u'X-Spam: yes',)))
        self.assertEqual(len(self.held('test')), 1)
        self.assertEqual(len(msgs), 2)
        self.assertIn(u'Header matched regexp: ^x-spam: yes',
                      self.raw_str(self.only(msgs, self.owner())))
        self.assert_delivered_golden('transform_header_rule_hold_owner',
                                     self.only(msgs, self.owner()))
        self.assert_delivered_golden('transform_header_rule_hold_sender',
                                     self.only(msgs, A))
        self.copy('test', self.raw(u'Body\n'))
        self.assertEqual(len(self.held('test')), 1)

    def test_accept_and_defer_rules(self):
        self.rules((u'^x-trusted: yes', ACCEPT, False),
                   (u'^x-spam: yes', DISCARD, False),
                   (u'^x-old: yes', DEFER, False),
                   (u'^x-old: yes', DEFER, False))
        spam = (u'X-Spam: yes',)
        # the first matching rule wins: ACCEPT stops the check
        self.copy('test', self.raw(u'Body\n',
                                   headers=spam + (u'X-Trusted: yes',)))
        # control: without the ACCEPT header the DISCARD rule applies
        self.assertEqual(self.flow('test', self.raw(u'Body\n', headers=spam)),
                         [])
        # a DEFER rule is switched off
        self.copy('test', self.raw(u'Body\n', headers=(u'X-Old: yes',)))

    def test_patterns(self):
        # several patterns per rule (any matches), comments and blank lines
        self.rules((u'# a comment\n\n^x-one: yes\n^x-two: .*[0-9]$',
                    DISCARD, False))
        for header in (u'X-One: yes', u'X-Two: abc7'):
            self.assertEqual(
                self.flow('test', self.raw(u'Body\n', headers=(header,))), [],
                header)
        for header in (u'X-Two: abc', u'# a comment: yes', u'X-One: no'):
            self.copy('test', self.raw(u'Body\n', headers=(header,)))

    def test_sub_part_headers(self):
        # headers of attachments are checked too
        self.rules((u'filename=.*\\.exe', REJECT, False))
        raw = self.mp_raw('mixed', [
            TEXT_PART, attachment(u'application/octet-stream', u'a.exe')])
        msgs = self.flow('test', raw)
        self.assertIn(u'Message rejected by filter rule match',
                      self.raw_str(self.only(msgs, A)))
        raw = self.mp_raw('mixed', [
            TEXT_PART, attachment(u'application/octet-stream', u'a.dat')])
        self.copy('test', raw)

    def test_nonascii_pattern_german(self):
        self.rules((u'^subject:.*K\xe4se', REJECT, False),
                   language='de')
        to = 'test@' + HOST
        for subject in (u'=?iso-8859-1?q?Ich_mag_K=E4se?=',
                        u'=?utf-8?q?Ich_mag_K=C3=A4se?=',
                        u'=?utf-8?b?SWNoIG1hZyBLw6RzZQ==?='):
            msgs = self.flow('test', self.raw(u'Body\n', to=to,
                                              subject=subject))
            self.assertIn(u'Nachricht wurde durch Filter-Regeln blockiert',
                          self.raw_str(self.only(msgs, A)), subject)
        self.assert_delivered_golden(
            'transform_header_rule_nonascii_reject', self.only(msgs, A))
        # control: no match
        self.copy('test', self.raw(u'Body\n', to=to,
                                   subject=u'=?iso-8859-1?q?Ich_mag_Kuchen?='))
        # A pattern may contain XML character references (as the web form
        # stores characters the page's charset lacks) and \\u escapes;
        # matching is case-insensitive.
        for pattern in (u'^subject:.*K&#228;SE', u'^subject:.*k\\u00c4se',
                        u'^subject:.*K\xe4se'):
            self.configure('test', header_filter_rules=[
                (pattern, REJECT, False)])
            msgs = self.flow('test', self.raw(
                u'Body\n', to=to,
                subject=u'=?iso-8859-1?q?Ich_mag_K=E4se?='))
            self.assertIn(u'Nachricht wurde durch Filter-Regeln blockiert',
                          self.raw_str(self.only(msgs, A)), pattern)

    def test_nonascii_pattern_japanese(self):
        self.rules((u'^subject:.*テスト', DISCARD, False),
                   language='ja')
        to = 'test@' + HOST
        # "test" in katakana, ISO-2022-JP encoded
        subject = u'=?iso-2022-jp?b?GyRCJUYlOSVIGyhC?='
        self.assertEqual(self.flow('test', self.raw(u'Body\n', to=to,
                                                    subject=subject)), [])
        self.assertIn(u'Message discarded', self.log('vette'))
        self.copy('test', self.raw(u'Body\n', to=to, subject=u'plain'))

    def test_undecodable_headers(self):
        # an unknown charset falls back to ISO-8859-1 for matching; broken
        # encoded words do not crash the handler
        self.rules((u'^subject:.*abc', REJECT, False))
        msgs = self.flow('test', self.raw(u'Body\n',
                                          subject=u'=?x-unknown?q?abc?='))
        self.assertIn(u'Message rejected by filter rule match',
                      self.raw_str(self.only(msgs, A)))
        self.copy('test', self.raw(u'Body\n',
                                   subject=u'=?utf-8?b?!!!?= xyz'))
        self.copy('test', self.raw(u'Body\n',
                                   subject=u'=?x-unknown?q?xyz?='))

    def test_invalid_pattern_is_ignored(self):
        # A broken pattern is logged and skipped.  It is not the first
        # pattern here, so the unbound-variable problem in SpamDetect does
        # not show.
        self.allow_errors = True
        self.rules((u'^x-spam: no\n(unclosed', DISCARD, False))
        self.copy('test', self.raw(u'Body\n'))
        self.assertIn(u'ignoring header_filter_rules invalid pattern: '
                      u'(unclosed', self.log('error'))

    def test_header_rules_with_owner_mail(self):
        # mail to -owner is never rejected or held by header rules, it is
        # discarded (REJECT) or passed (HOLD)
        self.rules((u'^x-spam: yes', REJECT, False))
        msgs = self.flow('test', self.raw(
            u'Body\n', to='test-owner@' + HOST, headers=(u'X-Spam: yes',)),
            script='owner')
        self.assertEqual(msgs, [])
        self.assertEqual(self.held('test'), [])

    BOUNCE = (u'# not this\n'
              u'X-Spam-Flag: yes\n'
              u'Subject: .*V[i1]agra\n'
              u'no colon on this line\n'
              u'X-Bad: (unclosed\n')

    def test_bounce_matching_headers(self):
        self.lists(bounce_matching_headers=self.BOUNCE)
        msgs = self.flow('test', self.raw(
            u'Body\n', headers=(u'X-Spam-Flag: YES',)))
        self.assertEqual(len(self.held('test')), 1)
        self.assertEqual(len(msgs), 2)
        self.assert_delivered_golden('transform_bounce_matching_owner',
                                     self.only(msgs, self.owner()))
        self.assert_delivered_golden('transform_bounce_matching_sender',
                                     self.only(msgs, A))
        # second line, case-insensitive regexp
        self.flow('test', self.raw(u'Body\n', subject=u'Buy v1AGRA now'))
        self.assertEqual(len(self.held('test')), 2)
        # control: no match is delivered
        self.copy('test', self.raw(u'Body\n', subject=u'Hello',
                                   headers=(u'X-Spam-Flag: no',)))
        # the comment is not a rule
        self.copy('test', self.raw(u'Body\n', headers=(u'# not this: x',)))
        self.assertEqual(len(self.held('test')), 2)
        # the broken lines are logged
        self.assertIn(u'bad bounce_matching_header line', self.log('config'))
        self.assertIn(u'bad regexp in bounce_matching_header line',
                      self.log('config'))

    def test_invalid_first_pattern_shunts_message(self):
        # Today a message is shunted when the very first pattern of the
        # rules does not compile; see KNOWN-BUGS ("SpamDetect crashes
        # on an invalid first header_filter_rules pattern").
        self.allow_errors = True
        self.allow_shunt = True
        self.rules((u'(unclosed', DISCARD, False))
        msgs = self.flow('test', self.raw(u'Body\n'))
        self.assertEqual(msgs, [])
        self.assertEqual(len(self.queue_all('shunt')), 1)
        self.assertIn(u"local variable 'mo' referenced before assignment",
                      self.log('error'))

    # Bug: tests/KNOWN-BUGS,
    # "SpamDetect crashes on an invalid first header_filter_rules pattern".
    @unittest.expectedFailure
    def test_invalid_first_pattern_is_ignored(self):
        self.allow_errors = True
        self.allow_shunt = True
        self.rules((u'(unclosed', DISCARD, False))
        self.copy('test', self.raw(u'Body\n'))



class ScrubNondigestTest(TransformBase):
    """Handlers/Scrubber in the incoming pipeline (scrub_nondigest).  The list
    does not archive, so that only this handler saves attachments."""

    def attachments(self, name='test'):
        base = os.path.join(env.VAR, 'archives', 'private', name,
                            'attachments')
        found = []
        for root, _dirs, files in os.walk(base):
            for f in files:
                found.append(os.path.join(root, f))
        return sorted(found)

    def test_scrub_nondigest(self):
        self.lists(scrub_nondigest=True, msg_footer=u'', archive=False)
        raw = self.mp_raw('mixed', [
            TEXT_PART,
            attachment(u'application/octet-stream', u'data.bin',
                       u'BINARY\n'),
            u'Content-Type: text/html; charset="us-ascii"\n'
            u'Content-Disposition: attachment; filename="page.html"\n\n'
            u'<p>Html</p>\n',
            u'Content-Type: text/plain; charset="us-ascii"\n'
            u'Content-Disposition: attachment; filename="notes.txt"\n\n'
            u'Some notes\n'])
        got = self.copy('test', raw)
        text = self.norm(got)
        # the binary and HTML attachments are replaced by text and a link,
        # all in one text/plain message; text/plain parts are left alone
        # even when they are attachments
        self.assertEqual(self.kinds(got), [u'text/plain'])
        self.assertEqual(text.count(u'URL: <http://%s/pipermail/test/'
                                    u'attachments/20240101/' % HOST), 2)
        self.assertIn(u'Body text', text)
        self.assertNotIn(u'BINARY', text)
        self.assertNotIn(u'<p>Html</p>', text)
        self.assertIn(u'Some notes', text)
        self.assertIn(u'Name: data.bin', text)
        self.assertIn(u'Type: application/octet-stream', text)
        self.assert_delivered_golden('transform_scrub_nondigest', got)
        # the attachments were saved in the private archive
        files = self.attachments()
        self.assertEqual(sorted(os.path.basename(f) for f in files),
                         ['attachment.bin', 'attachment.html'])
        contents = {}
        for f in files:
            with io.open(f, 'rb') as fp:
                contents[os.path.basename(f)] = fp.read()
        self.assertEqual(contents['attachment.bin'], b'BINARY\n')
        # HTML is saved sanitised (ARCHIVE_HTML_SANITIZER): escaped text
        self.assertEqual(contents['attachment.html'],
                         b'<tt>\n&lt;p&gt;Html&lt;/p&gt;<br>\n\n</tt>\n')
        # a message without attachments is left alone
        got = self.copy('test', self.raw(u'Plain\n'))
        self.assertTrue(got.data.endswith(b'\n\nPlain\n'))

    def test_scrub_off_keeps_attachments(self):
        # control: the same message with scrub_nondigest off (the default)
        self.lists(msg_footer=u'', archive=False)
        raw = self.mp_raw('mixed', [
            TEXT_PART,
            attachment(u'application/octet-stream', u'data.bin',
                       u'BINARY\n')])
        got = self.copy('test', raw)
        self.assertEqual(self.kinds(got), [u'text/plain',
                                           u'application/octet-stream'])
        self.assertIn(b'BINARY', got.data)
        self.assertEqual(self.attachments(), [])

    def test_scrub_nonascii_attachment_name_and_text(self):
        self.lists('de', language='de', scrub_nondigest=True, msg_footer=u'',
                   archive=False)
        raw = self.mp_raw('mixed', [
            u'Content-Type: text/plain; charset="iso-8859-1"\n'
            u'Content-Transfer-Encoding: 8bit\n\n'.encode('ascii') +
            u'Gr\xfc\xdfe\n'.encode('iso-8859-1'),
            attachment(u'application/pdf',
                       u'=?utf-8?q?Gr=C3=BC=C3=9Fe.pdf?=', u'PDF\n')],
            to='de@' + HOST)
        got = self.copy('de', raw)
        text = self.norm(got)
        self.assertIn(u'Gr\xfc\xdfe\n', text)
        self.assertNotIn(u'PDF\n', text)
        self.assertIn(u'URL         : <http://%s/pipermail/de/attachments/'
                      % HOST, text)
        self.assertEqual(len(self.attachments('de')), 1)
        self.assert_delivered_golden('transform_scrub_nonascii', got)

    def test_scrub_message_rfc822(self):
        self.lists(scrub_nondigest=True, msg_footer=u'', archive=False)
        inner = (u'Content-Type: message/rfc822\n\n'
                 u'From: x@example.org\nSubject: inner\n\nInner body\n')
        got = self.copy('test', self.mp_raw('mixed', [TEXT_PART, inner]))
        text = self.norm(got)
        self.assertIn(u'Body text', text)
        self.assertIn(u'An embedded message was scrubbed...', text)
        self.assertNotIn(u'Inner body', text)
        # The extension is the first that mimetypes lists for the type,
        # which follows the string hashes; this process and Mailman's share
        # PYTHONHASHSEED and the system's tables.  See KNOWN-BUGS:
        # "Scrubber picks the extension of a nameless attachment by dict
        # order".
        ext = mimetypes.guess_all_extensions('message/rfc822',
                                             strict=False)[0]
        self.assertEqual([os.path.basename(f) for f in self.attachments()],
                         ['attachment' + ext])
        self.assert_delivered_golden(
            'transform_scrub_rfc822', got,
            mask=[(r'attachment' + re.escape(ext) + r'\b',
                   u'attachment<EXT>')])



class CleanseDKIMTest(TransformBase):
    SIGNED = (u'DKIM-Signature: v=1; a=rsa-sha256; d=example.com; s=x; b=abc',
              u'DomainKey-Signature: a=rsa-sha1; d=example.com; b=def',
              u'Authentication-Results: mx.example.com; dkim=pass')

    def present(self, captured):
        return dict((h, self.header(captured, h) is not None)
                    for h in ('DKIM-Signature', 'DomainKey-Signature',
                              'Authentication-Results',
                              'X-Mailman-Original-DKIM-Signature',
                              'X-Mailman-Original-DomainKey-Signature',
                              'X-Mailman-Original-Authentication-Results'))

    def check(self, name, setting, expected_original, expected_renamed,
              **attrs):
        """Post a signed message with REMOVE_DKIM_HEADERS = setting."""
        self.env['MMTEST_REMOVE_DKIM_HEADERS'] = str(setting)
        got = self.copy(name, self.raw(
            u'Body\n', to=name + u'@' + HOST, headers=self.SIGNED))
        present = self.present(got)
        for h in ('DKIM-Signature', 'DomainKey-Signature',
                  'Authentication-Results'):
            self.assertEqual(present[h], expected_original,
                             (setting, attrs, h))
            self.assertEqual(present['X-Mailman-Original-' + h],
                             expected_renamed, (setting, attrs, h))
        return got

    def test_remove_dkim_headers(self):
        self.lists('test')
        self.lists('munge', from_is_list=1)
        self.lists('wrap', from_is_list=2)
        # 0: never remove
        self.check('test', 0, True, False)
        self.check('munge', 0, True, False)
        # 1: only when From: is munged
        self.check('test', 1, True, False)
        self.check('munge', 1, False, False)
        # (a wrapped message gets an outer message without these headers
        # either way, see WrapMessage.KEEPERS; they are kept inside the
        # wrapped original, which is not a "munged From:" case)
        got = self.check('wrap', 1, False, False)
        self.assertIn(u'--- embedded message', self.norm(got))
        self.assertIn(u'dkim-signature: v=1; a=rsa-sha256', self.norm(got))
        # 2: always remove
        self.check('test', 2, False, False)
        self.check('munge', 2, False, False)
        got = self.check('wrap', 2, False, False)
        self.assertIn(u'--- embedded message', self.norm(got))
        self.assertNotIn(u'dkim-signature', self.norm(got))
        # 3: always remove, keep a copy under a new name
        got = self.check('test', 3, False, True)
        self.assertIn(b'X-Mailman-Original-DKIM-Signature: v=1; '
                      b'a=rsa-sha256', got.data)
        self.assert_delivered_golden('transform_dkim_renamed', got)

    def test_anonymous_list_always_removes(self):
        # the signatures go even with REMOVE_DKIM_HEADERS = 0; with 3 they
        # are kept under the new names as for any list
        self.lists('anon', anonymous_list=True)
        self.check('anon', 0, False, False)
        self.check('anon', 3, False, True)
