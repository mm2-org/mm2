"""Tiny HTML to text converter used as HTML_TO_PLAIN_TEXT_COMMAND in tests,
so that they do not need lynx.  Usage: html2text.py FILE; prints text to
stdout."""
from __future__ import print_function

import re
import sys



def main():
    with open(sys.argv[1], 'rb') as f:
        data = f.read().decode('utf-8', 'replace')
    text = re.sub(r'<[^>]*>', '', data)
    sys.stdout.write(('CONVERTED: ' + text.strip() + '\n').encode('utf-8')
                     if sys.version_info[0] == 2 else
                     'CONVERTED: ' + text.strip() + '\n')


if __name__ == '__main__':
    main()
