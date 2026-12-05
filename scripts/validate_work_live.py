"""Real local-model Work acceptance. No scripted model output or substituted tool decisions."""
from __future__ import annotations
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import sys
import time
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.main import create_app
from backend.inference.rigel import RigelCppBackend

GOAL = '''Create and verify a C++ calculator project in this workspace. Required files: calculator.hpp, calculator.cpp, main.cpp, CMakeLists.txt, tests/test_calculator.cpp, README.md. Implement addition, subtraction, multiplication and division; division by zero must throw. Use CMake and CTest with C++ standard-library assertions; do not depend on GoogleTest/Catch2 or downloads because Work networking is disabled. Test positive/negative arithmetic and division by zero, build, and run the calculator executable. Actually run_tests with cmake configure/build, CTest and the executable. After all tests pass, export_project to provide a verified downloadable ZIP. Execute tools rather than describing commands. Keep source concise.'''
REPAIR = '''The existing C++ project has a controlled compilation error. Inspect its actual files and compiler output, repair the source, then use run_tests to configure/build with CMake, run CTest and the executable. Preserve tests. Export the repaired project with export_project after verification. Do not claim results without executing tools.'''
FIXTURE = {
 'calculator.hpp':'#pragma once\ndouble add(double a,double b);\n',
 'calculator.cpp':'#include "calculator.hpp"\ndouble add(double a,double b){ return CONTROLLED_ERROR; }\n',
 'main.cpp':'#include "calculator.hpp"\n#include <iostream>\nint main(){ std::cout << add(2,3) << "\\n"; }\n',
 'tests/test_calculator.cpp':'#include "calculator.hpp"\nint main(){ return add(2,3)==5 && add(-2,2)==0 ? 0 : 1; }\n',
 'CMakeLists.txt':'cmake_minimum_required(VERSION 3.16)\nproject(calculator LANGUAGES CXX)\nadd_library(calculator calculator.cpp)\ntarget_include_directories(calculator PUBLIC .)\nadd_executable(calc main.cpp)\ntarget_link_libraries(calc PRIVATE calculator)\nenable_testing()\nadd_executable(calc_tests tests/test_calculator.cpp)\ntarget_link_libraries(calc_tests PRIVATE calculator)\nadd_test(NAME arithmetic COMMAND calc_tests)\n',
 'README.md':'# Calculator\nUse CMake, then ctest --test-dir build.\n',
}


def memory(state):
    ram = 0
    proc = state.inference._proc
    if proc:
        try:
            for line in Path(f'/proc/{proc.pid}/status').read_text().splitlines():
                if line.startswith(('VmRSS:', 'VmHWM:')):
                    ram = max(ram, int(line.split()[1]) * 1024)
        except FileNotFoundError:
            pass
    vram = 0
    for p in Path('/sys/class/drm').glob('card[0-9]/device/mem_info_vram_used'):
        try:
            vram = max(vram, int(p.read_text()))
        except OSError:
            pass
    return ram, vram


async def run(args):
    root = args.output.resolve(); root.mkdir(parents=True, exist_ok=True)
    config = root/'config.toml'
    config.write_text((Path(__file__).resolve().parents[1]/'config.toml').read_text())
    app = create_app(config_path=config, base_dir=root)
    s = app.state.hub
    report = {'kind':'real_local_model_and_rootless_podman', 'models':[], 'provenance': RigelCppBackend(s.cfg).provenance(), 'network':'none','effort':args.effort,'per_job_seconds':args.seconds}
    async with app.router.lifespan_context(app):
        for model in args.models:
            for task in args.tasks:
                project = s.work_store.create_project(model[:28]+' '+task)
                if task == 'repair':
                    for path, content in FIXTURE.items():
                        s.work_runtime.workspaces.write(project, path, content.encode(), expected='')
                started = time.monotonic()
                job = s.work_manager.submit_job(goal=GOAL if task=='create' else REPAIR, project_id=project['id'], model_id=model, thinking_effort=args.effort, budget={'seconds':args.seconds,'tokens':40000,'tools':40})
                seq = 0; peak_ram = peak_vram = 0
                events = []
                while True:
                    rss,vram = memory(s); peak_ram=max(peak_ram,rss);peak_vram=max(peak_vram,vram)
                    fresh=s.work_store.list_events(job['id'],after_seq=seq)
                    for ev in fresh:
                        seq=ev['seq']; events.append(ev)
                        print(model,task,seq,ev['event_type'],str(ev['payload'])[:240],flush=True)
                    current=s.work_store.get_job(job['id'])
                    if current['status'] in ('completed','failed','cancelled'):
                        break
                    await asyncio.sleep(.5)
                artifacts=s.work_store.list_work_artifacts(job_id=job['id'])
                exports=[]
                for artifact in artifacts:
                    if artifact['mime_type']=='application/zip':
                        path=Path(artifact['storage_path'])
                        with zipfile.ZipFile(path) as z:
                            exports.append({'id':artifact['id'],'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'files':z.namelist(),'crc_ok':z.testzip() is None})
                results=[e for e in events if e['event_type']=='tool_result']
                row={'model':model,'task':task,'job_id':job['id'],'project_id':project['id'],'status':current['status'],'error':current['error_text'],'seconds':round(time.monotonic()-started,2),'peak_model_rss_bytes':peak_ram,'peak_device_vram_used_bytes':peak_vram,'tools':len(results),'tool_failures':sum(e['payload'].get('is_error',False) for e in results),'exports':exports,'test_results':current['state'].get('test_results',[]),'summary':current['result_summary']}
                report['models'].append(row)
                (root/f"{job['id']}-events.json").write_text(json.dumps(events,indent=2,ensure_ascii=False))
                (root/'report.json').write_text(json.dumps(report,indent=2,ensure_ascii=False,default=str))
                print('RESULT',json.dumps(row),flush=True)
                await s.inference.unload()
    return report


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--models',nargs='+',default=['gemma4-e4b-Q4_K_M.gguf']);p.add_argument('--tasks',nargs='+',choices=['create','repair'],default=['create','repair']);p.add_argument('--output',type=Path,default=Path('/tmp/rigel-work-live'));p.add_argument('--seconds',type=int,default=900);p.add_argument('--effort',choices=['off','low','medium','high','xhigh'],default='high')
    asyncio.run(run(p.parse_args()))
