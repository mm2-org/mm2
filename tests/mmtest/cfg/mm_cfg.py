# Test configuration, installed over the generated Mailman/mm_cfg.py.
from Defaults import *

import os
SMTPHOST = '127.0.0.1'
SMTPPORT = int(os.environ.get('MMTEST_SMTP_PORT', '9'))
DMARC_ORGANIZATIONAL_DOMAIN_DATA_URL = None
MTA = None
# Per-test overrides of global settings, set through self.env.
if os.environ.get('MMTEST_HTML2TEXT'):
    HTML_TO_PLAIN_TEXT_COMMAND = os.environ['MMTEST_HTML2TEXT'] + \
        ' %(filename)s'
if os.environ.get('MMTEST_REMOVE_DKIM_HEADERS'):
    REMOVE_DKIM_HEADERS = int(os.environ['MMTEST_REMOVE_DKIM_HEADERS'])
# Seconds a pending confirmation lives (default: three days).
if os.environ.get('MMTEST_PENDING_REQUEST_LIFE'):
    PENDING_REQUEST_LIFE = int(os.environ['MMTEST_PENDING_REQUEST_LIFE'])
# Send VERP probes instead of disabling at the bounce threshold.
if os.environ.get('MMTEST_VERP_PROBES'):
    VERP_PROBES = int(os.environ['MMTEST_VERP_PROBES'])
# Archive date policy (0: keep the Date: header, 1: always use the arrival
# time, 2: arrival time only for dates far from now).
if os.environ.get('MMTEST_CLOBBER_DATE_POLICY'):
    ARCHIVER_CLOBBER_DATE_POLICY = int(
        os.environ['MMTEST_CLOBBER_DATE_POLICY'])
if os.environ.get('MMTEST_ARCHIVER_OBSCURES_EMAILADDRS'):
    ARCHIVER_OBSCURES_EMAILADDRS = int(
        os.environ['MMTEST_ARCHIVER_OBSCURES_EMAILADDRS'])
