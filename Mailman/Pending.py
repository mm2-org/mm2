# Copyright (C) 1998-2018 by the Free Software Foundation, Inc.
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

"""Track pending actions which require confirmation."""

from __future__ import annotations

import os
import time
import errno
import random
from typing import TYPE_CHECKING, Any

from Mailman import mm_cfg
from Mailman import Storage
from Mailman import UserDesc
from Mailman.Utils import sha_new

if TYPE_CHECKING:
    # The mixin reaches MailList attributes; see MailList.py.
    _MailListMixin = Any
else:
    _MailListMixin = object

# Types of pending records
SUBSCRIPTION = 'S'
UNSUBSCRIPTION = 'U'
CHANGE_OF_ADDRESS = 'C'
HELD_MESSAGE = 'H'
RE_ENABLE = 'E'
PROBE_BOUNCE = 'P'

_ALLKEYS = (SUBSCRIPTION, UNSUBSCRIPTION,
            CHANGE_OF_ADDRESS, HELD_MESSAGE,
            RE_ENABLE, PROBE_BOUNCE,
            )


_missing: list[Any] = []



class Pending(_MailListMixin):
    def InitTempVars(self) -> None:
        self.__pendfile = os.path.join(self.fullpath(), 'pending.pck')

    def _UpdatePending(self) -> None:
        # Write the database of an earlier release in today's format.
        # For the upgrade of the list, while the list still has the
        # data_version it was stored with: load_pending() reads the byte
        # strings of Python 2 by it.
        assert self.Locked()
        if os.path.exists(self.__pendfile):
            # Every record is kept: the conversion changes no content.
            self.__save(self.__load(), evict=False)

    def pend_new(self, op: str, *content: Any, **kws: Any) -> str:
        """Create a new entry in the pending database, returning cookie for it.
        """
        assert op in _ALLKEYS, 'op: %s' % op
        lifetime = kws.get('lifetime', mm_cfg.PENDING_REQUEST_LIFE)
        # We try the main loop several times. If we get a lock error somewhere
        # (for instance because someone broke the lock) we simply try again.
        assert self.Locked()
        # Load the database
        db = self.__load()
        # Calculate a unique cookie.  Algorithm vetted by the Timbot.  random
        # gives us 53 bits.  The time and the processor time used so far
        # basically help obscure the random number generator, as does the
        # hash calculation.  The integral parts of the time values are
        # discarded because they're the most predictable bits.
        while True:
            now = time.time()
            x = random.random() + now % 1.0 + time.process_time() % 1.0
            cookie = sha_new(repr(x)).hexdigest()
            # We'll never get a duplicate, but we'll be anal about checking
            # anyway.
            if cookie not in db:
                break
        # Store the content, plus the time in the future when this entry will
        # be evicted from the database, due to staleness.
        db[cookie] = (op,) + content
        evictions = db.setdefault('evictions', {})
        evictions[cookie] = now + lifetime
        self.__save(db)
        return cookie

    def __load(self) -> dict[str, Any]:
        # A file that cannot be read raises Storage.CorruptDataError.
        try:
            fp = open(self.__pendfile, 'rb')
        except IOError as e:
            if e.errno != errno.ENOENT: raise
            return {'evictions': {}}
        try:
            return Storage.load_pending(fp, self.preferred_language,
                                        data_version=self.data_version)
        finally:
            fp.close()

    def __save(self, db: dict[str, Any], evict: bool = True) -> None:
        evictions = db['evictions']
        now = time.time()
        for cookie, data in list(db.items()):
            if cookie in ('evictions', 'version') or not evict:
                continue
            timestamp = evictions[cookie]
            if now > timestamp:
                # The entry is stale, so remove it.
                del db[cookie]
                del evictions[cookie]
        # Clean out any bogus eviction entries.
        for cookie in list(evictions.keys()):
            if cookie not in db:
                del evictions[cookie]
        db['version'] = mm_cfg.PENDING_FILE_SCHEMA_VERSION
        # The message of a probe is stored as its text, which
        # Storage.load_pending() parses.
        stored = dict(db)
        for cookie, data in db.items():
            if (type(data) is tuple and data[:1] == (PROBE_BOUNCE,)
                    and len(data) > 2):
                stored[cookie] = (data[:2] + (data[2].as_stored_bytes(),)
                                  + data[3:])
        # Serialised before the temporary file is opened, so that a record
        # that cannot be stored (TypeError, or AttributeError for a probe
        # without a message) leaves the database alone.
        pickled = Storage.dumps(stored)
        tmpfile = '%s.tmp.%d.%d' % (self.__pendfile, os.getpid(), now)
        omask = os.umask(0o07)
        try:
            fp = open(tmpfile, 'wb')
            try:
                fp.write(pickled)
                fp.flush()
                os.fsync(fp.fileno())
            finally:
                fp.close()
            os.rename(tmpfile, self.__pendfile)
        finally:
            os.umask(omask)

    def pend_confirm(self, cookie: str,
                     expunge: bool = True) -> tuple[Any, ...] | None:
        """Return data for cookie, or None if not found.

        If optional expunge is True (the default), the record is also removed
        from the database.
        """
        db = self.__load()
        # If we're not expunging, the database is read-only.
        if not expunge:
            return db.get(cookie)
        # Since we're going to modify the database, we must make sure the list
        # is locked, since it's the list lock that protects pending.pck.
        assert self.Locked()
        content = db.get(cookie, _missing)
        if content is _missing:
            return None
        # Do the expunge
        del db[cookie]
        del db['evictions'][cookie]
        self.__save(db)
        return content

    def pend_repend(self, cookie: str, data: tuple[Any, ...],
                    lifetime: int = mm_cfg.PENDING_REQUEST_LIFE) -> None:
        assert self.Locked()
        # Anything else would be written, and then no load could read the
        # database.
        assert type(data) is tuple, 'data: %s' % type(data).__name__
        db = self.__load()
        db[cookie] = data
        db['evictions'][cookie] = time.time() + lifetime
        self.__save(db)



def _update(olddb: dict[Any, Any]) -> dict[str, Any]:
    db: dict[str, Any] = {}
    # We don't need this entry anymore
    if 'lastculltime' in olddb:
        del olddb['lastculltime']
    evictions = db.setdefault('evictions', {})
    for cookie, data in olddb.items():
        # The cookies used to be kept as a 6 digit integer.  We now keep the
        # cookies as a string (sha in our case, but it doesn't matter for
        # cookie matching).
        cookie = str(cookie)
        # The old format kept the content as a tuple and tacked the timestamp
        # on as the last element of the tuple.  We keep the timestamps
        # separate, but require the prepending of a record type indicator.  We
        # know that the only things that were kept in the old format were
        # subscription requests.  Also, the old request format didn't have the
        # subscription language.  Best we can do here is use the server
        # default.  We also need a fullname because confirmation processing
        # references all those UserDesc attributes.
        ud = UserDesc.UserDesc(address=data[0],
                               fullname='',
                               password=data[1],
                               digest=data[2],
                               lang=mm_cfg.DEFAULT_SERVER_LANGUAGE,
                               )
        db[cookie] = (SUBSCRIPTION, ud)
        # The old database format kept the timestamp as the time the request
        # was made.  The new format keeps it as the time the request should be
        # evicted.
        evictions[cookie] = data[-1] + mm_cfg.PENDING_REQUEST_LIFE
    return db
