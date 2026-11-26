"""Callables for ``bin/withlist -l -r mmtest.wltools.<name> <list> ...``.

They run inside the withlist subprocess (which is where Mailman is
imported), never in the test process: Mailman is imported lazily inside
the functions.  They exist for per-member flags that no command line tool
can set.
"""
from __future__ import print_function

import time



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



def set_delivery_status(mlist, address, status):
    """Set the delivery status of a member: ``status`` is the name of a
    MemberAdaptor constant (ENABLED, BYUSER, BYADMIN, BYBOUNCE, UNKNOWN)."""
    from Mailman import MemberAdaptor
    mlist.setDeliveryStatus(address, getattr(MemberAdaptor, status))
    mlist.Save()



def age_bounce_info(mlist, address, days):
    """Move the date of the member's last bounce ``days`` days into the
    past, so that time based bounce handling can be tested without
    waiting."""
    info = mlist.getBounceInfo(address)
    info.date = time.localtime(time.time() - int(days) * 86400)[:3]
    mlist.setBounceInfo(address, info)
    mlist.Save()



def set_member_password(mlist, address, password):
    """Give a member a known password (add_members assigns random ones)."""
    mlist.setMemberPassword(address, password)
    mlist.Save()
