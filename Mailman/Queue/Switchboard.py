# Copyright (C) 2001-2018 by the Free Software Foundation, Inc.
# Copyright (C) 2026 The mm2 developers.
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

"""Reading and writing message objects and message metadata.
"""

# enqueue() and dequeue() are not symmetric.  enqueue() takes a Message
# object.  dequeue() returns a email.Message object tree.
#
# Message metadata is represented internally as a Python dictionary.  Keys and
# values must be strings.  When written to a queue directory, the metadata is
# written into an externally represented format, as defined here.  Because
# components of the Mailman system may be written in something other than
# Python, the external interchange format should be chosen based on what those
# other components can read and write.
#
# Most efficient, and recommended if everything is Python, is Python marshal
# format.  Also supported by default is Berkeley db format (using the default
# bsddb module compiled into your Python executable -- usually Berkeley db
# 2), and rfc822 style plain text.  You can write your own if you have other
# needs.

from __future__ import annotations

import os
import time
import errno
from typing import TYPE_CHECKING, Any

from Mailman import mm_cfg
from Mailman import Storage
from Mailman import Utils
from Mailman.Logging.Syslog import syslog
from Mailman.Utils import sha_new

if TYPE_CHECKING:
    from Mailman.Message import Message

# 20 bytes of all bits set, maximum sha.digest() value
shamax = 0xffffffffffffffffffffffffffffffffffffffff

# This flag causes messages to be written as pickles (when True) or text files
# (when False).  Pickles are more efficient because the message doesn't need
# to be re-parsed every time it's unqueued, but pickles are not human readable.
SAVE_MSGS_AS_PICKLES = True
# Small increment to add to time in case two entries have the same time.  This
# prevents skipping one of two entries with the same time until the next pass.
DELTA = .0001
# We count the number of times a file has been moved to .bak and recovered.
# In order to prevent loops and a message flood, when the count reaches this
# value, we move the file to the shunt queue as a .psv.
MAX_BAK_COUNT = 3



