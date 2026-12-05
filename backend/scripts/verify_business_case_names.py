"""Revision-label removal without changing business actions, case bodies or snapshots."""
import copy
import io
import sys
from pathlib import Path

from openpyxl import load_workbook
from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.functional_testing.ai import CaseBatch, Revision
from app.functional_testing.files import case_text, export_cases, output_case_name
from app.functional_testing.runner import restore_case_name, visible_case_name
from app.functional_testing.names import without_revision_label

BASE = dict(id="1", name="修订 - 增强问题相关性验证", origin="revised", precondition="已登录成功",
            steps=["查看每日推荐问题"], expected=["问题与用户健康状态相关"])
REVISION = dict(case_id="1", name=BASE["name"], steps=BASE["steps"], expected=BASE["expected"],
                reason="补充明确的判定结果", needs_confirmation=False)


def main():
    for name in ("修订 - 增强问题相关性验证", "（修订）增强问题相关性验证", "增强问题相关性验证【已修订】"):
        assert without_revision_label(name) == "增强问题相关性验证"
        assert Revision.model_validate({**REVISION,"name":name}).name == "增强问题相关性验证"
    for name in ("修订", "修订用例", "修订 - 修订用例"):
        try:
            Revision.model_validate({**REVISION,"name":name})
        except ValidationError:
            pass
        else:
            raise AssertionError("Accepted a revision marker as a business title")
    draft = {**{key:BASE[key] for key in ("name","steps","expected")}, "priority":"P1", "test_data":[], "defect_source_ids":[], "method":"场景法", "needs_confirmation":False}
    assert CaseBatch(cases=[draft]).cases[0].name == "增强问题相关性验证"
    business = {**BASE,"name":"修订合同内容后保存成功"}
    assert Revision.model_validate({**REVISION,"name":business["name"]}).name == business["name"]
    assert output_case_name(business,"合同编辑",revision_in_business=True) == business["name"]
    assert output_case_name(business,business["name"],revision_in_business=False) == business["name"]
    assert without_revision_label("文档修订审批") == "文档修订审批"
    assert without_revision_label("  3. 中文译文 - R-0099  ") == "  3. 中文译文 - R-0099  "

    assert visible_case_name("幂等验证 - R-0002") == "幂等验证"
    assert visible_case_name("R-0049") == ""
    assert visible_case_name("规则") == ""
    assert visible_case_name("规则 R-0062") == ""
    assert restore_case_name("规则", ["验证队列上限不足时拒绝入队"], ["任务保持在当前队列"]) == "验证队列上限不足时拒绝入队；任务保持在当前队列"
    assert output_case_name({**BASE, "name": "规则"}, "规则") == "查看每日推荐问题；问题与用户健康状态相关"
    assert output_case_name({**BASE, "name": "R-0049"}, "R-0049") == "查看每日推荐问题；问题与用户健康状态相关"
    cases = [BASE, {**BASE,"id":"2","name":"修订用例"}, {**BASE,"id":"3","name":"修订引导式提问每日推荐问题"}, {**BASE,"id":"4","name":"规则"}, {**BASE,"id":"5","name":"R-0049"}]
    originals = [{"id":"1","name":"推荐问题"}, {"id":"2","name":"R-0012"}, {"id":"3","name":"引导式提问 - 每日推荐问题"}, {"id":"4","name":"规则"}, {"id":"5","name":"R-0049"}]
    before = copy.deepcopy(cases)
    book = load_workbook(io.BytesIO(export_cases(cases,sources=[{"text":"根据健康数据展示每日推荐问题"}],original_cases=originals,sequential_ids=True)))
    rows = list(book["用例"].values)[1:]
    assert [row[0] for row in rows] == [1,2,3,4,5]
    assert [row[1] for row in rows] == ["增强问题相关性验证", "查看每日推荐问题；问题与用户健康状态相关", "引导式提问每日推荐问题", "查看每日推荐问题；问题与用户健康状态相关", "查看每日推荐问题；问题与用户健康状态相关"]
    assert all(row[2:] == (BASE["precondition"],case_text(BASE["steps"]),case_text(BASE["expected"])) for row in rows)
    assert cases == before
    book.close()
    print("PASS business titles without revision labels; real revision actions preserved; historical exports cleaned without body or snapshot changes")


if __name__ == "__main__":
    main()
