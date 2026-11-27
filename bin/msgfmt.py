#! /usr/bin/env python
# -*- coding: iso-8859-1 -*-
# Written by Martin v. Löwis <loewis@informatik.hu-berlin.de>
#
# Copyright (C) 2026 The mm2 developers.

"""Generate binary message catalog from textual translation description.

This program converts a textual Uniforum-style message catalog (.po file) into
a binary GNU catalog (.mo file).  This is essentially the same function as the
GNU msgfmt program, however, it is a simpler implementation.

Usage: msgfmt.py [OPTIONS] filename.po

Options:
    -o file
    --output-file=file
        Specify the output file to write to.  If omitted, output will go to a
        file named filename.mo (based off the input file name).

    -h
    --help
        Print this message and exit.

    -V
    --version
        Display version information and exit.
"""

from __future__ import print_function
from __future__ import annotations

import ast
import re
import sys
import os
import getopt
import struct
import array
from typing import Any, NoReturn

__version__ = "1.1"

MESSAGES: dict[bytes, bytes] = {}

# A backslash with the character it escapes, or a byte outside ASCII.
_TOKEN = re.compile(br'\\.|[\x80-\xff]')
# A string literal, or a comment, which may hold a quote.
_LITERAL = re.compile(br'''("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|#.*''')



def usage(code: int, msg: str | getopt.GetoptError = '') -> NoReturn:
    print(__doc__, file=sys.stderr)
    if msg:
        print(msg, file=sys.stderr)
    sys.exit(code)



def add(id: bytes, str: bytes, fuzzy: int) -> None:
    "Add a non-fuzzy translation to the dictionary."
    global MESSAGES
    if not fuzzy and str:
        MESSAGES[id] = str



def generate() -> bytes:
    "Return the generated output."
    global MESSAGES
    keys = list(MESSAGES.keys())
    # the keys are sorted in the .mo file
    keys.sort()
    offsets: list[Any] = []
    ids = strs = b''
    for id in keys:
        # For each string, we need size and file offset.  Each string is NUL
        # terminated; the NUL does not count into the size.
        offsets.append((len(ids), len(id), len(strs), len(MESSAGES[id])))
        ids += id + b'\0'
        strs += MESSAGES[id] + b'\0'
    # The header is 7 32-bit unsigned integers.  We don't use hash tables, so
    # the keys start right after the index tables.
    # translated string.
    keystart = 7*4+16*len(keys)
    # and the values start after the keys
    valuestart = keystart + len(ids)
    koffsets = []
    voffsets = []
    # The string table first has the list of keys, then the list of values.
    # Each entry has first the size of the string, then the file offset.
    for o1, l1, o2, l2 in offsets:
        koffsets += [l1, o1+keystart]
        voffsets += [l2, o2+valuestart]
    offsets = koffsets + voffsets
    output = struct.pack("Iiiiiii",
                         0x950412de,        # Magic
                         0,                 # Version
                         len(keys),         # # of entries
                         7*4,               # start of key index
                         7*4+len(keys)*8,   # start of value index
                         0, 0)              # size and offset of hash table
    output += array.array("i", offsets).tobytes()
    output += ids
    output += strs
    return output



def unquote(l: bytes) -> bytes:
    """Return the bytes of the quoted line l, read as a bytes literal, so
    that the charset of the file does not matter.
    """
    # Bytes outside ASCII are spelled as \xNN escapes.
    def spell(mo: re.Match[bytes]) -> bytes:
        tok = mo.group(0)
        if len(tok) == 2 and tok[1:] >= b'\x80':
            # a backslash before a byte outside ASCII: both stay
            return b'\\\\' + spell_byte(tok[1:])
        if len(tok) == 1:
            return spell_byte(tok)
        return tok
    def spell_byte(b: bytes) -> bytes:
        return ('\\x%02x' % b[0]).encode('ascii')
    l = _TOKEN.sub(spell, l)
    # Every one of the adjacent literals is a bytes literal.
    l = _LITERAL.sub(lambda mo: mo.group(0) if mo.group(1) is None
                     else b'b' + mo.group(1), l)
    return ast.literal_eval(l.decode('ascii'))



def make(filename: str, outfile: str | None) -> None:
    ID = 1
    STR = 2

    # Compute .mo name from .po name and arguments
    if filename.endswith('.po'):
        infile = filename
    else:
        infile = filename + '.po'
    if outfile is None:
        outfile = os.path.splitext(infile)[0] + '.mo'

    try:
        with open(infile, 'rb') as f:
            lines = f.readlines()
    except IOError as msg:
        print(msg, file=sys.stderr)
        sys.exit(1)
    
    section = None
    fuzzy = 0

    # Parse the catalog
    lno = 0
    for l in lines:
        lno += 1
        # If we get a comment line after a msgstr, this is a new entry
        if l[:1] == b'#' and section == STR:
            add(msgid, msgstr, fuzzy)
            section = None
            fuzzy = 0
        # Record a fuzzy mark
        if l[:2] == b'#,' and l.find(b'fuzzy'):
            fuzzy = 1
        # Skip comments
        if l[:1] == b'#':
            continue
        # Now we are in a msgid section, output previous section
        if l.startswith(b'msgid'):
            if section == STR:
                add(msgid, msgstr, fuzzy)
            section = ID
            l = l[5:]
            msgid = msgstr = b''
        # Now we are in a msgstr section
        elif l.startswith(b'msgstr'):
            section = STR
            l = l[6:]
        # Skip empty lines
        l = l.strip()
        if not l:
            continue
        # XXX: Does this always follow Python escape semantics?
        l = unquote(l)
        if section == ID:
            msgid += l
        elif section == STR:
            msgstr += l
        else:
            print('Syntax error on %s:%d' % (infile, lno),
                  'before:', file=sys.stderr)
            print(l.decode('latin-1'), file=sys.stderr)
            sys.exit(1)
    # Add last entry
    if section == STR:
        add(msgid, msgstr, fuzzy)

    # Compute output
    output = generate()

    try:
        open(outfile,"wb").write(output)
    except IOError as msg:
        print(msg, file=sys.stderr)
                      


def main() -> None:
    try:
        opts, args = getopt.getopt(sys.argv[1:], 'hVo:',
                                   ['help', 'version', 'output-file='])
    except getopt.error as msg:
        usage(1, msg)

    outfile = None
    # parse options
    for opt, arg in opts:
        if opt in ('-h', '--help'):
            usage(0)
        elif opt in ('-V', '--version'):
            print("msgfmt.py", __version__, file=sys.stderr)
            sys.exit(0)
        elif opt in ('-o', '--output-file'):
            outfile = arg
    # do it
    if not args:
        print('No input file given', file=sys.stderr)
        print("Try `msgfmt --help' for more information.", file=sys.stderr)
        return

    for filename in args:
        make(filename, outfile)


if __name__ == '__main__':
    main()
