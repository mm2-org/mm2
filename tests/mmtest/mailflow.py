"""MailFlowMixin: helpers for posting mail and following it through queues.

Use together with MailmanTestCase.  Everything goes through subprocesses and
files on disk.
"""
from __future__ import print_function

import os
import re
from email.header import Header
from email.mime.text import MIMEText

from mmtest import env
from mmtest.compat import PY2, to_bytes, to_text
from mmtest.golden import assert_golden
from mmtest.normalize import normalize_message

FIXED_MESSAGE_ID = '<mmtest-0001@example.com>'
FIXED_DATE = 'Mon, 01 Jan 2024 12:00:00 +0000'
HOST = 'localhost.localdomain'

# Queues that never count as "not drained".
_IGNORED_QUEUES = ('shunt', 'bad')



class MailFlowMixin(object):
    allow_shunt = False

    def tearDown(self):
        super(MailFlowMixin, self).tearDown()
        # Only reached when the base tearDown passed.
        if not self.allow_shunt:
            shunted = self.queue_all('shunt')
            if shunted:
                tail = self.log('error').splitlines(True)[-20:]
                self.fail('var/qfiles/shunt is not empty: %s\n'
                          'tail of var/logs/error:\n%s' % (
                              ', '.join(shunted), u''.join(tail)))

    def make_message(self, sender='member@example.com',
                     to='test@localhost.localdomain', subject='Hello',
                     body='Body\n', headers=None, charset='us-ascii'):
        # Subject and body are text; non-ASCII ones are encoded with
        # ``charset`` in the same way on Python 2 and 3.
        body = to_text(body)
        subject = to_text(subject)
        msg = MIMEText(body, 'plain', charset)
        msg['From'] = sender
        msg['To'] = to
        try:
            subject.encode('ascii')
            msg['Subject'] = str(subject)
        except UnicodeEncodeError:
            msg['Subject'] = Header(subject, charset)
        msg['Message-ID'] = FIXED_MESSAGE_ID
        msg['Date'] = FIXED_DATE
        for key, value in sorted((headers or {}).items()):
            del msg[key]
            msg[key] = value
        if PY2:
            return to_bytes(msg.as_string())
        return msg.as_bytes()

    def flow(self, listname, raw, script='post'):
        """Post raw mail, run the queues, return what was sent."""
        self.smtp.clear()
        self.assert_ok(self.post(listname, raw, script=script))
        self.drain()
        return list(self.smtp.messages)

    def sent(self):
        """Run the queues; return (and forget) what was mailed."""
        self.drain()
        msgs = list(self.smtp.messages)
        self.smtp.clear()
        return msgs

    def sent_to(self, msgs, rcpt):
        """Messages whose envelope has exactly the one recipient rcpt."""
        return [m for m in msgs if [r.lower() for r in m.rcpttos] ==
                [rcpt.lower()]]

    def only(self, msgs, rcpt):
        found = self.sent_to(msgs, rcpt)
        self.assertEqual(len(found), 1, 'messages for %s: %r' % (
            rcpt, [m.rcpttos for m in msgs]))
        return found[0]

    def raw(self, body, sender='a@example.com', to='test@' + HOST,
            subject='Hello', headers=(), ctype=None):
        """Raw mail as bytes.  ``body`` and ``subject`` are text; the whole
        thing is encoded as UTF-8 unless they are bytes already."""
        lines = [u'From: %s' % sender, u'To: %s' % to,
                 u'Subject: %s' % subject, u'Message-ID: ' + FIXED_MESSAGE_ID,
                 u'Date: ' + FIXED_DATE]
        if ctype is not None:
            lines.append(u'MIME-Version: 1.0')
            lines.append(u'Content-Type: ' + ctype)
        for h in headers:
            lines.append(to_text(h))
        head = to_bytes(u'\n'.join(lines) + u'\n\n')
        return head + to_bytes(body)

    @staticmethod
    def multipart(subtype, parts, boundary='BOUND', extra=u''):
        """(ctype, body) of a multipart message from ``parts``: each is text
        (encoded as UTF-8) or bytes, and starts with its own part headers."""
        body = b''
        for part in parts:
            body += to_bytes(u'--%s\n' % boundary) + to_bytes(part) + b'\n'
        body += to_bytes(u'--%s--\n' % boundary)
        return u'multipart/%s; boundary="%s"%s' % (
            subtype, boundary, extra), body

    def confirm_cookie(self, captured):
        """The cookie of a confirmation mail (Subject: confirm <cookie>)."""
        found = re.findall(r'^Subject: confirm ([0-9a-f]{40})\s*$',
                           to_text(captured.data, 'latin-1'), re.M)
        self.assertEqual(len(found), 1, 'no confirmation cookie in:\n%s' %
                         to_text(captured.data, 'utf-8', errors='replace'))
        return found[0]

    def post(self, listname, raw, script='post'):
        return self.run_script(script, listname, stdin=raw)

    def _queue_entries(self, name):
        path = os.path.join(env.VAR, 'qfiles', name)
        if not os.path.isdir(path):
            return []
        return sorted(f for f in os.listdir(path)
                      if f.endswith('.pck') or f.endswith('.bak'))

    def queue_all(self, name):
        """All entries (.pck and .bak) of a queue directory."""
        return self._queue_entries(name)

    def queue(self, name):
        return [f for f in self._queue_entries(name) if f.endswith('.pck')]

    def _busy_queues(self, ignore=()):
        base = os.path.join(env.VAR, 'qfiles')
        busy = []
        for name in sorted(os.listdir(base)):
            if name in _IGNORED_QUEUES or name in ignore:
                continue
            if self._queue_entries(name):
                busy.append(name)
        return busy

    def drain(self, max_rounds=20, ignore=()):
        """Run all queue runners until the queues are empty.  Queues named
        in ``ignore`` (e.g. 'retry', whose entries are not due yet) do not
        count as busy."""
        for rounds in range(1, max_rounds + 1):
            self.assert_ok(self.run_bin('qrunner', '-r', 'All', '-o'))
            if not self._busy_queues(ignore):
                return rounds
        self.fail('queues not empty after %d rounds: %s' %
                  (max_rounds, ', '.join(self._busy_queues(ignore))))

    def dump(self, listname='test'):
        path = os.path.join(env.VAR, 'lists', listname, 'config.pck')
        res = self.run_bin('dumpdb', path)
        self.assert_ok(res)
        return res.out

    def bounce_info(self, listname='test'):
        """{member: (score, notices left, cookie set)} from config.pck."""
        out = self.dump(listname)
        found = {}
        for mo in re.finditer(
                r'<bounce info for member (\S+)\n'
                r'\s+current score: (\S+)\n'
                r'\s+last bounce date: .*\n'
                r'\s+email notices left: (\d+)\n'
                r'\s+last notice date: .*\n'
                r'\s+confirmation cookie: (\S+)\n', out):
            found[mo.group(1)] = (float(mo.group(2)), int(mo.group(3)),
                                  mo.group(4) != 'None')
        return found

    def delivered(self, to=None):
        msgs = list(self.smtp.messages)
        if to is None:
            return msgs
        to = to.lower()
        return [m for m in msgs
                if to in [r.lower() for r in m.rcpttos]]

    def assert_delivered_golden(self, name, captured, mask=None):
        """Compare what the sink captured with the golden ``name``.  ``mask``
        is a list of (regex, replacement) applied, in order, to the final
        text (envelope lines included) for values the normaliser does not
        mask; keep them narrow and say in the test what they hide."""
        rcpts = u', '.join(sorted(to_text(r) for r in captured.rcpttos))
        head = u'mailfrom: %s\nrcpttos:%s\n' % (
            to_text(captured.mailfrom), u' ' + rcpts if rcpts else u'')
        text = head + normalize_message(captured.data)
        for regex, replacement in mask or ():
            text = re.sub(regex, replacement, text)
        assert_golden(self, 'mail/' + name, text)

    def assert_each_delivered_golden(self, name, msgs, expect=None,
                                     mask=None):
        """A golden for every message in ``msgs`` (``name``, or
        ``name_<n>`` when there are several), after putting them in a
        stable order.  ``expect`` is the number of messages required;
        without it there must be at least one."""
        if expect is not None:
            self.assertEqual(len(msgs), expect, 'envelopes: %r' %
                             [m.rcpttos for m in msgs])
        elif not msgs:
            self.fail('no mail was sent for golden %s' % name)
        msgs = sorted(msgs, key=lambda m: (
            sorted(m.rcpttos), normalize_message(m.data)))
        for n, m in enumerate(msgs, 1):
            self.assert_delivered_golden(
                name + ('_%d' % n if len(msgs) > 1 else ''), m, mask=mask)
