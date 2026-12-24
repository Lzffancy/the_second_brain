import unittest

from pipeline.build_audit_sample import _quotas
from pipeline.eval_baseline import _pct, _source_family
from pipeline.report_audit import wilson


class EvaluationHelperTests(unittest.TestCase):
    def test_source_family(self):
        self.assertEqual(_source_family("wechat:1"), "wechat")
        self.assertEqual(_source_family("brain:webchat.gemini:x#0"), "brain")
        self.assertEqual(_source_family("file:x#0:abc"), "file/note")
        self.assertEqual(_source_family("other"), "other")

    def test_pct_handles_zero_denominator(self):
        self.assertEqual(_pct(3, 6), 50.0)
        self.assertIsNone(_pct(0, 0))

    def test_quotas_sum_and_keep_large_groups(self):
        q = _quotas({"a": 600, "b": 300, "c": 100}, 10)
        self.assertEqual(sum(q.values()), 10)
        self.assertGreaterEqual(q["a"], q["b"])
        self.assertGreaterEqual(q["b"], q["c"])

    def test_wilson_bounds(self):
        lo, hi = wilson(41, 60)
        self.assertTrue(0 <= lo < hi <= 100)
        self.assertAlmostEqual(lo, 55.8, places=1)
        self.assertAlmostEqual(hi, 78.7, places=1)


if __name__ == "__main__":
    unittest.main()
