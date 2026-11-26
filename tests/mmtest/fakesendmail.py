"""Stand-in for the sendmail program, used as SENDMAIL_CMD in the tests of
Handlers/Sendmail.py.

Usage: fakesendmail.py ARGS...  Appends one JSON line {"argv": ARGS,
"data": STDIN} (stdin decoded as Latin-1) to the file named by
MMTEST_SENDMAIL_LOG and exits with the status given in MMTEST_SENDMAIL_RC
(default 0).
"""
from __future__ import print_function

import io
import json
import os
import sys



def main():
    stdin = getattr(sys.stdin, 'buffer', sys.stdin)
    data = stdin.read().decode('latin-1')
    record = json.dumps({'argv': sys.argv[1:], 'data': data})
    with io.open(os.environ['MMTEST_SENDMAIL_LOG'], 'a',
                 encoding='utf-8') as fp:
        fp.write(u'%s\n' % record)
    sys.exit(int(os.environ.get('MMTEST_SENDMAIL_RC') or 0))


if __name__ == '__main__':
    main()
