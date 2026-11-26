"""Callables for ``bin/withlist -l -r mmtest.wltools.<name> <list> ...``.

They run inside the withlist subprocess (which is where Mailman is
imported), never in the test process: Mailman is imported lazily inside
the functions.  They exist for per-member flags that no command line tool
can set.
"""
from __future__ import print_function



def set_member_option(mlist, address, option, value):
    """Set member option ``option`` (a mm_cfg name such as 'Moderate',
    'AcknowledgePosts', 'DontReceiveOwnPosts') to ``value`` ('1' or '0')."""
    from Mailman import mm_cfg
    mlist.setMemberOption(address, getattr(mm_cfg, option), int(value))
    mlist.Save()



def set_member_topics(mlist, address, topics):
    """Set the member's topics of interest; ``topics`` is a comma separated
    string of topic names."""
    mlist.setMemberTopics(address, [t for t in topics.split(',') if t])
    mlist.Save()
