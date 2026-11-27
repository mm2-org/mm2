# -*- coding: utf-8 -*-
"""Digests: accumulation in digest.mbox, MIME and RFC 1153 digests, the size
threshold, cron/senddigests, cron/bumpdigests, digest header and footer."""
from __future__ import print_function

import email
import io
import os

from mmtest import env
from mmtest.case import MailmanTestCase
from mmtest.compat import to_text
from mmtest.mailflow import HOST, MailFlowMixin

# regular member, posts
A = 'a@example.com'
# digest member, gets MIME digests
MIME = 'mime@example.com'
# digest member, gets RFC 1153 digests
PLAIN = 'plain@example.com'



class DigestBase(MailFlowMixin, MailmanTestCase):
    def make_list(self, name='test', **attrs):
        self.create_list(name, **attrs)
        self.subscribe(name, A)
        self.subscribe(name, MIME, PLAIN, digest=True)
        self.set_member_option(name, MIME, 'DisableMime', 0)
        self.set_member_option(name, PLAIN, 'DisableMime', 1)
        return name

    def mbox_path(self, name='test'):
        return os.path.join(env.VAR, 'lists', name, 'digest.mbox')

    def mbox(self, name='test'):
        """Raw bytes of the digest accumulation file ('' if absent)."""
        path = self.mbox_path(name)
        if not os.path.exists(path):
            return b''
        with io.open(path, 'rb') as f:
            return f.read()

    def post_all(self, name='test'):
        """Three posts: plain ASCII, multipart with an attachment, and a
        non-ASCII one."""
        att = (u'Content-Type: application/octet-stream; name="data.bin"\n'
               u'Content-Disposition: attachment; filename="data.bin"\n'
               u'Content-Transfer-Encoding: base64\n\n'
               u'AAECAwQFBgcICQ==\n')
        ctype, body = self.multipart('mixed', [
            u'Content-Type: text/plain; charset=us-ascii\n\n'
            u'See the attachment.\n', att])
        raws = [
            self.raw(u'First body.\n', subject=u'First post'),
            self.raw(body, ctype=ctype, subject=u'With attachment'),
            self.raw(u'Grüße aus München €\n',
                     subject=u'Grüße',
                     headers=[u'Content-Type: text/plain; charset=utf-8',
                              u'Content-Transfer-Encoding: 8bit']),
        ]
        for raw in raws:
            self.assert_regular_only(self.flow(name, raw))
        data = self.mbox(name)
        self.assertEqual(data.count(b'\nFrom ') + data.startswith(b'From '),
                         3)

    def assert_regular_only(self, msgs):
        """The post went to the regular member only: digesters get nothing
        until the digest is sent."""
        self.assertEqual([m.rcpttos for m in msgs], [[A]])

    def send_digests(self, *args):
        self.smtp.clear()
        self.assert_ok(self.run_cron('senddigests', *args))
        self.drain()
        return list(self.smtp.messages)

    def digests(self, msgs):
        """(mime, plain): the two digest messages, one per kind of member."""
        self.assertEqual(sorted(sorted(m.rcpttos) for m in msgs),
                         [[MIME], [PLAIN]])
        return self.only(msgs, MIME), self.only(msgs, PLAIN)



