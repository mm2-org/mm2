"""Test-process hooks, found through PYTHONPATH=$BUILD/site.

Must not import anything from Mailman.
"""
import os



def _install_dns_stub():
    import json
    import dns.resolver
    import dns.rdatatype

    class _Name(object):
        def __init__(self, text):
            self._text = text

        def to_text(self):
            return self._text

    class _TXT(object):
        def __init__(self, strings):
            self.strings = strings

    class _RRset(object):
        rdtype = dns.rdatatype.TXT

        def __init__(self, name, texts):
            self.name = _Name(name)
            self.items = [_TXT([t]) for t in texts]

        def to_text(self):
            return '\n'.join('%s IN TXT "%s"' % (self.name.to_text(), t)
                             for t in [i.strings[0] for i in self.items])

    class _Response(object):
        def __init__(self, rrset):
            self.answer = [rrset]

    class _Answer(object):
        def __init__(self, name, texts):
            self.rrset = _RRset(name, texts)
            self.response = _Response(self.rrset)

        def __iter__(self):
            return iter(self.rrset.items)

        def __len__(self):
            return len(self.rrset.items)

    class FakeResolver(object):
        def __init__(self, *args, **kw):
            self.timeout = None
            self.lifetime = None

        def query(self, name, rdtype=None, *args, **kw):
            name = str(name).rstrip('.').lower()
            path = os.environ.get('MMTEST_DNS_FILE')
            records = {}
            if path and os.path.exists(path):
                with open(path) as fp:
                    records = json.load(fp)
            if (rdtype == dns.rdatatype.TXT and name in records
                    and records[name]):
                return _Answer(name + '.',
                               [str(t) for t in records[name]])
            raise dns.resolver.NXDOMAIN()

    dns.resolver.Resolver = FakeResolver


if os.environ.get('MMTEST_PREFIX'):
    _install_dns_stub()
