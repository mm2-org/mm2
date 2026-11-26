"""A small fake NNTP server for the news gateway tests.

It speaks enough NNTP (RFC 3977) for Python 2's nntplib as Mailman uses it:
MODE READER, AUTHINFO, GROUP, HEAD, BODY, ARTICLE, POST and QUIT.  It serves
the articles of the groups it is given (cron/gate_news reads them) and
keeps the articles posted to it (Queue/NewsRunner.py writes them).  Like
smtpsink it serves every connection in its own daemon thread and uses only
plain ``socket`` and ``threading``, so it works on Python 2 and 3.

Articles are bytes with "\\n" line ends: the header lines, an empty line and
the body.  The articles the server accepted (answered 240) are kept the
same way in ``posted``, unstuffed.
"""
import socket
import threading



class NNTPSink(object):
    def __init__(self):
        self.groups = {}
        self.posted = []
        self.commands = []
        # Replies the tests can change: the greeting, the answer to POST
        # (before the article is sent) and the answer to the article.
        self.welcome = (200, 'mmtest NNTP sink ready, posting ok')
        self.post_start = (340, 'send article')
        self.post_reply = (240, 'article received')
        # HEAD of this article number closes the connection without a reply.
        self.drop_at = None
        self._lock = threading.Lock()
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
        with self._lock:
            conns = list(self._conns)
        for conn in conns:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except (socket.error, OSError):
                pass
        if self._thread is not None:
            self._thread.join(5)
            self._thread = None

    def add_group(self, name, first=None, last=None):
        """Create (or empty) a group.  ``first`` and ``last`` override the
        range GROUP reports, which is otherwise that of the articles (an
        empty group reports 1 and 0)."""
        with self._lock:
            self.groups[name] = {'articles': {}, 'range': None}
            if first is not None:
                self.groups[name]['range'] = (first, last)

    def add_article(self, group, num, article):
        with self._lock:
            self.groups.setdefault(group, {'articles': {}, 'range': None})
            self.groups[group]['articles'][num] = article

    def remove_group(self, name):
        with self._lock:
            self.groups.pop(name, None)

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
            with self._lock:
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
            with self._lock:
                self._conns.discard(conn)
            try:
                conn.close()
            except (socket.error, OSError):
                pass

    def _reply(self, conn, code, text, lines=None):
        out = str(code).encode('ascii') + b' ' + text.encode('latin-1') + \
            b'\r\n'
        if lines is not None:
            for line in lines:
                if line.startswith(b'.'):
                    line = b'.' + line
                out += line + b'\r\n'
            out += b'.\r\n'
        conn.sendall(out)

    def _range(self, group):
        if group['range'] is not None:
            return group['range']
        nums = sorted(group['articles'])
        if not nums:
            return 1, 0
        return nums[0], nums[-1]

    def _article(self, current, arg):
        """(number, header lines, body lines) of article ``arg`` of the
        current group, or None."""
        if current is None:
            return None
        with self._lock:
            group = self.groups.get(current)
            if group is None:
                return None
            try:
                num = int(arg)
            except ValueError:
                return None
            article = group['articles'].get(num)
        if article is None:
            return None
        lines = article.split(b'\n')
        if lines and lines[-1] == b'':
            del lines[-1]
        try:
            blank = lines.index(b'')
        except ValueError:
            return num, lines, []
        return num, lines[:blank], lines[blank + 1:]

    def _dialog(self, conn, rfile):
        current = None
        self._reply(conn, *self.welcome)
        while True:
            line = rfile.readline()
            if not line:
                return
            line = line.rstrip(b'\r\n').decode('latin-1')
            with self._lock:
                self.commands.append(line)
            parts = line.split(None, 1)
            verb = parts[0].upper() if parts else ''
            arg = parts[1] if len(parts) > 1 else ''
            if verb == 'MODE':
                self._reply(conn, 200, 'reader mode, posting ok')
            elif verb == 'AUTHINFO':
                if arg.upper().startswith('USER'):
                    self._reply(conn, 381, 'password required')
                else:
                    self._reply(conn, 281, 'authentication accepted')
            elif verb == 'GROUP':
                with self._lock:
                    group = self.groups.get(arg)
                    if group is not None:
                        first, last = self._range(group)
                        count = len(group['articles'])
                if group is None:
                    self._reply(conn, 411, 'no such group')
                else:
                    current = arg
                    self._reply(conn, 211, '%d %d %d %s' % (
                        count, first, last, arg))
            elif verb in ('HEAD', 'BODY', 'ARTICLE'):
                found = self._article(current, arg)
                if verb == 'HEAD' and self.drop_at is not None and \
                        found is not None and found[0] == self.drop_at:
                    return
                if found is None:
                    self._reply(conn, 423, 'no such article number')
                    continue
                num, head, body = found
                msgid = '<%d@nntpsink.invalid>' % num
                if verb == 'HEAD':
                    self._reply(conn, 221, '%d %s' % (num, msgid), head)
                elif verb == 'BODY':
                    self._reply(conn, 222, '%d %s' % (num, msgid), body)
                else:
                    self._reply(conn, 220, '%d %s' % (num, msgid),
                                head + [b''] + body)
            elif verb == 'POST':
                self._reply(conn, *self.post_start)
                if self.post_start[0] != 340:
                    continue
                lines = []
                while True:
                    data = rfile.readline()
                    if not data:
                        return
                    data = data.rstrip(b'\r\n')
                    if data == b'.':
                        break
                    if data.startswith(b'.'):
                        data = data[1:]
                    lines.append(data)
                # Only an accepted article counts as posted.
                if self.post_reply[0] == 240:
                    with self._lock:
                        self.posted.append(b'\n'.join(lines) + b'\n')
                self._reply(conn, *self.post_reply)
            elif verb == 'QUIT':
                self._reply(conn, 205, 'bye')
                return
            else:
                self._reply(conn, 500, 'command not recognized')
