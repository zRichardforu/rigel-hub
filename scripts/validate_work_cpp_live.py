"""Real-model C++ acceptance with an explicit public API and independent oracle."""
import asyncio
import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import socket
import sys
import time
import zipfile
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from backend.main import create_app
from scripts.validate_work_live import memory

GOAL='''Create a concise offline C++ calculator project. Keep each file at most 30 lines, omit explanatory code comments, and keep README short. Required files: calculator.hpp, calculator.cpp, main.cpp, CMakeLists.txt, tests/test_calculator.cpp and README.md. Public API: namespace calc contains double add(double,double), subtract(double,double), multiply(double,double), divide(double,double). divide throws a std::exception-derived exception on zero. main.cpp builds executable calculator and accepts arguments NUMBER OP NUMBER, prints only the numeric answer, exits nonzero on invalid input or division by zero. Use only the C++ standard library: assertions for tests, no GoogleTest/Catch2/downloads. CMake builds calculator and a CTest test executable. Tests must cover all four operations, negative operands and division by zero. Use run_tests to execute cmake -S . -B build && cmake --build build && ctest --test-dir build --output-on-failure --no-tests=error && ./build/calculator 6 '*' 7. After verification export_project for a ZIP download. Actually execute tools, one call at a time; don't just give code or commands. Once required files exist, compile and test before doing speculative rewrites.'''
ORACLE='''#include "calculator.hpp"
#include <cassert>
#include <cmath>
#include <exception>
#include <iostream>
int main(){
 assert(calc::add(2,3)==5); assert(calc::add(-5,-2)==-7);
 assert(calc::subtract(2,3)==-1); assert(calc::subtract(-5,-2)==-3);
 assert(calc::multiply(6,7)==42); assert(calc::multiply(-6,7)==-42);
 assert(calc::divide(10,2)==5); assert(calc::divide(-10,2)==-5);
 assert(std::abs(calc::divide(1,2)-.5)<1e-12);
 bool threw=false;try{calc::divide(1,0);}catch(const std::exception&){threw=true;}
 assert(threw);std::cout<<"RIGEL_ORACLE_PASS\\n";
}'''


async def main(args):
    for _ in range(120):
        with socket.socket() as sock:
            if sock.connect_ex(('127.0.0.1',18081)) != 0: break
        await asyncio.sleep(1)
    else: raise RuntimeError('Inference port occupied; no competing model launched')
    root=args.output;root.mkdir(parents=True,exist_ok=True)
    (root/'config.toml').write_text(Path('config.toml').read_text())
    app=create_app(config_path=root/'config.toml',base_dir=root);s=app.state.hub
    if args.context:
        s.db.save_model_profile(args.model, {'context': args.context})
        s.catalog.scan(s.db.get_model_profiles())
    report={'kind':'real_model_cpp_explicit_api','model':args.model, 'explicit_context_override':args.context,'effort':args.effort,'task_variant':'explicit_namespace_api_offline_stdlib_compact','runtime_sha256':{name:hashlib.sha256(Path(name).read_bytes()).hexdigest() for name in ('backend/work/agent.py','backend/work/worker.py','backend/work/container.py','backend/work/workspaces.py','backend/inference/resource_manager.py')}}
    async with app.router.lifespan_context(app):
        start=time.monotonic();peak_ram=peak_vram=0
        if args.resume_job:
            job=s.work_manager.resume_job(args.resume_job)
            report['resumed_from_job']=args.resume_job
            report['timing_note']='seconds measures only this resumed validation segment; earlier model execution is preserved in durable history and this is not a fresh end-to-end timing'
        else:
            job=s.work_manager.submit_job(goal=GOAL,model_id=report['model'],thinking_effort=args.effort,budget={'tools':args.tools,'seconds':args.seconds,'failures':args.failures})
        seq=0;events=[]
        while True:
            rss,vram=memory(s);peak_ram=max(peak_ram,rss);peak_vram=max(peak_vram,vram)
            for e in s.work_store.list_events(job['id'],after_seq=seq):
                seq=e['seq'];events.append(e);print(seq,e['event_type'],str(e['payload'])[:180],flush=True)
            current=s.work_store.get_job(job['id'])
            if current['status'] in ('completed','failed','cancelled'):break
            await asyncio.sleep(.5)
        project=s.work_store.get_project(current['project_id'])
        report.update(job=current,seconds=round(time.monotonic()-start,2),peak_model_rss_bytes=peak_ram,peak_device_vram_used_bytes=peak_vram,events=events)
        if current['status']=='completed':
            encoded=base64.b64encode(ORACLE.encode()).decode()
            command="printf %s '"+encoded+"' | base64 -d > /scratch/acceptance.cpp && g++ -std=c++17 -I/workspace /scratch/acceptance.cpp /workspace/calculator.cpp -o /scratch/oracle && /scratch/oracle"
            oracle=await s.work_runtime.run_command(project,command,actor='acceptance_verifier',job_id=job['id'])
            cli=await s.work_runtime.run_command(project,"./build/calculator 6 '*' 7",actor='acceptance_verifier',job_id=job['id'])
            zero=await s.work_runtime.run_command(project,'./build/calculator 5 / 0',actor='acceptance_verifier',job_id=job['id'])
            artifacts=s.work_store.list_work_artifacts(job_id=job['id'])
            exports=[]
            for a in artifacts:
                if a['mime_type']=='application/zip':
                    with zipfile.ZipFile(a['storage_path']) as archive:
                        exports.append({'artifact':a,'crc_ok':archive.testzip() is None,'files':archive.namelist()})
            report.update(oracle=oracle,cli=cli,division_zero_cli=zero,exports=exports)
            report['passed']=oracle['ok'] and 'RIGEL_ORACLE_PASS' in oracle['stdout'] and cli['ok'] and cli['stdout'].strip()=='42' and not zero['ok'] and bool(exports) and all(e['crc_ok'] and {'calculator.hpp','calculator.cpp','main.cpp','CMakeLists.txt','tests/test_calculator.cpp','README.md'} <= set(e['files']) for e in exports)
        else: report['passed']=False
        (root/'report.json').write_text(json.dumps(report,indent=2,ensure_ascii=False))
        print('RESULT',report['passed'],current['status'],report['seconds'],flush=True)
    return report


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--model',default='Qwen2.5-Coder-7B-Instruct-abliterated-Q4_K_M.gguf');p.add_argument('--context',type=int);p.add_argument('--resume-job');p.add_argument('--effort',choices=['off','low','medium','high','xhigh'],default='low');p.add_argument('--seconds',type=int,default=900);p.add_argument('--tools',type=int,default=32);p.add_argument('--failures',type=int,default=5);p.add_argument('--output',type=Path,default=Path('/tmp/rigel-work-cpp-live'))
    report=asyncio.run(main(p.parse_args()));sys.exit(0 if report.get('passed') else 1)
