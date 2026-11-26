import unittest

from mmtest.partition import partition, median



def load(bins, timings, default=1.0):
    known = sorted(timings.values())
    med = median(known) if known else default
    return [sum(timings.get(c, med) for c in b) for b in bins]



class PartitionTest(unittest.TestCase):
    def test_every_class_assigned_exactly_once(self):
        classes = ['c%02d' % i for i in range(23)]
        bins = partition(classes, 5, dict((c, i % 7 + 0.5)
                                          for i, c in enumerate(classes)))
        self.assertEqual(len(bins), 5)
        flat = [c for b in bins for c in b]
        self.assertEqual(sorted(flat), sorted(classes))

    def test_duplicates_collapse(self):
        bins = partition(['a', 'b', 'a'], 2, {})
        self.assertEqual(sorted(c for b in bins for c in b), ['a', 'b'])

    def test_lpt_balance(self):
        timings = {'a': 7, 'b': 6, 'c': 5, 'd': 4, 'e': 3, 'f': 2, 'g': 1}
        bins = partition(sorted(timings), 3, timings)
        loads = load(bins, timings)
        self.assertEqual(sorted(loads), [9, 9, 10])
        # LPT is within 4/3 of the optimum (28/3 here)
        self.assertLessEqual(max(loads), 28.0 / 3 * 4 / 3)

    def test_big_class_gets_own_worker(self):
        timings = {'big': 100, 's1': 1, 's2': 1, 's3': 1}
        bins = partition(sorted(timings), 2, timings)
        self.assertIn(['big'], bins)

    def test_unknown_classes_get_median(self):
        # median 4
        timings = {'a': 10, 'b': 2, 'c': 4}
        bins = partition(['a', 'b', 'c', 'x', 'y'], 2, timings)
        loads = load(bins, timings)
        # x and y count 4 each: a+b = 12, c+x+y = 12
        self.assertEqual(sorted(loads), [12, 12])
        self.assertEqual(sorted(sum(bins, [])), ['a', 'b', 'c', 'x', 'y'])

    def test_unknown_median_ignores_timings_of_other_classes(self):
        # 'zzz' is not requested, so its huge time must not skew the
        # median: b and c cost 3 like a, and the ties go by name.
        bins = partition(['a', 'b', 'c'], 2, {'a': 3, 'zzz': 1000})
        self.assertEqual(bins, [['a', 'c'], ['b']])

    def test_no_timings_defaults_to_one_second(self):
        bins = partition(['a', 'b', 'c', 'd'], 2, {})
        self.assertEqual([len(b) for b in bins], [2, 2])

    def test_deterministic(self):
        classes = ['m.C%d' % i for i in range(30)]
        timings = dict((c, (i * 7) % 5) for i, c in enumerate(classes))
        first = partition(classes, 4, timings)
        self.assertEqual(first, partition(list(reversed(classes)), 4,
                                          dict(timings)))
        self.assertEqual(first, partition(classes, 4, timings))

    def test_more_workers_than_classes(self):
        bins = partition(['a', 'b'], 4, {})
        self.assertEqual(len(bins), 4)
        self.assertEqual(sorted(sum(bins, [])), ['a', 'b'])

    def test_no_classes(self):
        self.assertEqual(partition([], 3, {}), [[], [], []])

    def test_median(self):
        self.assertEqual(median([3, 1, 2]), 2)
        self.assertEqual(median([4, 1, 2, 3]), 2.5)
        self.assertIsNone(median([]))
