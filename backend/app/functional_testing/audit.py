"""Recover malformed audit ID mappings without guessing or dropping cases."""
from app.functional_testing.ai import CaseAuditBatch


def audit_with_id_recovery(material, request):
    expected = [case["id"] for case in material["cases"]]
    checked = request(material)
    if len(checked.cases) == len(expected) and {item.case_id for item in checked.cases} == set(expected):
        return checked
    # Discard the ambiguous response in full; a returned body cannot safely be
    # assigned to an omitted ID by its position or similarity to another case.
    recovered = []
    for case in material["cases"]:
        single = request({**material, "cases": [case]})
        if len(single.cases) != 1 or single.cases[0].case_id != case["id"]:
            continue
        recovered.append(single.cases[0])
    if not recovered:
        return None
    return CaseAuditBatch(cases=recovered, questions=[])