class DigestContentTest(DigestBase):
    def test_mime_digest(self):
        self.make_list()
        self.post_all()
        msgs = self.send_digests()
        mime, _ = self.digests(msgs)
        data = to_text(mime.data, 'utf-8', errors='replace')
        self.assertIn(u'Subject: Test Digest, Vol 1, Issue 1', data)
        # top level: multipart/mixed with the digest's own boundary
        self.assertIn(b'Content-Type: multipart/mixed; boundary="===',
                      mime.data)
        self.assertIn(b'MIME-Version: 1.0', mime.data)
        # one message/rfc822 part per post, plus the table of contents
        self.assertEqual(mime.data.count(b'Content-Type: message/rfc822'), 3)
        self.assertIn(b'Content-Description: Today\'s Topics (3 messages)',
                      mime.data)
        self.assertIn(b'Content-Type: application/octet-stream; '
                      b'name="data.bin"', mime.data)
        # embedded messages keep their 8-bit UTF-8 as posted; the table of
        # contents is us-ascii and the non-ASCII subject becomes '?'
        self.assertIn(b'Gr\xc3\xbc\xc3\x9fe aus M\xc3\xbcnchen', mime.data)
        self.assertIn(b'   3. Gr????e (a@example.com)', mime.data)
        self.assert_delivered_golden('digest_mime', mime)
        self.assertEqual(self.mbox(), b'', 'digest.mbox is consumed')

    def test_plain_digest(self):
        self.make_list()
        self.post_all()
        msgs = self.send_digests()
        _, plain = self.digests(msgs)
        data = plain.data
        self.assertIn(b'Subject: Test Digest, Vol 1, Issue 1', data)
        self.assertIn(b'Content-Type: text/plain; charset="us-ascii"', data)
        # RFC 1153 separators: 70 dashes before the first message, 30
        # between messages (and before the footer and the end line), then
        # a line of stars under the end line.
        self.assertIn(b'\n' + b'-' * 70 + b'\n', data)
        self.assertIn(b'End of Test Digest, Vol 1, Issue 1\n', data)
        self.assertIn(b'*' * len(b'End of Test Digest, Vol 1, Issue 1'),
                      data)
        self.assertEqual(data.count(b'\n' + b'-' * 30 + b'\n'), 4)
        # attachment is scrubbed out of the plain digest
        self.assertNotIn(b'AAECAwQFBgcICQ', data)
        # today's behaviour: an English list's plain digest is us-ascii,
        # so non-ASCII text is replaced by '?' (no mojibake, but lossy)
        self.assertIn(b'Gr??e aus M?nchen ?', data)
        self.assertNotIn(b'\xc3', data)
        self.assert_delivered_golden('digest_plain', plain)
        self.assertEqual(self.mbox(), b'')

    def test_german_list_digest(self):
        # a list in German has an iso-8859-1 digest: the plain digest keeps
        # the umlauts, as that charset (quoted-printable), and the MIME
        # digest embeds the post
        self.create_list('test', language='de')
        self.subscribe('test', MIME, PLAIN, digest=True)
        self.set_member_option('test', MIME, 'DisableMime', 0)
        self.set_member_option('test', PLAIN, 'DisableMime', 1)
        raw = self.make_message(
            sender=A, to='test@' + HOST, subject=u'Gr\u00fc\u00dfe',
            body=u'Sch\u00f6ne Gr\u00fc\u00dfe\n', charset='iso-8859-1')
        # the author is not a member here: let the post through
        self.configure('test', generic_nonmember_action=0,
                       accept_these_nonmembers=[A])
        self.assertEqual(self.flow('test', raw), [])
        mime, plain = self.digests(self.send_digests())
        msg = email.message_from_bytes(plain.data)
        self.assertEqual(msg.get_content_charset(), 'utf-8')
        self.assertIn(u'Sch\u00f6ne Gr\u00fc\u00dfe'.encode('utf-8'),
                      msg.get_payload(decode=True))
        self.assert_delivered_golden('digest_german_mime', mime)
        self.assert_delivered_golden('digest_german_plain', plain)

    def test_nothing_pending(self):
        # control for the cases below: with no post there is no digest
        self.make_list()
        self.assertEqual(self.send_digests(), [])

    def test_header_footer(self):
        self.make_list(
            digest_header=u'DIGEST HEADER for %(real_name)s\n',
            digest_footer=u'DIGEST FOOTER %(real_name)s at %(host_name)s\n')
        self.post_all()
        mime, plain = self.digests(self.send_digests())
        for cap in (mime, plain):
            self.assertIn(b'DIGEST HEADER for Test', cap.data)
            self.assertIn(b'DIGEST FOOTER Test at ' + HOST.encode(),
                          cap.data)
        self.assert_delivered_golden('digest_header_footer_mime', mime)
        self.assert_delivered_golden('digest_header_footer_plain', plain)

    def test_default_header_footer(self):
        self.make_list()
        self.post_all()
        mime, plain = self.digests(self.send_digests())
        for cap in (mime, plain):
            self.assertIn(b'Test mailing list', cap.data)
            self.assertIn(b'test@' + HOST.encode(), cap.data)



