"""Tests of mmtest.nntpsink, through raw sockets so that they do not depend
on nntplib (which Python 3.13 no longer has)."""
import socket
import unittest

from mmtest.nntpsink import NNTPSink



class NNTPSinkTest(unittest.TestCase):
    def setUp(self):
        self.sink = NNTPSink()
        self.port = self.sink.start()
        self.addCleanup(self.sink.stop)

    def talk(self, data):
        """Send ``data`` (ending with QUIT) and return everything the server
        answered, greeting included."""
        sock = socket.create_connection(('127.0.0.1', self.port), 10)
        self.addCleanup(sock.close)
        sock.sendall(data)
        f = sock.makefile('rb')
        out = []
        while True:
            line = f.readline()
            if not line:
                break
            out.append(line)
        return b''.join(out)

    def test_greeting_mode_reader_and_quit(self):
        out = self.talk(b'MODE READER\r\nQUIT\r\n')
        self.assertEqual(out.split(b'\r\n')[:3], [
            b'200 mmtest NNTP sink ready, posting ok',
            b'200 reader mode, posting ok', b'205 bye'])
        self.assertEqual(self.sink.commands, ['MODE READER', 'QUIT'])

    def test_group_range(self):
        self.sink.add_group('empty')
        self.sink.add_group('expired', first=5, last=4)
        self.sink.add_article('g', 3, b'Subject: a\n\nx\n')
        self.sink.add_article('g', 7, b'Subject: b\n\ny\n')
        out = self.talk(b'GROUP g\r\nGROUP empty\r\nGROUP expired\r\n'
                        b'GROUP nosuch\r\nQUIT\r\n')
        self.assertEqual(out.split(b'\r\n')[1:5], [
            b'211 2 3 7 g', b'211 0 1 0 empty', b'211 0 5 4 expired',
            b'411 no such group'])

    def test_head_body_article_with_dot_stuffing(self):
        self.sink.add_article('g', 1, b'Subject: a\nFrom: b@x\n\n.dot\nend\n')
        out = self.talk(b'GROUP g\r\nHEAD 1\r\nBODY 1\r\nARTICLE 1\r\n'
                        b'HEAD 2\r\nQUIT\r\n')
        self.assertEqual(out.split(b'\r\n')[2:], [
            b'221 1 <1@nntpsink.invalid>', b'Subject: a', b'From: b@x', b'.',
            b'222 1 <1@nntpsink.invalid>', b'..dot', b'end', b'.',
            b'220 1 <1@nntpsink.invalid>', b'Subject: a', b'From: b@x', b'',
            b'..dot', b'end', b'.',
            b'423 no such article number', b'205 bye', b''])

    def test_article_without_headers(self):
        self.sink.add_article('g', 1, b'\nbody\n')
        out = self.talk(b'GROUP g\r\nHEAD 1\r\nQUIT\r\n')
        self.assertEqual(out.split(b'\r\n')[2:4],
                         [b'221 1 <1@nntpsink.invalid>', b'.'])

    def test_head_without_group(self):
        out = self.talk(b'HEAD 1\r\nQUIT\r\n')
        self.assertEqual(out.split(b'\r\n')[1], b'423 no such article number')

    def test_post_unstuffs(self):
        out = self.talk(b'POST\r\nSubject: x\r\n\r\n..a\r\nb\r\n.\r\n'
                        b'QUIT\r\n')
        self.assertEqual(out.split(b'\r\n')[1:3],
                         [b'340 send article', b'240 article received'])
        self.assertEqual(self.sink.posted, [b'Subject: x\n\n.a\nb\n'])

    def test_post_refused(self):
        self.sink.post_start = (440, 'posting not allowed')
        out = self.talk(b'POST\r\nQUIT\r\n')
        self.assertEqual(out.split(b'\r\n')[1:3],
                         [b'440 posting not allowed', b'205 bye'])
        self.sink.post_start = (340, 'send article')
        self.sink.post_reply = (441, 'posting failed')
        out = self.talk(b'POST\r\nSubject: x\r\n\r\nb\r\n.\r\nQUIT\r\n')
        self.assertEqual(out.split(b'\r\n')[1:3],
                         [b'340 send article', b'441 posting failed'])
        self.assertEqual(self.sink.posted, [])

    def test_drop_at(self):
        self.sink.add_article('g', 1, b'Subject: a\n\nx\n')
        self.sink.drop_at = 1
        out = self.talk(b'GROUP g\r\nHEAD 1\r\nQUIT\r\n')
        self.assertEqual(out.split(b'\r\n')[1:], [b'211 1 1 1 g', b''])

    def test_unknown_command_and_authinfo(self):
        out = self.talk(b'AUTHINFO USER u\r\nAUTHINFO PASS p\r\nXYZZY\r\n'
                        b'QUIT\r\n')
        self.assertEqual(out.split(b'\r\n')[1:4], [
            b'381 password required', b'281 authentication accepted',
            b'500 command not recognized'])


if __name__ == '__main__':
    unittest.main()
