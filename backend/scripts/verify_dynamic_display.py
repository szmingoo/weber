"""Normal dynamic changes, scoped anomaly admission and incomplete-model handling."""
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.dynamic_regions import dynamic_policy, dynamic_scope, merge_dynamic_checks, render_dynamic_review


def region(identifier="avatar", *, image=True):
    content = ["image" if image else "text"]
    return {"node_id": identifier, "name": identifier, "selector": "#" + identifier, "content": content, "rules": [".avatar" if image else ".session-id"],
            "review_policy": dynamic_policy({}, {"dynamic": [".avatar" if image else ".session-id"]}, content),
            "design_region": {"x": 0, "y": 0, "width": 10, "height": 10}, "actual_region": {"x": 0, "y": 0, "width": 10, "height": 10}}


def report(regions, checks):
    return {"dynamic_review_scope": dynamic_scope(regions), "dynamic_checks": checks}


class DynamicDisplayChecks(unittest.TestCase):
    def test_normal_value_changes_are_not_findings(self):
        items = [region(), region("session", image=False)]
        review, issues = merge_dynamic_checks(items, report(items, [{"node_id": item["node_id"], "verdict": "normal", "problem_type": "none", "reason": "头像/会话内容正常变化，显示完整"} for item in items]))
        self.assertEqual(review["status"], "completed"); self.assertEqual(review["reviewed"], 2); self.assertEqual(issues, [])

    def test_display_anomaly_is_a_separate_reviewable_issue(self):
        items = [region()]
        review, issues = merge_dynamic_checks(items, report(items, [{"node_id": "avatar", "verdict": "issue", "problem_type": "distortion", "reason": "头像明显横向拉伸"}]))
        self.assertEqual(review["reviewed"], 1)
        self.assertEqual(issues[0]["dynamic_anomaly"], "distortion"); self.assertTrue(issues[0]["requires_review"])

    def test_format_has_explicit_or_recognizable_design_basis(self):
        item = region("clock", image=False)
        item["review_policy"] = dynamic_policy({"characters": "2026-11-25 12:34:56"}, {"tag": "time"}, ["text"])
        self.assertIn("format", item["review_policy"]["check_types"])
        review, issues = merge_dynamic_checks([item], report([item], [{"node_id": "clock", "verdict": "issue", "problem_type": "format", "reason": "日期格式与设计格式不一致"}]))
        self.assertEqual(len(issues), 1)
        explicit = dynamic_policy({}, {"dynamic_format": "HH:mm:ss"}, ["text"])
        self.assertEqual(explicit["expected_format"], "HH:mm:ss")

    def test_no_invented_format_or_image_rules_for_text(self):
        items = [region("session", image=False)]
        for problem in ("format", "broken_image", "distortion"):
            review, issues = merge_dynamic_checks(items, report(items, [{"node_id": "session", "verdict": "issue", "problem_type": problem, "reason": "不应接纳的规则"}]))
            self.assertEqual(review["status"], "partial"); self.assertEqual(review["reviewed"], 0); self.assertEqual(issues, [])

    def test_missing_uncertain_duplicate_and_foreign_ids_never_pass(self):
        items = [region()]
        check = {"node_id": "avatar", "verdict": "issue", "problem_type": "broken_image", "reason": "无法完整识别"}
        for checks in ([], [check, check], [{**check, "node_id": "foreign"}], [{**check, "verdict": "uncertain"}]):
            review, issues = merge_dynamic_checks(items, report(items, checks))
            self.assertEqual(review["reviewed"], 0); self.assertEqual(review["status"], "partial"); self.assertEqual(issues, [])

    def test_calibration_or_rule_change_invalidates_old_vision(self):
        items = [region()]
        visual = report(items, [{"node_id": "avatar", "verdict": "normal", "problem_type": "none", "reason": "显示正常"}])
        for field, value in (("selector", "#new"), ("actual_region", {"x": 10, "y": 10, "width": 10, "height": 10})):
            changed = copy.deepcopy(items); changed[0][field] = value
            review, _ = merge_dynamic_checks(changed, visual)
            self.assertEqual(review["reviewed"], 0); self.assertIn("已变化", review["checks"][0]["reason"])
        changed = copy.deepcopy(items); changed[0]["review_policy"]["allowed_changes"] = "规则已更新"
        self.assertEqual(merge_dynamic_checks(changed, visual)[0]["reviewed"], 0)

    def test_uncovered_regions_stay_pending(self):
        items = [region(str(index)) for index in range(21)]
        checks = [{"node_id": str(index), "verdict": "normal", "problem_type": "none", "reason": "显示正常"} for index in range(20)]
        review, _ = merge_dynamic_checks(items, report(items[:20], checks))
        self.assertEqual(review["total"], 21); self.assertEqual(review["reviewed"], 20)
        self.assertEqual(review["status"], "partial"); self.assertEqual(review["checks"][-1]["verdict"], "uncertain")

    def test_not_run_and_offline_report_escapes_model_content(self):
        items = [region('<script>alert(1)</script>')]
        review, _ = merge_dynamic_checks(items)
        self.assertEqual(review["status"], "not_run")
        html = render_dynamic_review({"dynamic_review": review})
        self.assertNotIn('<script>', html); self.assertIn('&lt;script&gt;', html); self.assertIn('待核验', html)


if __name__ == "__main__": unittest.main(verbosity=2)
