"""A small fake SMTP server that captures the mail sent to it.

It speaks enough SMTP for smtplib: HELO, EHLO (8BITMIME, SIZE), MAIL FROM,
RCPT TO, DATA, RSET, NOOP, QUIT.  It serves every connection in its own
daemon thread, supports several transactions per connection, and uses only
plain ``socket`` and ``threading`` so it works on Python 2 and 3.
"""
import collections
import re
import socket
import threading
import time

Captured = collections.namedtuple('Captured', 'mailfrom rcpttos data')

_ADDR_RE = re.compile(br'^\s*:\s*<([^>]*)>')



def _address(arg):
    m = _ADDR_RE.match(arg)
    if m:
        return m.group(1).decode('latin-1')
    return arg.lstrip(b' :').split(b' ')[0].strip(b'<>').decode('latin-1')



class SMTPSink(object):
    def __init__(self):
        self.messages = []
        self._cond = threading.Condition()
        self._rcpt_rules = {}
        self._conn_code = None
        self._sock = None
        self._thread = None
        self._conns = set()
        self._stopping = False
        self.port = None

    # -- control --------------------------------------------------------

    def start(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(('127.0.0.1', 0))
        sock.listen(16)
        self._sock = sock
        self.port = sock.getsockname()[1]
        self._stopping = False
        self._thread = threading.Thread(target=self._serve)
        self._thread.daemon = True
        self._thread.start()
        return self.port

    def stop(self):
        self._stopping = True
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                # Wake up a blocked accept().
                wake = socket.create_connection(('127.0.0.1', self.port), 5)
                wake.close()
            except (socket.error, OSError):
                pass
            sock.close()
        with self._cond:
            conns = list(self._conns)
        for conn in conns:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except (socket.error, OSError):
                pass
        if self._thread is not None:
            self._thread.join(5)
            self._thread = None

    def clear(self):
        with self._cond:
            del self.messages[:]

    def refuse(self, rcpt, code, text='refused'):
        with self._cond:
            self._rcpt_rules[rcpt.lower()] = (code, text)

    def refuse_connection(self, code):
        with self._cond:
            self._conn_code = code

    def reset_rules(self):
        with self._cond:
            self._rcpt_rules = {}
            self._conn_code = None

    def wait_for_message(self, count=1, timeout=30.0):
        """Wait until at least `count` messages arrived; True if so."""
        deadline = time.time() + timeout
        with self._cond:
            while len(self.messages) < count:
                left = deadline - time.time()
                if left <= 0:
                    return False
                self._cond.wait(left)
            return True

    # -- server ---------------------------------------------------------

    def _serve(self):
        sock = self._sock
        while not self._stopping:
            try:
                conn, _ = sock.accept()
            except (socket.error, OSError):
                break
            if self._stopping:
                conn.close()
                break
            with self._cond:
                self._conns.add(conn)
            t = threading.Thread(target=self._session, args=(conn,))
            t.daemon = True
            t.start()

    def _session(self, conn):
        try:
            self._dialog(conn, conn.makefile('rb'))
        except (socket.error, OSError):
            pass
        finally:
            with self._cond:
                self._conns.discard(conn)
            try:
                conn.close()
            except (socket.error, OSError):
                pass

    def _reply(self, conn, code, *lines):
        out = b''
        for i, line in enumerate(lines):
            sep = b'-' if i < len(lines) - 1 else b' '
            out += (str(code).encode('ascii') + sep +
                    line.encode('latin-1') + b'\r\n')
        conn.sendall(out)

    def _dialog(self, conn, rfile):
        mailfrom = None
        rcpts = []
        self._reply(conn, 220, 'mmtest SMTP sink ready')
        while True:
            line = rfile.readline()
            if not line:
                return
            line = line.rstrip(b'\r\n')
            verb, _, arg = line.partition(b' ')
            verb = verb.upper()
            if verb == b'EHLO':
                self._reply(conn, 250, 'mmtest', '8BITMIME',
                            'SIZE 52428800')
            elif verb == b'HELO':
                self._reply(conn, 250, 'mmtest')
            elif verb == b'MAIL':
                with self._cond:
                    code = self._conn_code
                if code:
                    self._reply(conn, code, 'connection refused by rule')
                    continue
                mailfrom = _address(arg[len(b'FROM'):])
                rcpts = []
                self._reply(conn, 250, 'ok')
            elif verb == b'RCPT':
                if mailfrom is None:
                    self._reply(conn, 503, 'need MAIL first')
                    continue
                rcpt = _address(arg[len(b'TO'):])
                with self._cond:
                    rule = self._rcpt_rules.get(rcpt.lower())
                if rule:
                    self._reply(conn, rule[0], rule[1])
                else:
                    rcpts.append(rcpt)
                    self._reply(conn, 250, 'ok')
            elif verb == b'DATA':
                if mailfrom is None or not rcpts:
                    self._reply(conn, 503, 'need RCPT first')
                    continue
                self._reply(conn, 354, 'end data with <CR><LF>.<CR><LF>')
                data = self._read_data(rfile)
                if data is None:
                    return
                with self._cond:
                    self.messages.append(Captured(mailfrom, rcpts, data))
                    self._cond.notify_all()
                mailfrom, rcpts = None, []
                self._reply(conn, 250, 'queued')
            elif verb == b'RSET':
                mailfrom, rcpts = None, []
                self._reply(conn, 250, 'ok')
            elif verb == b'NOOP':
                self._reply(conn, 250, 'ok')
            elif verb == b'QUIT':
                self._reply(conn, 221, 'bye')
                return
            else:
                self._reply(conn, 500, 'unrecognised command')

    def _read_data(self, rfile):
        lines = []
        while True:
            line = rfile.readline()
            if not line:
                return None
            line = line.rstrip(b'\r\n')
            if line == b'.':
                break
            if line.startswith(b'.'):
                line = line[1:]
            lines.append(line)
        return b''.join(l + b'\n' for l in lines)
