"""Stand-in for postalias/postmap, used as POSTFIX_ALIAS_CMD and
POSTFIX_MAP_CMD in tests, so that they do not need Postfix.

Usage: fakepostfix.py NAME FILE.  Appends "NAME FILE" to the file named by
MMTEST_POSTFIX_LOG, writes a copy of FILE as FILE.db with mode 0600 (so
that the caller's mode fixing shows), and exits with the status given in
MMTEST_POSTFIX_RC (default 0).
"""
from __future__ import print_function

import io
import os
import shutil
import sys



def main():
    name, path = sys.argv[1:3]
    with io.open(os.environ['MMTEST_POSTFIX_LOG'], 'a',
                 encoding='utf-8') as fp:
        fp.write(u'%s %s\n' % (name, path))
    rc = int(os.environ.get('MMTEST_POSTFIX_RC') or 0)
    if rc == 0:
        shutil.copyfile(path, path + '.db')
        os.chmod(path + '.db', 0o600)
    sys.exit(rc)


if __name__ == '__main__':
    main()
