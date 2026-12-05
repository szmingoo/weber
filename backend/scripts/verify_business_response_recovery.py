"""Regress bounded format repair and final-case-only localization, offline."""
import copy
import json
import sys
from pathlib import Path
from unittest.mock import patch
import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.functional_testing.ai import METHODS, CaseBatch, CaseAuditBatch, CaseTraceBatch, CaseTranslation, Plan, ask_json
from app.functional_testing.language import contains_english_sentence
from app.functional_testing.design import DIMENSIONS
from app.requirement_review.ai import ReviewError

CONFIG = {'base_url': 'https://model.invalid/v1', 'model': 'qa-format-recovery'}
DESIGN = dict(priority='P1', test_data=[''], defect_source_ids=[])
CASE = {**DESIGN, 'name': '编号为空时拒绝提交', 'steps': ['清空编号并提交'], 'expected': ['拒绝提交且不创建申请'], 'method': '等价类划分法', 'needs_confirmation': False}
RULE = dict(id='submit', name='申请编号校验', source_ids=['f1'], trigger='提交申请', threshold='编号非空', expected='空编号拒绝提交', needs_confirmation=False)
PLAN = dict(summary='核对申请编号规则', rules=[RULE], dimension_checks=[dict(dimension=value, applicable=False, checks=[], reason='需求未涉及该维度') for value in DIMENSIONS],
    method_checks=[dict(method=name, applicable=name == '等价类划分法', reason='需求写明了编号格式' if name == '等价类划分法' else '需求未涉及该规则') for name in METHODS],
    scenarios=[dict(name='申请编号校验', focus=['空编号拒绝提交'], methods=['等价类划分法'], source_ids=['f1'], needs_confirmation=False, rule_ids=['submit'], flow_type='规则校验', flow=['填写编号', '提交申请'])], questions=[])


def run(schema, replies, material=None):
    calls = []
    client_type = httpx.Client
    def respond(request):
        calls.append(json.loads(request.content))
        if not replies:
            raise AssertionError('Unexpected extra model call')
        reply = replies.pop(0)
        content = reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)
        return httpx.Response(200, json={'choices':[{'finish_reason':'stop', 'message':{'content':content}}]})
    with patch('app.functional_testing.ai.httpx.Client', side_effect=lambda **kw: client_type(transport=httpx.MockTransport(respond), **kw)):
        value = ask_json(CONFIG, 'qa-only', schema, '按本次资料和结构返回中文结果', material or {})
    return value, calls


