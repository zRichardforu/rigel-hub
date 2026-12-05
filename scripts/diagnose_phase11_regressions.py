"""Trace the seventeen failures without changing test assertions or sandbox results."""
import json
import os
from pathlib import Path
import re
import selectors
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
os.environ['RIGEL_TEST_INPROCESS_INFERENCE']='1'
original_select=selectors.EpollSelector.select
selectors.EpollSelector.select=lambda self,timeout=None:original_select(self,min(timeout,.02) if timeout is not None else .02)
from backend.tools.sandbox import SandboxExecutor
import pytest
original_execute=SandboxExecutor.execute
current='';records={}
async def traced(self,*args,**kwargs):
    result=await original_execute(self,*args,**kwargs)
    if result.stderr:records.setdefault(current,{}).setdefault('sandbox_stderr',[]).append(result.stderr[:3000])
    return result
SandboxExecutor.execute=traced
class Evidence:
    def pytest_runtest_setup(self,item):
        global current
        current=item.nodeid
    def pytest_runtest_logreport(self,report):
        if report.when=='call':
            record=records.setdefault(report.nodeid,{})
            record['outcome']=report.outcome
            trace=str(report.longrepr)
            record['failure_excerpt']=trace[-5000:]
            evidence=trace+' '.join(record.get('sandbox_stderr',[]))
            record['classification']='environment_bwrap' if 'No permissions to create a new namespace' in evidence else 'environment_socket' if 'Operation not permitted' in evidence else 'requires_investigation'
args=re.findall(r'^FAILED (tests/\S+?::\S+)',Path('reports/phase11_regression_final_restricted.log').read_text(),re.M)
code=pytest.main(['-q',*args],plugins=[Evidence()])
Path('reports/phase11_regression_individual_audit.json').write_text(json.dumps({'test_count':len(args),'instrumentation':'stderr observation only; original results/assertions unchanged','tests':records},indent=2))
raise SystemExit(code)
