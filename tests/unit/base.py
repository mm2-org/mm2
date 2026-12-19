"""Base class of the in-process tests of Mailman's modules."""
from __future__ import print_function

import os
import sys
import unittest

from mmtest import env



class UnitTestCase(unittest.TestCase):
    """A test case that imports Mailman and starts from a clean var/.

    Mailman's own path set-up (bin/paths.py) is applied once, so modules
    are found as by the real scripts: pythonlib/ comes first on sys.path,
    and the email package is the system one unless pythonlib/ provides
    one.
    Lists made with make_list() are unlocked again in tearDown.
    """

    @classmethod
    def setUpClass(cls):
        bindir = env.bin_path('')
        if bindir not in sys.path:
            sys.path.insert(0, bindir)
        import paths                                   # noqa: F401

    def setUp(self):
        env.reset_var()
        self._lists = []
        self._saved_environ = {}
        self._saved_attrs = []

    def tearDown(self):
        for mlist in self._lists:
            try:
                if mlist.Locked():
                    mlist.Unlock()
            except Exception:
                pass
        for obj, name, value in reversed(self._saved_attrs):
            setattr(obj, name, value)
        for key, value in self._saved_environ.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def make_list(self, name='u', owner='owner@example.com', password='pw'):
        """Create, save and return a locked MailList."""
        from Mailman import MailList
        mlist = MailList.MailList()
        # Registered first, so that tearDown also unlocks a list whose
        # Create() or Save() failed after the lock was taken.
        self._lists.append(mlist)
        mlist.Create(name, owner, password)
        mlist.Save()
        return mlist

    def reopen_list(self, mlist):
        """Unlock mlist and return a freshly loaded, locked instance.

        An instance that Create() made has no list name when its
        transient state is initialised, so state kept under the list
        directory (the pending database) is looked up relative to the
        current directory.  Tests of such state use a loaded instance.
        """
        from Mailman import MailList
        name = mlist.internal_name()
        mlist.Unlock()
        again = MailList.MailList(name)
        self._lists.append(again)
        return again

    def setenv(self, key, value):
        """Set an environment variable until tearDown."""
        if key not in self._saved_environ:
            self._saved_environ[key] = os.environ.get(key)
        os.environ[key] = value

    def patch(self, obj, name, value):
        """Set an attribute (such as a mm_cfg setting) until tearDown."""
        self._saved_attrs.append((obj, name, getattr(obj, name)))
        setattr(obj, name, value)
