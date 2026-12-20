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
        # As in dnspython 2, the strings of a TXT record are bytes.
        def __init__(self, strings):
            self.strings = tuple(s.encode('utf-8') for s in strings)

    class _RRset(object):
        rdtype = dns.rdatatype.TXT

        # As in dnspython 2, the records are the keys of a dict, read by
        # iterating over the rrset.
        def __init__(self, name, texts):
            self.name = _Name(name)
            self.items = dict.fromkeys(_TXT([t]) for t in texts)

        def __iter__(self):
            return iter(self.items)

        def to_text(self):
            return '\n'.join('%s IN TXT "%s"' % (self.name.to_text(),
                                                 i.strings[0].decode('utf-8'))
                             for i in self.items)

    class _Response(object):
        def __init__(self, rrset):
            self.answer = [rrset]

    class _Answer(object):
        def __init__(self, name, texts):
            self.rrset = _RRset(name, texts)
            self.response = _Response(self.rrset)

        def __iter__(self):
            return iter(self.rrset)

        def __len__(self):
            return len(self.rrset.items)

    class FakeResolver(object):
        def __init__(self, *args, **kw):
            self.timeout = None
            self.lifetime = None

        def resolve(self, name, rdtype=None, *args, **kw):
            name = str(name).rstrip('.').lower()
            path = os.environ.get('MMTEST_DNS_FILE')
            records = {}
            if path and os.path.exists(path):
                with open(path, encoding='utf-8') as fp:
                    records = json.load(fp)
            if (rdtype == dns.rdatatype.TXT and name in records
                    and records[name]):
                return _Answer(name + '.',
                               [str(t) for t in records[name]])
            raise dns.resolver.NXDOMAIN()

    dns.resolver.Resolver = FakeResolver


if os.environ.get('MMTEST_PREFIX'):
    _install_dns_stub()



def _install_coverage():
    """Count executed lines of files under MMTEST_PREFIX (not pythonlib/).

    Each process writes MMTEST_COVERAGE_DIR/cov-<pid>-<hex>.pickle holding a
    dict (filename, lineno) -> count.
    """
    import atexit
    import binascii
    import pickle
    import sys
    import threading

    covdir = os.environ['MMTEST_COVERAGE_DIR']
    prefix = os.path.abspath(os.environ['MMTEST_PREFIX']) + os.sep
    skip = os.path.join(prefix, 'pythonlib') + os.sep
    # filename -> {lineno: count}, mutated in place
    per_file = {}
    # co_filename -> local tracer or None
    tracers = {}

    # Bound now: module globals are already None when teardown code runs.
    abspath = os.path.abspath

    def make_tracer(counts):
        def local(frame, event, arg):
            if event == 'line':
                n = frame.f_lineno
                counts[n] = counts.get(n, 0) + 1
            elif event == 'return' and frame.f_back is None:
                # The main script finished.  bin/withlist replaces
                # sys.exitfunc, which silently drops the atexit handler
                # below, so write the counts (and stop tracing before the
                # interpreter tears down) here as well.
                stop_and_dump()
            return local
        return local

    def global_trace(frame, event, arg):
        name = frame.f_code.co_filename
        try:
            return tracers[name]
        except KeyError:
            pass
        full = abspath(name)
        if (not name.startswith('<') and full.startswith(prefix) and
                not full.startswith(skip)):
            counts = per_file.setdefault(full, {})
            tracer = make_tracer(counts)
        else:
            tracer = None
        tracers[name] = tracer
        return tracer

    def stop_and_dump():
        # Interpreter teardown runs weakref callbacks after module globals
        # are cleared; stop tracing so they do not trip over that.
        sys.settrace(None)
        threading.settrace(None)
        dump()

    def dump():
        data = {}
        for fn, counts in per_file.items():
            for n, c in list(counts.items()):
                data[(fn, n)] = c
            counts.clear()
        if not data:
            return
        name = 'cov-%d-%s.pickle' % (
            os.getpid(), binascii.hexlify(os.urandom(4)).decode('ascii'))
        try:
            if not os.path.isdir(covdir):
                os.makedirs(covdir)
            tmp = os.path.join(covdir, name + '.tmp')
            with open(tmp, 'wb') as fp:
                pickle.dump(data, fp, 2)
            os.rename(tmp, os.path.join(covdir, name))
        except (OSError, IOError):
            pass

    real_fork = os.fork
    real_exit = os._exit

    def fork():
        pid = real_fork()
        if pid == 0:
            # The child must not report the parent's counts again.
            for counts in per_file.values():
                counts.clear()
        return pid

    def _exit(status):
        dump()
        real_exit(status)

    os.fork = fork
    os._exit = _exit
    atexit.register(stop_and_dump)
    threading.settrace(global_trace)
    sys.settrace(global_trace)


if os.environ.get('MMTEST_PREFIX') and os.environ.get('MMTEST_COVERAGE_DIR'):
    _install_coverage()



def _record_maxrss(path):
    """At exit, write the peak resident size of the process in KiB (as
    Linux gives ru_maxrss) to ``path``."""
    import atexit
    import resource

    def write():
        with open(path, 'w') as fp:
            fp.write('%d\n' % resource.getrusage(
                resource.RUSAGE_SELF).ru_maxrss)

    atexit.register(write)


if os.environ.get('MMTEST_MAXRSS_FILE'):
    _record_maxrss(os.environ['MMTEST_MAXRSS_FILE'])
