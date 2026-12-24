import collections
import unittest

from pipeline.build_final_ontology import build_label_registry, norm_label


class FinalOntologyRegistryTests(unittest.TestCase):
    def test_norm_label_handles_width_case_and_space(self):
        self.assertEqual(norm_label(" ＡＩ  Agent "), "ai agent")
        self.assertEqual(norm_label("WorkBuddy"), "workbuddy")

    def test_reviewed_cluster_and_normalization_merge(self):
        counts = collections.Counter({"羽毛球": 3, "羽毛球赛": 1, "AI工具": 2, "ai工具": 1})
        reviewed = [{"canonical": "羽毛球", "members": ["羽毛球", "羽毛球赛"]}]
        entities, raw_to_id, raw_to_canonical, info = build_label_registry(
            counts, "topic", reviewed, skip_norm_keys={"react", "km"})
        self.assertEqual(raw_to_canonical["羽毛球赛"], "羽毛球")
        self.assertEqual(raw_to_canonical["ai工具"], "AI工具")
        self.assertEqual(raw_to_id["羽毛球"], raw_to_id["羽毛球赛"])
        self.assertEqual(info["reviewed_merge_groups"], 1)
        self.assertEqual(info["normalized_merge_groups"], 1)
        self.assertEqual(len(entities), 2)

    def test_case_collision_can_be_skipped(self):
        counts = collections.Counter({"ReAct": 2, "React": 1})
        entities, raw_to_id, _, _ = build_label_registry(
            counts, "topic", [], skip_norm_keys={"react"})
        self.assertNotEqual(raw_to_id["ReAct"], raw_to_id["React"])
        self.assertEqual(len(entities), 2)


if __name__ == "__main__":
    unittest.main()
