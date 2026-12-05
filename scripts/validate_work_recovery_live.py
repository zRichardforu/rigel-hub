"""Actual browser disconnect, Hub restart and Chat interruption of a local-model Work job."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import socket
import sys
import threading
import time

import httpx
import uvicorn
from playwright.sync_api import sync_playwright
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from backend.main import create_app

RUNTIME_HASH = {name: hashlib.sha256(Path(name).read_bytes()).hexdigest() for name in ('backend/work/agent.py','backend/work/worker.py','backend/work/workspaces.py','backend/inference/resource_manager.py')}

GOAL='''Create a small Python arithmetic project: arithmetic.py implements add, subtract, multiply and divide (raise ZeroDivisionError on zero). tests/test_arithmetic.py uses unittest to test positive/negative inputs and division by zero. Include README.md. Inspect the workspace, write the files, run_tests with python3 -m unittest discover -s tests -v, verify actual results, and export_project for a ZIP download. Execute tools, one call at a time.'''


def start(root):
    app=create_app(config_path=root/'config.toml',base_dir=root)
    server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=0,log_level='warning'))
    thread=threading.Thread(target=server.run,daemon=True);thread.start()
    deadline=time.monotonic()+60
    while not server.started:
        if time.monotonic()>deadline: raise RuntimeError('Hub startup timeout')
        time.sleep(.1)
    url='http://127.0.0.1:'+str(server.servers[0].sockets[0].getsockname()[1])
    return app,server,thread,url


def auth(url,setup=False):
    c=httpx.Client(base_url=url,timeout=180,trust_env=False)
    response=c.post('/api/auth/setup' if setup else '/api/auth/login',json={'username':'rigel','password':'rigeltestpass123'})
    response.raise_for_status();c.headers['X-CSRF-Token']=response.json()['csrf_token']
    return c


def wait_job(client, job_id, *, seconds=660, predicate=None):
    deadline=time.monotonic()+seconds
    while time.monotonic()<deadline:
        response=client.get('/api/work/jobs/'+job_id)
        if response.status_code==429:
            time.sleep(2);continue
        response.raise_for_status();detail=response.json();job=detail['job']
        if predicate and predicate(job):return detail
        if job['status'] in ('completed','failed','cancelled'):
            return detail
        time.sleep(.5)
    raise RuntimeError('Acceptance wait exceeded deadline for '+job_id)


def run(args):
    root=args.output.resolve();root.mkdir(parents=True,exist_ok=True)
    (root/'config.toml').write_text((Path(__file__).resolve().parents[1]/'config.toml').read_text())
    deadline=time.monotonic()+2400
    while args.wait_pid and Path(f'/proc/{args.wait_pid}').exists():
        if time.monotonic()>deadline:raise RuntimeError('Inference validation still active')
        time.sleep(2)
    with socket.socket() as sock:
        if sock.connect_ex(('127.0.0.1',18081))==0:raise RuntimeError('Inference port occupied; no competing model launched')
    report={'kind':'real_browser_local_model_recovery','scope':'controlled C++ repair, browser disconnection, workspace restore, Hub restart, Chat interruption; C++ creation is a separate acceptance', 'model':args.model,'runtime_sha256':RUNTIME_HASH}
    app,server,thread,url=start(root);client=auth(url,setup=not app.state.hub.auth.has_users())
    try:
        from scripts.validate_work_live import FIXTURE
        controlled=client.post('/api/work/projects',json={'name':'Controlled compiler failure'}).json()['project']
        base='/api/work/projects/'+controlled['id']
        for path,content in FIXTURE.items():
            client.put(base+'/file',json={'path':path,'content':content,'expected_sha256':''}).raise_for_status()
        failed=client.post(base+'/terminal/exec',json={'command':'cmake -S . -B build && cmake --build build'}).json()['result']
        if failed['ok'] or 'CONTROLLED_ERROR' not in failed['stderr']:raise RuntimeError('Controlled compiler fixture did not fail')
        client.put(base+'/file',json={'path':'compiler_error.txt','content':failed['stdout']+failed['stderr'],'expected_sha256':''}).raise_for_status()
        goal='The add(a,b) function must implement mathematical addition for positive and negative inputs. Read compiler_error.txt from the actual failed build, inspect calculator.cpp and repair it. Preserve all existing tests, then run_tests with cmake -S . -B build && cmake --build build && ctest --test-dir build --output-on-failure --no-tests=error && ./build/calc. Then export_project for a ZIP download. Execute tools.'
        job=client.post('/api/work/jobs',json={'goal':goal,'project_id':controlled['id'],'model_id':args.model,'thinking_effort':'low','budget':{'tools':24,'seconds':600,'failures':5}}).json()['job']
        repaired=wait_job(client,job['id'])
        read_error=any(e['event_type']=='tool_result' and e['payload'].get('name')=='read_file' and 'compiler_error.txt' in e['payload'].get('output','') for e in repaired['events'])
        report['controlled_repair']={'job':repaired['job'],'compiler_failure':failed,'compiler_output_read_by_model':read_error,'artifacts':repaired['artifacts'],'events':repaired['events']}
        report['controlled_repair_passed']=repaired['job']['status']=='completed' and read_error and bool(repaired['job']['state'].get('final_audit',{}).get('ok'))
        print('Controlled repair',report['controlled_repair_passed'],flush=True)
        browser_goal=GOAL+' This controlled recovery test also requires a real command python3 -c "import time; time.sleep(4)" before verification, to observe an atomic operation. Do not simulate its output.'
        with sync_playwright() as pw:
            browser=pw.chromium.launch(headless=True);page=browser.new_page()
            page.goto(url,wait_until='networkidle');page.fill('#auth-pass','rigeltestpass123');page.click('#auth-submit');page.locator('.empty-hero').wait_for(state='visible')
            page.click('#mode-work-btn');page.select_option('#work-model-select',args.model);page.select_option('#work-effort-select','low');page.fill('#work-prompt-input',browser_goal);page.click('#work-start-btn')
            page.locator('#work-active-view').wait_for(state='visible')
            job=client.get('/api/work/jobs').json()['jobs'][0];jid=job['id'];report['browser_job_id']=jid;report['browser_closed_at_seq']=job['last_seq']
            browser.close()
        detail=wait_job(client,jid,predicate=lambda j:j['state'].get('tools_used',0)>=1)
        report['continued_without_browser']=detail['job']['state'].get('tools_used',0)>=1
        client.post('/api/work/jobs/'+jid+'/pause').raise_for_status()
        paused=wait_job(client,jid,seconds=90,predicate=lambda j:j['status']=='paused')
        if paused['job']['status']!='paused':raise RuntimeError('Browser job finished before controlled pause')
        state=paused['job']['state'];checkpoint=state.get('last_checkpoint_id');report['checkpoint_before_restart']=checkpoint
        base='/api/work/projects/'+paused['job']['project_id']
        client.put(base+'/file',json={'path':'checkpoint_probe.txt','content':'must disappear','expected_sha256':''}).raise_for_status()
        client.post(base+'/checkpoints/'+checkpoint+'/restore',json={'confirm':checkpoint}).raise_for_status()
        if client.get(base+'/file',params={'path':'checkpoint_probe.txt'}).status_code!=404:raise RuntimeError('Workspace restore failed')
        report['workspace_restored']=True
        # Restart during a real model turn after restoring a safe tool boundary.
        client.post('/api/work/jobs/'+jid+'/resume').raise_for_status()
        active = wait_job(client,jid,seconds=120,predicate=lambda j:j['status']=='planning')
        if active['job']['status'] != 'planning':
            raise RuntimeError('No active model turn available for controlled restart')
        report['shutdown_status'] = active['job']['status']
        report['shutdown_pending_operation'] = active['job']['state'].get('pending_operation')
        server.should_exit=True;thread.join(timeout=40)
        if thread.is_alive():raise RuntimeError('Controlled shutdown did not finish')
        client.close();app,server,thread,url=start(root);client=auth(url)
        restored=client.get('/api/work/jobs/'+jid).json()['job'];report['restart_status']=restored['status']
        if restored['status'] not in ('paused','interrupted'):raise RuntimeError('Unexpected recovery state')
        client.post('/api/work/jobs/'+jid+'/resume').raise_for_status()
        completed=wait_job(client,jid)
        report['browser_job_final']=completed
        if completed['job']['status']!='completed':raise RuntimeError('Restored browser job failed: '+completed['job']['error_text'])
        replay=client.get('/api/work/jobs/'+jid+'/events',params={'format':'ndjson','after_seq':report['browser_closed_at_seq']});replay.raise_for_status()
        seqs=[json.loads(line)['seq'] for line in replay.text.splitlines() if line.strip()]
        if seqs!=list(range(report['browser_closed_at_seq']+1,completed['job']['last_seq']+1)):raise RuntimeError('Browser replay gap')
        report['browser_replayed_sequences']=seqs
        follow=client.post('/api/work/jobs',json={'goal':'Inspect the existing Python project. Update README.md to describe division-by-zero behavior, run_tests with python3 -m unittest discover -s tests -v, and export_project for a ZIP download. Execute tools.', 'project_id':completed['job']['project_id'],'model_id':args.model,'thinking_effort':'low','budget':{'tools':24,'seconds':600}}).json()['job']
        jid=follow['id'];wait_job(client,jid,seconds=120,predicate=lambda j:j['status']=='planning')
        cid=client.post('/api/conversations',json={'title':'Actual Work interruption'}).json()['conversation']['id']
        began=time.monotonic();chat=client.post('/api/chat/stream',json={'conversation_id':cid,'model_id':args.model,'text':'What is the capital of France? Answer in one short sentence.'});chat.raise_for_status()
        chat_events=[json.loads(line) for line in chat.text.splitlines() if line.strip()]
        report['chat_wall_s']=round(time.monotonic()-began,2);report['chat_events']=chat_events;report['transitions_after_chat']=list(app.state.hub.resource_manager._transitions)
        done=next((e for e in chat_events if e.get('type')=='done'),{})
        report['instant_model']=done.get('orchestration',{}).get('resource_lease',{}).get('model_id')
        if 'llama3.2-1b' not in str(report['instant_model']):raise RuntimeError('Instant lease not verified')
        final=wait_job(client,jid,seconds=720);report['resource_job_final']=final
        report['resource_transitions']=list(app.state.hub.resource_manager._transitions)
        calls=[e['payload'].get('call_id') for e in completed['events']+final['events'] if e['event_type']=='tool_call']
        report['no_duplicate_call_ids']=len(calls)==len(set(calls))
        if not report['no_duplicate_call_ids']:raise RuntimeError('Completed tool call reexecuted')
        if final['job']['status']!='completed':raise RuntimeError('Work failed after Chat: '+final['job']['error_text'])
        report['resource_interruption_passed']=True
        report['passed']=report['controlled_repair_passed'] and report['continued_without_browser'] and report['workspace_restored'] and report['no_duplicate_call_ids']
    except Exception as exc:
        report['passed']=False;report['failure']=str(exc);print('FAILURE',str(exc),flush=True)
    finally:
        server.should_exit=True;thread.join(timeout=40);client.close()
        (root/'report.json').write_text(json.dumps(report,indent=2,ensure_ascii=False,default=str))
        print('RESULT',report.get('passed'),report.get('failure',''),flush=True)
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--model',default='Qwen2.5-Coder-7B-Instruct-abliterated-Q4_K_M.gguf');parser.add_argument('--output',type=Path,default=Path('/tmp/rigel-work-recovery-live'));parser.add_argument('--wait-pid',type=int,default=0)
    result=run(parser.parse_args());sys.exit(0 if result.get('passed') else 1)
