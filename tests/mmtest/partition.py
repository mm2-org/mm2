"""Split test classes over parallel workers (pure function, no I/O)."""
from __future__ import division

DEFAULT_SECONDS = 1.0



def median(values):
    vals = sorted(values)
    if not vals:
        return None
    mid = len(vals) // 2
    if len(vals) % 2:
        return vals[mid]
    return (vals[mid - 1] + vals[mid]) / 2.0



def partition(classes, jobs, timings):
    """Return `jobs` lists of class ids, balanced by longest-processing-time.

    classes: iterable of class ids; timings: {class id: seconds} from a
    previous run.  A class without a timing is assumed to take the median of
    the known timings among `classes` (DEFAULT_SECONDS if there are none).
    Every class lands in exactly one list; ties are broken by class id and
    worker index, so equal inputs give equal output.  Each list is sorted.
    """
    classes = sorted(set(classes))
    known = [timings[c] for c in classes if c in timings]
    fallback = median(known)
    if fallback is None:
        fallback = DEFAULT_SECONDS
    cost = dict((c, timings.get(c, fallback)) for c in classes)
    order = sorted(classes, key=lambda c: (-cost[c], c))
    loads = [0.0] * jobs
    bins = [[] for _ in range(jobs)]
    for c in order:
        w = min(range(jobs), key=lambda i: (loads[i], i))
        bins[w].append(c)
        loads[w] += cost[c]
    return [sorted(b) for b in bins]