class Switchboard:
    def __init__(self, whichq: str, slice: int | None = None,
                 numslices: int = 1, recover: bool = False) -> None:
        self.__whichq = whichq
        # Create the directory if it doesn't yet exist.
        # FIXME
        omask = os.umask(0)                       # rwxrws---
        try:
            try:
                os.mkdir(self.__whichq, 0o770)
            except OSError as e:
                if e.errno != errno.EEXIST: raise
        finally:
            os.umask(omask)
        # Fast track for no slices
        self.__lower: int | None = None
        self.__upper: int | None = None
        # BAW: test performance and end-cases of this algorithm
        if numslices != 1:
            assert slice is not None
            self.__lower = ((shamax+1) * slice) // numslices
            self.__upper = (((shamax+1) * (slice+1)) // numslices) - 1
        if recover:
            self.recover_backup_files()

    def whichq(self) -> str:
        return self.__whichq

    def enqueue(self, _msg: bytes | str | Message,
                _metadata: dict[str, Any] = {}, **_kws: Any) -> str:
        data = _metadata.copy()
        data.update(_kws)
        if isinstance(_msg, str):
            # Text as the mail scripts read it: the bytes that were not
            # UTF-8 are surrogate escapes.
            _msg = _msg.encode('utf-8', 'surrogateescape')
        elif not isinstance(_msg, bytes) and (
                data.get('_plaintext') or not SAVE_MSGS_AS_PICKLES):
            _msg = _msg.as_stored_bytes()
        return self._enqueue(Storage.dumps(_msg), isinstance(_msg, bytes),
                             data)

    def enqueue_stored(self, path: str, _metadata: dict[str, Any] = {},
                       **_kws: Any) -> str:
        """Enqueue the stored message (the first pickle) of the entry in
        path as is, with new metadata.  Return the name of the new entry.
        """
        fp = open(path, 'rb')
        try:
            stored = Storage.load_pickle(fp)
            end = fp.tell()
            fp.seek(0)
            msgsave = fp.read(end)
        finally:
            fp.close()
        data = _metadata.copy()
        data.update(_kws)
        return self._enqueue(msgsave, isinstance(stored, bytes), data)

    def _enqueue(self, msgsave: bytes, parsemsg: bool,
                 data: dict[str, Any]) -> str:
        # Calculate the SHA hexdigest of the message to get a unique base
        # filename.  We're also going to use the digest as a hash into the set
        # of parallel qrunner processes.
        listname = data.get('listname', '--nolist--')
        # Get some data for the input to the sha hash
        now = time.time()
        hashfood = (msgsave + listname.encode('ascii', 'surrogateescape') +
                    repr(now).encode('ascii'))
        # Encode the current time into the file name for FIFO sorting in
        # files().  The file name consists of two parts separated by a `+':
        # the received time for this message (i.e. when it first showed up on
        # this system) and the sha hex digest.
        #rcvtime = data.setdefault('received_time', now)
        rcvtime = data.setdefault('received_time', now)
        filebase = repr(rcvtime) + '+' + sha_new(hashfood).hexdigest()
        filename = os.path.join(self.__whichq, filebase + '.pck')
        tmpfile = filename + '.tmp'
        # Always add the metadata schema version number
        data['version'] = mm_cfg.QFILE_SCHEMA_VERSION
        # Filter out volatile entries
        for k in list(data.keys()):
            if k.startswith('_'):
                del data[k]
        # We have to tell the dequeue() method whether to parse the message
        # object or not.
        data['_parsemsg'] = parsemsg
        # Pickled before the file is made: a value that cannot be stored
        # raises here.
        datasave = Storage.dumps(data)
        # Write to the pickle file the message object and metadata.
        omask = os.umask(0o07)                     # -rw-rw----
        try:
            fp = open(tmpfile, 'wb')
            try:
                fp.write(msgsave)
                fp.write(datasave)
                fp.flush()
                os.fsync(fp.fileno())
            finally:
                fp.close()
        finally:
            os.umask(omask)
        os.rename(tmpfile, filename)
        return filebase

    def dequeue(self, filebase: str) -> tuple[Message, dict[str, Any]]:
        # Calculate the filename from the given filebase.
        filename = os.path.join(self.__whichq, filebase + '.pck')
        backfile = os.path.join(self.__whichq, filebase + '.bak')
        # Read the message object and metadata.
        fp = open(filename, 'rb')
        # Move the file to the backup file name for processing.  If this
        # process crashes uncleanly the .bak file will be used to re-instate
        # the .pck file in order to try again.  An entry that cannot be
        # read raises Storage.CorruptDataError and stays as the .bak file,
        # which the runner preserves.
        os.rename(filename, backfile)
        try:
            msg, data = Storage.load_queue_entry(fp)
        finally:
            fp.close()
        return msg, data

    def finish(self, filebase: str, preserve: bool = False) -> None:
        bakfile = os.path.join(self.__whichq, filebase + '.bak')
        try:
            if preserve:
                psvfile = os.path.join(mm_cfg.BADQUEUE_DIR, filebase + '.psv')
                # Create the directory if it doesn't yet exist.
                # Copied from __init__.
                omask = os.umask(0)                       # rwxrws---
                try:
                    try:
                        os.mkdir(mm_cfg.BADQUEUE_DIR, 0o770)
                    except OSError as e:
                        if e.errno != errno.EEXIST: raise
                finally:
                    os.umask(omask)
                os.rename(bakfile, psvfile)
            else:
                os.unlink(bakfile)
        except EnvironmentError as e:
            syslog('error', 'Failed to unlink/preserve backup file: %s\n%s',
                   bakfile, e)

    def files(self, extension: str = '.pck') -> list[str]:
        times: dict[float, str] = {}
        lower = self.__lower
        upper = self.__upper
        for f in os.listdir(self.__whichq):
            # By ignoring anything that doesn't end in .pck, we ignore
            # tempfiles and avoid a race condition.
            filebase, ext = os.path.splitext(f)
            if ext != extension:
                continue
            when, digest = filebase.split('+')
            # Throw out any files which don't match our bitrange.  BAW: test
            # performance and end-cases of this algorithm.  MAS: both
            # comparisons need to be <= to get complete range.
            if lower is None or (upper is not None and
                                 lower <= int(digest, 16) <= upper):
                key = float(when)
                while key in times:
                    key += DELTA
                times[key] = filebase
        # FIFO sort
        keys = sorted(times.keys())
        return [times[k] for k in keys]

    def recover_backup_files(self) -> None:
        # Move all .bak files in our slice to .pck.  It's impossible for both
        # to exist at the same time, so the move is enough to ensure that our
        # normal dequeuing process will handle them.  We keep count in
        # _bak_count in the metadata of the number of times we recover this
        # file.  When the count reaches MAX_BAK_COUNT, we move the .bak file
        # to a .psv file in the shunt queue.
        for filebase in self.files('.bak'):
            src = os.path.join(self.__whichq, filebase + '.bak')
            dst = os.path.join(self.__whichq, filebase + '.pck')
            fp = open(src, 'rb+')
            try:
                try:
                    # The message stays as it was written, also that of
                    # an entry of Python 2.
                    Storage.load_pickle(fp)
                    data_pos = fp.tell()
                    data = Storage.queue_metadata_from_raw(
                        Storage.load_pickle(fp))
                    data['_bak_count'] = data.setdefault('_bak_count', 0) + 1
                    datasave = Storage.dumps(data)
                except Exception as s:
                    # If unpickling throws any exception, just log and
                    # preserve this entry
                    syslog('error', 'Unpickling .bak exception: %s\n'
                           + 'preserving file: %s', s, filebase)
                    self.finish(filebase, preserve=True)
                else:
                    fp.seek(data_pos)
                    fp.write(datasave)
                    fp.truncate()
                    fp.flush()
                    os.fsync(fp.fileno())
                    if data['_bak_count'] >= MAX_BAK_COUNT:
                        syslog('error',
                               '.bak file max count, preserving file: %s',
                               filebase)
                        self.finish(filebase, preserve=True)
                    else:
                        os.rename(src, dst)
            finally:
                fp.close()
