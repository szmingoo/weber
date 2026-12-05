"""Timestamp generation occurs once per HTTP request and after prerequisites."""
import asyncio
import copy
import json
import sys
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import httpx
from fastapi import FastAPI
from app.apitest.variables import render_json, render_request_config, request_variables
from app.integration.runner import execute_step, run_steps
from app.routers import apitest

INSTANT = 1_789_012_345_678_901_234
SECONDS, MILLIS, MICROS = 1_789_012_345, 1_789_012_345_678, 1_789_012_345_678_901


class TimestampTests(unittest.TestCase):
    def test_three_units_share_one_clock_and_native_json_types(self):
        with patch('app.apitest.variables.time.time_ns', return_value=INSTANT) as clock:
            variables = request_variables({'id': 42})
        clock.assert_called_once()
        text = '{"s":"{{$timestamp}}","ms":{{$timestamp_ms}},"us":"{{$timestamp_us}}","label":"t-{{$timestamp_ms}}","id":"{{id}}"}'
        rendered = json.loads(render_json(text, variables))
        self.assertEqual(rendered, {'s': SECONDS, 'ms': MILLIS, 'us': MICROS, 'label': f't-{MILLIS}', 'id': 42})
        self.assertEqual([len(str(rendered[key])) for key in ['s','ms','us']], [10,13,16])

    def test_config_copy_form_arrays_and_disabled_values(self):
        source={'url':'https://fixture.invalid','params':[{'key':'time','value':'{{$timestamp}}'}, {'key':'disabled','value':'{{$unknown}}','enabled':False}],
                'headers':[{'key':'X-Time','value':'{{$timestamp_ms}}'}], 'form':[{'key':'file','type':'file','file_path':'case-1/{{$timestamp}}.bin'}, {'key':'array','values':['{{$timestamp_us}}','{{$timestamp_ms}}']}],
                'body_mode':'json','body_text':'{"time":"{{$timestamp_ms}}"}'}
        before=copy.deepcopy(source)
        result=render_request_config(source,request_variables(now_ns=INSTANT),dynamic_only=True)
        self.assertEqual(source,before)
        self.assertEqual(result['params'][0]['value'],str(SECONDS))
        self.assertEqual(result['params'][1]['value'],'{{$unknown}}')
        self.assertEqual(result['form'][0]['file_path'],'case-1/{{$timestamp}}.bin')
        self.assertEqual(result['form'][1]['values'],[str(MICROS),str(MILLIS)])
        self.assertEqual(json.loads(result['body_text'])['time'],MILLIS)
        # Ordinary text and deliberately invalid static JSON remain intact.
        self.assertEqual(render_json('{invalid json',request_variables(now_ns=INSTANT)),'{invalid json')
        with self.assertRaisesRegex(ValueError,'不支持的动态值'):
            render_json('"{{$unknown}}"',request_variables(now_ns=INSTANT))

    def test_http_sse_download_resolve_after_pre_operations(self):
        async def check():
            app=FastAPI();app.include_router(apitest.router)
            events=[];sent=[]
            def clock():
                events.append('clock'); return INSTANT
            def prerequisites(*_):
                events.append('pre'); return {'pre_operations_passed':True,'pre_operation_results':[],'cancelled':False}
            @asynccontextmanager
            async def client(_payload):
                def respond(request):
                    events.append('http');sent.append(request)
                    self.assertEqual(request.url.params['seconds'],str(SECONDS))
                    self.assertEqual(request.headers['x-time'],str(MILLIS))
                    self.assertEqual(json.loads(request.content),{'micros':MICROS,'millis':MILLIS})
                    return httpx.Response(200,json={'millis':MILLIS})
                async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as upstream:yield upstream
            payload={'method':'POST','url':'https://fixture.invalid','params':[{'key':'seconds','value':'{{$timestamp}}'}],
                     'headers':[{'key':'X-Time','value':'{{$timestamp_ms}}'}], 'body_mode':'json','body':'{"micros":"{{$timestamp_us}}","millis":"{{$timestamp_ms}}"}',
                     'post_operations':[{'id':'time','type':'assertion','source':'json','path':'$.millis','value':'{{$timestamp_ms}}'}]}
            with patch.object(apitest,'_client',client),patch.object(apitest,'acquire',return_value=('token',None)),patch.object(apitest,'release'),patch.object(apitest,'execute_pre_operations',side_effect=prerequisites),patch('app.apitest.variables.time.time_ns',side_effect=clock):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app),base_url='http://local') as browser:
                    for sse in [False,True]:
                        events.clear()
                        current=copy.deepcopy(payload)
                        if sse:current['headers'].append({'key':'Accept','value':'text/event-stream'})
                        response=await browser.post('/api/apitest/send',json=current)
                        result=[json.loads(line) for line in response.text.splitlines() if json.loads(line)['event']=='done'][0] if sse else response.json()
                        self.assertTrue(result['post_operations_passed'])
                        self.assertEqual(json.loads(result['request']['body'])['millis'],MILLIS)
                        self.assertEqual(events,['pre','clock','http'])
                    events.clear()
                    response=await browser.post('/api/apitest/download',json=payload)
                    self.assertEqual(response.status_code,200)
                    self.assertEqual(events,['pre','clock','http'])
        asyncio.run(check())

    def test_encoded_form_and_multipart_fields(self):
        context=request_variables(now_ns=INSTANT)
        with patch('app.routers.apitest.request_variables',return_value=context):
            payload=apitest.ApiTestRequest(url='https://fixture.invalid',body_mode='form',body=urlencode([('time','{{$timestamp_ms}}'),('empty',''),('time','{{$timestamp_us}}')]))
            rendered,_=apitest._resolve_dynamic_payload(payload)
            self.assertEqual(parse_qs(rendered.body,keep_blank_values=True),{'time':[str(MILLIS),str(MICROS)],'empty':['']})
            payload=apitest.ApiTestRequest(url='https://fixture.invalid',multipart_fields=[{'key':'time','value':'{{$timestamp_us}}'}], files=[{'name':'f','filename':'{{$timestamp}}.txt','stored_path':'case-1/{{$timestamp}}.txt'}])
            rendered,_=apitest._resolve_dynamic_payload(payload)
            self.assertEqual(rendered.multipart_fields[0].value,str(MICROS))
            self.assertEqual(rendered.files[0].stored_path,payload.files[0].stored_path)

    def test_scenario_requests_refresh_and_can_reuse_prior_extraction(self):
        template={'id':'one','case_id':1,'case_name':'fixture','interface_name':'fixture','enabled':True,
                  'config':{'url':'https://fixture.invalid','params':[{'key':'now','value':'{{$timestamp_ms}}'}],
                            'post_operations':[{'id':'extract','type':'extract','source':'json','path':'$.now','name':'firstTime'}]},'assertions':{}}
        following=copy.deepcopy(template);following['id']='two'
        following['config']['params'].append({'key':'previous','value':'{{firstTime}}'})
        seen=[]
        def respond(request):
            seen.append(dict(request.url.params));return httpx.Response(200,json={'now':int(request.url.params['now'])})
        with httpx.Client(transport=httpx.MockTransport(respond)) as client,patch('app.apitest.variables.time.time_ns',side_effect=[INSTANT,INSTANT+1_000_000]):
            result=run_steps({'steps':[template,following]},execute=lambda step,variables:execute_step(step,variables,client))
        self.assertEqual(result[0],'passed')
        self.assertEqual(seen,[{'now':str(MILLIS)},{'now':str(MILLIS+1),'previous':str(MILLIS)}])
        self.assertEqual(template['config']['params'][0]['value'],'{{$timestamp_ms}}')


if __name__=='__main__': unittest.main(verbosity=2)
