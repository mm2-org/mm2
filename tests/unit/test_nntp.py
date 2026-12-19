"""Mailman.NNTP, the NNTP client of the news gateway: what goes over the
wire and what it returns, against canned server responses."""
from __future__ import print_function

import io
import os
import shutil
import socket
import tempfile

from unit.base import UnitTestCase



class NNTPTest(UnitTestCase):
    def setUp(self):
        UnitTestCase.setUp(self)
        from Mailman import NNTP
        self.NNTP = NNTP
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home)
        self.home = home
        self.setenv('HOME', home)
        self.client_end, self.server_end = socket.socketpair()
        self.addCleanup(self.client_end.close)
        self.addCleanup(self.server_end.close)
        self.connected = []
        self.pending = []

        def create_connection(address, *args):
            self.connected.append(address)
            return self.client_end
        self.patch(NNTP.socket, 'create_connection', create_connection)

    def serve(self, data):
        """Queue the server's responses (after the greeting)."""
        self.pending.append(data)

    def sent(self):
        """Everything the client wrote, once it has closed the socket."""
        self.server_end.settimeout(5)
        out = []
        while True:
            data = self.server_end.recv(65536)
            if not data:
                break
            out.append(data)
        return b''.join(out)

    def connect(self, greeting=b'200 ready\r\n', **kws):
        self.server_end.sendall(greeting + b''.join(self.pending))
        return self.NNTP.NNTP('news.example.org', 1119, **kws)

    def test_reader_mode_group_and_quit(self):
        self.serve(b'200 reader\r\n211 3 2 4 Comp.Test\r\n205 bye\r\n')
        conn = self.connect(readermode=True)
        self.assertEqual(self.connected, [('news.example.org', 1119)])
        self.assertEqual(conn.getwelcome(), '200 reader')
        self.assertEqual(conn.group('comp.test'),
                         ('211 3 2 4 Comp.Test', '3', '2', '4', 'comp.test'))
        self.assertEqual(conn.quit(), '205 bye')
        self.assertEqual(self.sent(),
                         b'mode reader\r\nGROUP comp.test\r\nQUIT\r\n')

    def test_head_and_body_lines_are_bytes(self):
        self.serve(b'221 7 <a@b> head\r\n'
                   b'Subject: Gr\xfc\xdfe\r\n'
                   b'..Dotted: x\r\n'
                   b'.\r\n'
                   b'222 7 <a@b> body\n'
                   b'line one\n'
                   b'..\n'
                   b'.\n')
        conn = self.connect()
        self.assertEqual(conn.head('7'), (
            '221 7 <a@b> head', '7', '<a@b>',
            [b'Subject: Gr\xfc\xdfe', b'.Dotted: x']))
        self.assertEqual(conn.body('7'), (
            '222 7 <a@b> body', '7', '<a@b>', [b'line one', b'.']))

    def test_post_sends_crlf_lines_dot_stuffed(self):
        self.serve(b'340 send\r\n240 ok\r\n205 bye\r\n')
        conn = self.connect()
        fp = io.BytesIO(b'Subject: x\n\n.leading dot\nGr\xfc\xdfe\n')
        self.assertEqual(conn.post(fp), '240 ok')
        conn.quit()
        self.assertEqual(self.sent(),
                         b'POST\r\nSubject: x\r\n\r\n..leading dot\r\n'
                         b'Gr\xfc\xdfe\r\n.\r\nQUIT\r\n')

    def test_error_responses(self):
        self.serve(b'440 posting not allowed\r\n411 no such group\r\n'
                   b'500 what\r\n600 odd\r\n')
        conn = self.connect()
        with self.assertRaises(self.NNTP.error_temp) as cm:
            conn.post(io.BytesIO(b'x\n'))
        self.assertEqual(str(cm.exception), '440 posting not allowed')
        self.assertEqual(cm.exception.response, '440 posting not allowed')
        self.assertRaises(self.NNTP.NNTPTemporaryError, conn.group, 'x')
        self.assertRaises(self.NNTP.NNTPPermanentError, conn.group, 'x')
        self.assertRaises(self.NNTP.NNTPProtocolError, conn.group, 'x')
        for name in ('NNTPTemporaryError', 'NNTPPermanentError',
                     'NNTPProtocolError', 'NNTPReplyError', 'NNTPDataError'):
            self.assertTrue(issubclass(getattr(self.NNTP, name),
                                       self.NNTP.NNTPError))

    def test_greeting_with_an_error_code(self):
        self.assertRaises(self.NNTP.NNTPPermanentError, self.connect,
                          greeting=b'502 no permission\r\n')

    def test_closed_connection_is_eof(self):
        conn = self.connect()
        self.server_end.shutdown(socket.SHUT_WR)
        self.assertRaises(EOFError, conn.head, '1')

    def test_authentication(self):
        self.serve(b'381 password\r\n281 ok\r\n')
        # Stored values keep their bytes as surrogate escapes.
        self.connect(user='u', password='p\udce9')
        self.client_end.shutdown(socket.SHUT_WR)
        self.assertEqual(self.sent(),
                         b'authinfo user u\r\nauthinfo pass p\xe9\r\n')

    def test_other_non_ascii_characters_go_out_in_utf8(self):
        # A name typed on a web page is stored as text: what is not a
        # surrogate escape is sent in UTF-8 instead of raising.
        self.serve(b'211 1 1 1 de.gr\xc3\xbc\xc3\x9fe\r\n')
        conn = self.connect()
        self.assertEqual(conn.group(u'de.gr\xfc\xdfe')[0],
                         u'211 1 1 1 de.gr\udcc3\udcbc\udcc3\udc9fe')
        self.client_end.shutdown(socket.SHUT_WR)
        self.assertEqual(self.sent(), b'GROUP de.gr\xc3\xbc\xc3\x9fe\r\n')

    def test_mode_reader_after_authentication(self):
        self.serve(b'480 auth first\r\n381 password\r\n281 ok\r\n'
                   b'200 reader\r\n')
        conn = self.connect(readermode=True, user='u', password='p')
        self.assertEqual(conn.getwelcome(), '200 reader')
        self.client_end.shutdown(socket.SHUT_WR)
        self.assertEqual(self.sent(),
                         b'mode reader\r\nauthinfo user u\r\n'
                         b'authinfo pass p\r\nmode reader\r\n')

    def test_user_from_netrc(self):
        path = os.path.join(self.home, '.netrc')
        with open(path, 'w') as fp:
            fp.write('machine news.example.org login nu password np\n')
        os.chmod(path, 0o600)
        self.serve(b'381 password\r\n281 ok\r\n')
        self.connect()
        self.client_end.shutdown(socket.SHUT_WR)
        self.assertEqual(self.sent(),
                         b'authinfo user nu\r\nauthinfo pass np\r\n')

    def test_empty_response_passes(self):
        # Python 2's nntplib let an empty response line through.
        self.serve(b'\r\n')
        conn = self.connect()
        self.assertEqual(conn.quit(), '')

    def test_replies_split_at_ascii_whitespace(self):
        # \x1c is whitespace for str.split(), not for Python 2's bytes.
        self.serve(b'211 3\x1c2 4 g\r\n')
        conn = self.connect()
        self.assertEqual(conn.group('g'),
                         ('211 3\x1c2 4 g', '3\x1c2', '4', 'g', 'g'))
