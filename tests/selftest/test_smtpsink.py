import base64
import shutil
import smtplib
import socket
import tempfile
import threading
import unittest

from mmtest.smtpsink import SMTPSink
from mmtest.tlscert import make_cert



class SMTPSinkTest(unittest.TestCase):
    def setUp(self):
        self.sink = SMTPSink()
        self.port = self.sink.start()
        self.addCleanup(self.sink.stop)

    def connect(self):
        s = smtplib.SMTP('127.0.0.1', self.port, timeout=10)
        self.addCleanup(self._close, s)
        return s

    def _close(self, s):
        try:
            s.close()
        except Exception:
            pass

    def test_single_message(self):
        s = self.connect()
        s.sendmail('a@example.com', ['b@example.com'],
                   b'Subject: hi\r\n\r\nhello\r\n')
        s.quit()
        self.assertEqual(len(self.sink.messages), 1)
        m = self.sink.messages[0]
        self.assertEqual(m.mailfrom, 'a@example.com')
        self.assertEqual(m.rcpttos, ['b@example.com'])
        self.assertEqual(m.data, b'Subject: hi\n\nhello\n')

    def test_ehlo_features(self):
        s = self.connect()
        code, _ = s.ehlo()
        self.assertEqual(code, 250)
        self.assertTrue(s.has_extn('8bitmime'))
        self.assertTrue(s.has_extn('size'))

    def test_two_recipients_one_transaction(self):
        s = self.connect()
        s.sendmail('a@example.com', ['b@example.com', 'c@example.com'],
                   b'Subject: x\r\n\r\nbody\r\n')
        self.assertEqual(len(self.sink.messages), 1)
        self.assertEqual(self.sink.messages[0].rcpttos,
                         ['b@example.com', 'c@example.com'])

    def test_dot_stuffing(self):
        # smtplib stuffs the body itself; the sink must undo exactly that.
        s = self.connect()
        s.sendmail('a@example.com', ['b@example.com'],
                   b'Subject: x\r\n\r\n.x\r\n..y\r\n.\r\nz\r\n')
        self.assertEqual(self.sink.messages[0].data,
                         b'Subject: x\n\n.x\n..y\n.\nz\n')

    def test_dot_unstuffing_on_the_wire(self):
        sock = socket.create_connection(('127.0.0.1', self.port), 10)
        self.addCleanup(sock.close)
        f = sock.makefile('rb')
        f.readline()
        sock.sendall(b'HELO x\r\nMAIL FROM:<a@example.com>\r\n'
                     b'RCPT TO:<b@example.com>\r\nDATA\r\n'
                     b'S: x\r\n\r\n..x\r\n.\r\nQUIT\r\n')
        while f.readline():
            pass
        self.assertEqual(self.sink.messages[0].data, b'S: x\n\n.x\n')

    def test_two_transactions_one_connection(self):
        s = self.connect()
        s.sendmail('a@example.com', ['b@example.com'], b'S: 1\r\n\r\none\r\n')
        s.sendmail('c@example.com', ['d@example.com'], b'S: 2\r\n\r\ntwo\r\n')
        self.assertEqual([m.mailfrom for m in self.sink.messages],
                         ['a@example.com', 'c@example.com'])
        self.assertEqual(self.sink.messages[1].rcpttos, ['d@example.com'])

    def test_refused_recipient(self):
        self.sink.refuse('bad@example.com', 550)
        s = self.connect()
        refused = s.sendmail('a@example.com',
                             ['bad@example.com', 'good@example.com'],
                             b'S: x\r\n\r\nbody\r\n')
        self.assertEqual(refused, {'bad@example.com': (550, b'refused')})
        self.assertEqual(self.sink.messages[0].rcpttos, ['good@example.com'])

    def test_refuse_connection_451(self):
        self.sink.refuse_connection(451)
        s = self.connect()
        with self.assertRaises(smtplib.SMTPSenderRefused) as cm:
            s.sendmail('a@example.com', ['b@example.com'], b'S: x\r\n\r\n')
        self.assertEqual(cm.exception.smtp_code, 451)
        self.assertEqual(self.sink.messages, [])
        self.sink.reset_rules()
        s.rset()
        s.sendmail('a@example.com', ['b@example.com'], b'S: x\r\n\r\n')
        self.assertEqual(len(self.sink.messages), 1)

    def test_8bit_body_preserved(self):
        body = b'Subject: x\r\n\r\n' + bytes(bytearray(range(128, 256))) + \
            b'\r\n'
        s = self.connect()
        s.sendmail('a@example.com', ['b@example.com'], body)
        self.assertEqual(self.sink.messages[0].data, body.replace(b'\r', b''))

    def test_concurrent_connections_and_clear(self):
        def send(n):
            s = smtplib.SMTP('127.0.0.1', self.port, timeout=10)
            s.sendmail('a%d@example.com' % n, ['b@example.com'],
                       b'S: x\r\n\r\nbody\r\n')
            s.quit()
        threads = [threading.Thread(target=send, args=(i,))
                   for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(self.sink.messages), 8)
        self.assertTrue(self.sink.wait_for_message(8, 1))
        self.sink.clear()
        self.assertEqual(self.sink.messages, [])
        self.assertFalse(self.sink.wait_for_message(1, 0.1))

    def test_noop_rset_quit(self):
        s = self.connect()
        self.assertEqual(s.noop()[0], 250)
        self.assertEqual(s.rset()[0], 250)
        self.assertEqual(s.docmd('QUIT')[0], 221)

    def test_connections_are_counted(self):
        for i in range(3):
            s = self.connect()
            s.noop()
            s.quit()
        self.assertEqual(self.sink.connections, 3)

    def test_no_auth_by_default(self):
        s = self.connect()
        s.ehlo()
        self.assertFalse(s.has_extn('auth'))
        self.assertFalse(s.has_extn('starttls'))
        self.assertEqual(s.docmd('AUTH PLAIN')[0], 500)

    def test_auth_plain_and_login(self):
        self.sink.require_auth('u', 'secret')
        for mech in ('PLAIN', 'LOGIN'):
            s = self.connect()
            s.ehlo()
            self.assertEqual(s.esmtp_features['auth'].split(),
                             ['PLAIN', 'LOGIN'])
            # smtplib picks the mechanism; ask for each one by hand.
            s.esmtp_features['auth'] = mech
            s.login('u', 'secret')
            s.sendmail('a@example.com', ['b@example.com'], b'S: x\r\n\r\n')
            s.quit()
        self.assertEqual(self.sink.auths, [('PLAIN', 'u', 'secret'),
                                           ('LOGIN', 'u', 'secret')])

    def test_auth_plain_without_initial_response(self):
        self.sink.require_auth('u', 'secret')
        s = self.connect()
        s.ehlo()
        self.assertEqual(s.docmd('AUTH PLAIN')[0], 334)
        self.assertEqual(s.docmd(base64.b64encode(
            b'\0u\0secret').decode('ascii'))[0], 235)

    def test_auth_login_without_initial_response(self):
        self.sink.require_auth('u', 'secret')
        s = self.connect()
        s.ehlo()
        code, prompt = s.docmd('AUTH LOGIN')
        self.assertEqual((code, prompt), (334, b'VXNlcm5hbWU6'))
        self.assertEqual(s.docmd('dQ==')[0], 334)
        self.assertEqual(s.docmd('c2VjcmV0')[0], 235)

    def test_auth_refused(self):
        self.sink.require_auth('u', 'secret')
        s = self.connect()
        with self.assertRaises(smtplib.SMTPAuthenticationError) as cm:
            s.login('u', 'wrong')
        self.assertEqual(cm.exception.smtp_code, 535)
        self.assertEqual(self.sink.auths, [])

    def test_auth_mechanism_not_offered(self):
        self.sink.require_auth('u', 'secret', mechanisms=('GSSAPI',))
        s = self.connect()
        with self.assertRaises(smtplib.SMTPException):
            s.login('u', 'secret')
        self.assertEqual(s.docmd('AUTH PLAIN AHUAc2VjcmV0')[0], 504)

    def test_auth_without_mechanisms_has_no_extension(self):
        self.sink.require_auth('u', 'secret', mechanisms=())
        s = self.connect()
        s.ehlo()
        self.assertFalse(s.has_extn('auth'))

    def test_refuse_helo(self):
        self.sink.refuse_helo(554)
        s = self.connect()
        self.assertEqual(s.ehlo()[0], 554)
        self.assertEqual(s.helo()[0], 554)

    def tls_cert(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        cert = make_cert(d)
        if cert is None:
            self.skipTest('openssl is not available')
        return cert

    def test_starttls(self):
        self.sink.offer_starttls(*self.tls_cert())
        s = self.connect()
        s.ehlo()
        self.assertTrue(s.has_extn('starttls'))
        self.assertEqual(s.starttls()[0], 220)
        s.ehlo()
        self.assertFalse(s.has_extn('starttls'))
        s.sendmail('a@example.com', ['b@example.com'], b'S: x\r\n\r\nt\r\n')
        s.quit()
        self.assertEqual(self.sink.messages[0].data, b'S: x\n\nt\n')

    def test_ehlo_refused_after_starttls(self):
        self.sink.offer_starttls(*self.tls_cert(), ehlo_code=554)
        s = self.connect()
        s.ehlo()
        s.starttls()
        self.assertEqual(s.ehlo()[0], 554)

    def test_connection_dropped_after_starttls(self):
        self.sink.offer_starttls(*self.tls_cert(), ehlo_code='drop')
        s = self.connect()
        s.ehlo()
        s.starttls()
        with self.assertRaises(smtplib.SMTPServerDisconnected):
            s.ehlo()


if __name__ == '__main__':
    unittest.main()
