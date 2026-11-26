"""A small fake SMTP server that captures the mail sent to it.

It speaks enough SMTP for smtplib: HELO, EHLO (8BITMIME, SIZE), MAIL FROM,
RCPT TO, DATA, RSET, NOOP, QUIT, and on request AUTH (PLAIN and LOGIN)
and STARTTLS.  It serves every connection in its own daemon thread,
supports several transactions per connection, and uses only plain
``socket``, ``ssl`` and ``threading`` so it works on Python 2 and 3.
"""
import base64
import collections
import re
import socket
import ssl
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
        self._helo_code = None
        self._auth = None
        self._tls = None
        self._tls_ehlo_code = None
        self.connections = 0
        self.auths = []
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

    def refuse_helo(self, code):
        """Answer EHLO and HELO with ``code``."""
        with self._cond:
            self._helo_code = code

    def require_auth(self, user, password, mechanisms=('PLAIN', 'LOGIN')):
        """Offer AUTH with ``mechanisms`` (none: no AUTH extension) and
        accept only ``user`` and ``password``.  Every successful login is
        recorded in ``auths`` as (mechanism, user, password)."""
        with self._cond:
            self._auth = (user, password, tuple(mechanisms))

    def offer_starttls(self, certfile, keyfile, ehlo_code=None):
        """Offer STARTTLS with this certificate.  ``ehlo_code`` answers the
        EHLO that follows the TLS handshake; 'drop' closes the connection
        instead."""
        with self._cond:
            self._tls = (certfile, keyfile)
            self._tls_ehlo_code = ehlo_code

    def reset_rules(self):
        with self._cond:
            self._rcpt_rules = {}
            self._conn_code = None
            self._helo_code = None
            self._auth = None
            self._tls = None
            self._tls_ehlo_code = None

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
                self.connections += 1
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
        secure = False
        self._reply(conn, 220, 'mmtest SMTP sink ready')
        while True:
            line = rfile.readline()
            if not line:
                return
            line = line.rstrip(b'\r\n')
            verb, _, arg = line.partition(b' ')
            verb = verb.upper()
            with self._cond:
                helo_code = self._helo_code
                auth = self._auth
                tls = self._tls
                tls_ehlo_code = self._tls_ehlo_code
            if verb in (b'EHLO', b'HELO') and secure and tls_ehlo_code:
                if tls_ehlo_code == 'drop':
                    return
                self._reply(conn, tls_ehlo_code, 'EHLO refused after TLS')
            elif verb in (b'EHLO', b'HELO') and helo_code:
                self._reply(conn, helo_code, 'greeting refused by rule')
            elif verb == b'EHLO':
                features = ['mmtest', '8BITMIME', 'SIZE 52428800']
                if auth and auth[2]:
                    features.append('AUTH ' + ' '.join(auth[2]))
                if tls and not secure:
                    features.append('STARTTLS')
                self._reply(conn, 250, *features)
            elif verb == b'HELO':
                self._reply(conn, 250, 'mmtest')
            elif verb == b'STARTTLS' and tls and not secure:
                self._reply(conn, 220, 'go ahead')
                ctx = ssl.SSLContext(getattr(ssl, 'PROTOCOL_TLS_SERVER',
                                             ssl.PROTOCOL_SSLv23))
                ctx.load_cert_chain(tls[0], tls[1])
                conn = ctx.wrap_socket(conn, server_side=True)
                rfile = conn.makefile('rb')
                secure = True
                mailfrom, rcpts = None, []
            elif verb == b'AUTH' and auth and auth[2]:
                self._auth_dialog(conn, rfile, arg, auth)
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

    def _auth_dialog(self, conn, rfile, arg, auth):
        mech, _, initial = arg.partition(b' ')
        mech = mech.upper().decode('ascii', 'replace')
        if mech not in auth[2]:
            self._reply(conn, 504, 'mechanism not offered')
            return

        def ask(prompt):
            self._reply(conn, 334, prompt)
            return rfile.readline().strip()

        try:
            if mech == 'PLAIN':
                if not initial:
                    initial = ask('')
                parts = base64.b64decode(initial).split(b'\0')
                user, password = parts[1], parts[2]
            else:
                if initial:
                    user = base64.b64decode(initial)
                else:
                    user = base64.b64decode(ask('VXNlcm5hbWU6'))
                password = base64.b64decode(ask('UGFzc3dvcmQ6'))
        except (TypeError, ValueError, IndexError):
            self._reply(conn, 501, 'cannot decode the response')
            return
        user = user.decode('latin-1')
        password = password.decode('latin-1')
        if (user, password) == auth[:2]:
            with self._cond:
                self.auths.append((mech, user, password))
            self._reply(conn, 235, 'authenticated')
        else:
            self._reply(conn, 535, 'authentication failed')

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
