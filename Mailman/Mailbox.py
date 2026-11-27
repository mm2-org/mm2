# Copyright (C) 1998-2018 by the Free Software Foundation, Inc.
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program; if not, write to the Free Software
# Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA 02110-1301,
# USA.

"""Read and append to Unix mbox files.

Python 3's mailbox module no longer has the UnixMailbox and
PortableUnixMailbox readers that this module extended; its mbox class
locks, indexes and rewrites the file, and finds messages by another rule.
Mailbox reads a file exactly as Python 2's PortableUnixMailbox did.
"""

import io
import sys

from email.errors import MessageParseError

from Mailman import mm_cfg
from Mailman.Message import Generator
from Mailman.Message import message_from_binary_file



def _safeparser(fp):
    try:
        return message_from_binary_file(fp)
    except MessageParseError:
        # Don't return None since that will stop a mailbox iterator
        return ''



class Mailbox:
    """A Unix mbox file, opened in binary mode.

    A message starts at every line that starts with b'From ', as with
    PortableUnixMailbox.  The factory gets a binary file holding the
    message from its From_ line on.  next() returns None at the end.
    """

    def __init__(self, fp, factory=_safeparser):
        # A text file shows itself by its class, by an encoding (as the
        # wrappers of tempfile and codecs do) or by a mode without 'b'.
        mode = getattr(fp, 'mode', 'b')
        if (isinstance(fp, io.TextIOBase)
                or getattr(fp, 'encoding', None) is not None
                or (isinstance(mode, str) and 'b' not in mode)):
            raise TypeError('Mailbox requires a file opened in binary '
                            'mode, not %s' % type(fp).__name__)
        self.fp = fp
        self.seekp = 0
        self.factory = factory

    def __iter__(self):
        return iter(self.next, None)

    def __next__(self):
        msg = self.next()
        if msg is None:
            raise StopIteration
        return msg

    def next(self):
        """Return the next message of the mailbox; None at its end."""
        fp = self.fp
        fp.seek(self.seekp)
        # Find the first From_ line.
        while True:
            start = fp.tell()
            line = fp.readline()
            if not line:
                self.seekp = fp.tell()
                return None
            if line.startswith(b'From '):
                break
        # The message ends before the next From_ line.
        while True:
            stop = fp.tell()
            line = fp.readline()
            if not line or line.startswith(b'From '):
                break
        self.seekp = stop
        fp.seek(start)
        return self.factory(io.BytesIO(fp.read(stop - start)))

    # msg should be an email.message.Message or a subclass.
    def AppendMessage(self, msg):
        # Check the last byte of the file and write a newline if it isn't
        # a newline (but not at the beginning of an empty file).
        fp = self.fp
        end = fp.seek(0, 2)
        if end > 0:
            fp.seek(end - 1)
            if fp.read(1) != b'\n':
                fp.seek(0, 2)
                fp.write(b'\n')
        # Seek to the end of the mailbox
        fp.seek(0, 2)
        # Create a Generator instance to write the message to the file
        s = io.StringIO()
        g = Generator(s)
        g.flatten(msg, unixfrom=True)
        # Add one more trailing newline for separation with the next message
        # to be appended to the mbox.
        fp.write(s.getvalue().encode('ascii', 'surrogateescape') + b'\n')



# This stuff is used by pipermail.py:processUnixMailbox().  It provides an
# opportunity for the built-in archiver to scrub archived messages of nasty
# things like attachments and such...
def _archfactory(mailbox):
    # The factory gets a file object, but it also needs to have a MailList
    # object, so the clearest <wink> way to do this is to build a factory
    # function that has a reference to the mailbox object, which in turn holds
    # a reference to the mailing list.  Nested scopes would help here, BTW,
    # but we can't rely on them being around (e.g. Python 2.0).
    def scrubber(fp, mailbox=mailbox):
        msg = _safeparser(fp)
        if msg == '':
            return msg
        return mailbox.scrub(msg)
    return scrubber


class ArchiverMailbox(Mailbox):
    # This is a derived class which is instantiated with a reference to the
    # MailList object.  It is build such that the factory calls back into its
    # scrub() method, giving the scrubber module a chance to do its thing
    # before the message is archived.
    def __init__(self, fp, mlist):
        if mm_cfg.ARCHIVE_SCRUBBER:
            __import__(mm_cfg.ARCHIVE_SCRUBBER)
            self._scrubber = sys.modules[mm_cfg.ARCHIVE_SCRUBBER].process
        else:
            self._scrubber = None
        self._mlist = mlist
        Mailbox.__init__(self, fp, _archfactory(self))

    def scrub(self, msg):
        if self._scrubber:
            return self._scrubber(self._mlist, msg)
        else:
            return msg

    def skipping(self, flag):
        """ This method allows the archiver to skip over messages without
        scrubbing attachments into the attachments directory."""
        if flag:
            self.factory = _safeparser
        else:
            self.factory = _archfactory(self)