def main():
    batch = {'cases':[{**CASE, 'name':CASE['name'] + str(i)} for i in range(3)]}
    before = copy.deepcopy(batch)
    value, calls = run(CaseBatch, [batch])
    assert len(value.cases) == 3 and len(calls) == 1 and batch == before
    for old, new in zip(batch['cases'], value.cases):
        assert new.test_data == [] and new.steps == old['steps'] and new.expected == old['expected'] and new.name == old['name']
    assert CaseBatch(cases=[{**CASE, 'test_data':['', '  ', '编号为空', '编号=一二三']}]).cases[0].test_data == ['编号为空', '编号=一二三']
    audit_material = {'cases':[{'id':'TC-0001','method':CASE['method']}]}
    audit, _ = run(CaseAuditBatch, [{'cases':[{**CASE, 'case_id':'TC-0001'}], 'questions':[]}], audit_material)
    unpaired = {'cases':[{**CASE, 'case_id':'TC-0001', 'expected':['拒绝提交', '不创建申请']}], 'questions':[]}
    paired = {'cases':[{**CASE, 'case_id':'TC-0001', 'steps':['清空编号并提交', '核对结果'], 'expected':['拒绝提交', '不创建申请']}], 'questions':[]}
    value, calls = run(CaseAuditBatch, [unpaired, paired], audit_material)
    second = json.loads(calls[1]['messages'][1]['content'])
    assert len(calls) == 2 and second['cases'] == audit_material['cases'] and len(value.cases[0].steps) == len(value.cases[0].expected) == 2
    value, calls = run(CaseAuditBatch, [unpaired, unpaired], audit_material)
    assert len(calls) == 2 and len(value.cases[0].steps) == len(value.cases[0].expected)
    trace, _ = run(CaseTraceBatch, [{'cases':[{**DESIGN, 'case_id':'old-id'}]}])
    assert audit.cases[0].test_data == trace.cases[0].test_data == []
    for field, bad in [('name',''), ('steps',['']), ('expected',[' '])]:
        invalid = {'cases':[{**CASE, field:bad}]}
        corrected, calls = run(CaseBatch, [invalid, batch], {'methods':['等价类划分法'], 'description':'编号不能为空'})
        assert len(calls) == 2 and len(corrected.cases) == len(batch['cases'])
        retry = json.loads(calls[1]['messages'][1]['content'])
        assert retry['description'] == '编号不能为空' and retry['methods'] == ['等价类划分法']
        assert json.loads(retry['response_repair']['previous_response']) == invalid
        definition = calls[1]['response_format']['json_schema']['schema']['$defs']['DraftCase']['properties']
        assert definition['method']['enum'] == ['等价类划分法']
        try:
            run(CaseBatch, [invalid, invalid])
        except ReviewError as exc:
            assert '格式不完整' in str(exc)
        else:
            raise AssertionError('Blank required case body was accepted')
    broken = copy.deepcopy(PLAN)
    broken['scenarios'][0]['rule_ids'] = ['not-defined']
    value, calls = run(Plan, [broken, PLAN])
    assert len(calls) == 2 and value.scenarios[0].rule_ids == ['submit']
    fixed_schema = calls[1]['response_format']['json_schema']['schema']
    assert fixed_schema['$defs']['Scenario']['properties']['rule_ids']['items']['enum'] == ['submit']
    assert fixed_schema['$defs']['BusinessRule']['properties']['id']['enum'] == ['submit']
    assert json.loads(calls[1]['messages'][1]['content'])['previous_plan'] == broken
    assert broken['scenarios'][0]['rule_ids'] == ['not-defined']
    value, calls = run(Plan, [broken, broken])
    assert len(calls) == 2 and value.scenarios[0].rule_ids == ['submit']
    # The local model returned an empty rule reference in an otherwise valid plan.
    blank_reference = copy.deepcopy(PLAN)
    blank_reference['scenarios'][0]['rule_ids'] = ['']
    material = {'description':'编号不能为空', 'sources':[{'source_id':'f1','text':'空编号不能提交'}]}
    before = copy.deepcopy(material)
    value, calls = run(Plan, [blank_reference, PLAN], material)
    assert len(calls) == 2 and value.scenarios[0].rule_ids == ['submit'] and material == before
    retry = json.loads(calls[1]['messages'][1]['content'])
    assert retry['sources'] == material['sources']
    assert retry['response_repair']['errors'] == [{'path':['scenarios',0,'rule_ids',0], 'type':'string_too_short'}]
    assert calls[0]['response_format']['json_schema']['schema']['$defs']['Scenario']['properties']['rule_ids']['items']['minLength'] == 1
    # Source and rule identifiers in planning lists must never go to a translator.
    references = copy.deepcopy(PLAN)
    references['scenarios'][0]['focus'] = ['f1', 'submit', '空编号应拒绝提交']
    references['scenarios'][0]['flow'] = ['f1', '提交申请']
    references['dimension_checks'][0]['checks'] = ['f1']
    value, calls = run(Plan, [references])
    assert len(calls) == 1 and value.model_dump() == Plan.model_validate(references).model_dump()
    # Even English planning prose must not start a translation request.
    english = copy.deepcopy(references)
    english['scenarios'][0]['name'] = 'Reject empty identifier'
    english['scenarios'][0]['focus'].append('Reject empty identifier')
    value, calls = run(Plan, [english])
    assert len(calls) == 1 and value.model_dump() == Plan.model_validate(english).model_dump()
    # Repair invalid JSON and missing required fields without accepting incomplete content.
    for invalid in ('not json', {'cases':[{key:value for key,value in CASE.items() if key != 'expected'}]}):
        value, calls = run(CaseBatch, [invalid, batch])
        assert len(calls) == 2 and len(value.cases) == 3
        try:
            run(CaseBatch, [invalid, invalid])
        except ReviewError as exc:
            assert '格式不完整' in str(exc)
        else:
            raise AssertionError('Invalid repeated response was accepted')
    # Exhausting format repair must not reset its budget through a pairing retry.
    unpaired_case = {'cases':[{**CASE, 'expected':['拒绝提交', '不创建申请']}]}
    try:
        run(CaseBatch, ['not json', unpaired_case, {'cases':[]}])
    except ReviewError as exc:
        assert '格式不完整' in str(exc)
    else:
        raise AssertionError('Format repair budget was reset')
    for text in ('Login succeeds', 'Enter account and password', 'LOGIN SUCCEEDS', '操作完成后 Verify that no record is created', 'Verify PPG', 'The PPG signal is available'):
        assert contains_english_sentence(text), text
    for text in ('编号为空时拒绝提交', 'f1-s4', 'TC-0001', 'HTTP 200 OK', 'GET /api/users', 'application/json',
                 '访问 https://example.com/English/words', '输入 "hello world"，提示“Invalid password”', '点击 Save 按钮', '核对 `SELECT id FROM users`',
                 '系统返回明确标注耳钉采用 PPG+ACC 传感方案，压力/情绪由生理算法估算，运动量识别基于 ACC 数据',
                 'PPG+ACC', 'PPG / ACC', 'PPG ACC', 'HRV、VNS', 'PPG+ACC / ECG+EEG', 'PPG、ACC、HRV'):
        assert not contains_english_sentence(text), text
    # Translation only returns text leaves; it cannot renumber or restructure a case.
    final_material = {'items':[{'key':'0','text':'  3. Submit identifier f1-s4 to /api/orders  '}, {'key':'1','text':'Reject submission without creating a record'}]}
    before = copy.deepcopy(final_material)
    corrected = {'items':[{'key':'0','text':'  3. 将编号 f1-s4 提交到 /api/orders  '}, {'key':'1','text':'拒绝提交且不创建记录'}]}
    technical_text = '系统返回明确标注耳钉采用 PPG+ACC 传感方案，压力/情绪由生理算法估算，运动量识别基于 ACC 数据'
    technical_reply = {'items':[{'key':'0','text':technical_text}]}
    value, calls = run(CaseTranslation, [technical_reply], technical_reply)
    assert len(calls) == 1 and value.items[0].text == technical_text
    for invalid in (final_material, {'items':[{'key':'unknown','text':'拒绝提交'}]},
                    {'items':[corrected['items'][0],corrected['items'][0]]}, {'items':[]}):
        value, calls = run(CaseTranslation, [invalid, corrected], final_material)
        assert len(calls) == 2 and value.items[0].text == corrected['items'][0]['text'] and final_material == before
        for call in calls:
            sent = json.loads(call['messages'][1]['content'])
            assert set(sent) <= {'items','response_repair'} and sent['items'] == final_material['items']
        try:
            run(CaseTranslation, [invalid, invalid], final_material)
        except ReviewError as exc:
            assert '用例翻译' in str(exc) and '格式不完整' not in str(exc)
        else:
            raise AssertionError('Incomplete final translation was accepted')
    print('PASS strict body and bounded format repair; no planning translation; English sentence detection and case-only final translation')


if __name__ == '__main__':
    main()