class DigestTriggerTest(DigestBase):
    def test_size_threshold(self):
        self.make_list(digest_size_threshhold=1)
        # below 1 KB nothing is sent
        self.assert_regular_only(
            self.flow('test', self.raw(u'short\n', subject=u'Small')))
        self.assertGreater(len(self.mbox()), 0)
        # this one pushes digest.mbox over the threshold
        msgs = self.flow('test', self.raw(u'0123456789' * 120 + u'\n',
                                          subject=u'Big'))
        # the regular member's copy and the two digests
        self.assertEqual(len(self.sent_to(msgs, A)), 1)
        mime, plain = self.digests(
            [m for m in msgs if m.rcpttos != [A]])
        self.assertIn(b'Subject: Test Digest, Vol 1, Issue 1', mime.data)
        self.assertEqual(mime.data.count(b'Content-Type: message/rfc822'), 2)
        self.assertEqual(self.mbox(), b'')
        self.assertEqual(
            self.list_state('test', 'volume', 'next_digest_number'), (1, 2))
        self.assert_delivered_golden('digest_threshold_mime', mime)
        self.assert_delivered_golden('digest_threshold_plain', plain)

    def test_threshold_zero_disables(self):
        self.make_list(digest_size_threshhold=0)
        self.assert_regular_only(
            self.flow('test', self.raw(u'long line of text\n' * 2000)))
        self.assertGreater(len(self.mbox()), 30 * 1024)

    def test_volume_bump(self):
        self.make_list()
        self.assertEqual(
            self.list_state('test', 'volume', 'next_digest_number'), (1, 1))
        self.assert_regular_only(
            self.flow('test', self.raw(u'one\n', subject=u'One')))
        mime, _ = self.digests(self.send_digests())
        self.assertIn(b'Subject: Test Digest, Vol 1, Issue 1', mime.data)
        self.assertEqual(
            self.list_state('test', 'volume', 'next_digest_number'), (1, 2))
        # second issue of the same volume
        self.assert_regular_only(
            self.flow('test', self.raw(u'two\n', subject=u'Two')))
        mime, _ = self.digests(self.send_digests())
        self.assertIn(b'Subject: Test Digest, Vol 1, Issue 2', mime.data)
        # bump: new volume, issue number back to 1
        self.assert_ok(self.run_cron('bumpdigests', 'test'))
        self.assertEqual(
            self.list_state('test', 'volume', 'next_digest_number'), (2, 1))
        self.assert_regular_only(
            self.flow('test', self.raw(u'three\n', subject=u'Three')))
        mime, plain = self.digests(self.send_digests())
        self.assertIn(b'Subject: Test Digest, Vol 2, Issue 1', mime.data)
        self.assertIn(b'Subject: Test Digest, Vol 2, Issue 1', plain.data)
        self.assert_delivered_golden('digest_volume_bump_mime', mime)
        self.assert_delivered_golden('digest_volume_bump_plain', plain)

    def test_bumpdigests_all_lists(self):
        self.make_list()
        self.make_list('other')
        self.assert_ok(self.run_cron('bumpdigests'))
        for name in ('test', 'other'):
            self.assertEqual(
                self.list_state(name, 'volume', 'next_digest_number'),
                (2, 1), name)



class SendDigestsOptionsTest(DigestBase):
    def setUp(self):
        super(SendDigestsOptionsTest, self).setUp()
        for name in ('one', 'two', 'three'):
            self.make_list(name)
            self.assert_regular_only(self.flow(name, self.raw(
                u'body\n', to='%s@%s' % (name, HOST),
                subject=u'Post to ' + name)))

    def pending(self):
        return sorted(n for n in ('one', 'two', 'three')
                      if self.mbox(n))

    def sent_lists(self, msgs):
        return sorted(set(
            to_text(m.data).split(u'Subject: ')[1].split(u' Digest')[0]
            for m in msgs))

    def test_all_lists(self):
        msgs = self.send_digests()
        self.assertEqual(len(msgs), 6)
        self.assertEqual(self.pending(), [])

    def test_list_option(self):
        msgs = self.send_digests('-l', 'one', '-l', 'three')
        self.assertEqual(self.sent_lists(msgs), [u'One', u'Three'])
        self.assertEqual(len(msgs), 4)
        self.assertEqual(self.pending(), ['two'])

    def test_exceptlist_option(self):
        msgs = self.send_digests('-e', 'two')
        self.assertEqual(self.sent_lists(msgs), [u'One', u'Three'])
        self.assertEqual(self.pending(), ['two'])
        # a name that is not a list is ignored, the rest is sent
        msgs = self.send_digests('-e', 'nonesuch')
        self.assertEqual(self.sent_lists(msgs), [u'Two'])
        self.assertEqual(self.pending(), [])

    def test_exceptlist_with_listname(self):
        msgs = self.send_digests('-l', 'one', '-l', 'two', '-e', 'two')
        self.assertEqual(self.sent_lists(msgs), [u'One'])
        self.assertEqual(self.pending(), ['three', 'two'])

    def test_periodic_off(self):
        self.configure('one', digest_send_periodic=0)
        msgs = self.send_digests('-l', 'one')
        self.assertEqual(msgs, [])
        self.assertIn('one', self.pending())

    def test_bad_option(self):
        res = self.run_cron('senddigests', 'extra-arg')
        self.assertNotEqual(res.rc, 0)
        self.assertIn(u'Usage', res.err)
