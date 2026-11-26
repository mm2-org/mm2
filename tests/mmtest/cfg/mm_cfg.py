# Test configuration, installed over the generated Mailman/mm_cfg.py.
from Defaults import *

import os
SMTPHOST = '127.0.0.1'
SMTPPORT = int(os.environ.get('MMTEST_SMTP_PORT', '9'))
DMARC_ORGANIZATIONAL_DOMAIN_DATA_URL = None
MTA = None
