import pytest
from tests.test_phase10_workspaces import setup
from backend.work.results import partial_results
from backend.work.profiles import measured_capabilities

def test_alpha_partial_export_and_continuation(tmp_path):
    app,c,h,p=setup(tmp_path);s=app.state.hub
    s.work_runtime.workspaces.write(p,'draft.py',b'print(42)\n')
    job=s.work_store.create_job(project_id=p['id'],goal='Create draft.py and missing.py',model_id='fixture',thinking_effort='low',initial_state={'pending_task':{'requested_filenames':['draft.py','missing.py']},'last_verified_checkpoint_id':'ck_saved','test_results':[{'ok':False,'stderr':'real compiler failure'}]})
    s.work_store.update_job(job['id'],status='failed',error_text='budget exhausted')
    r=c.get('/api/work/jobs/'+job['id']).json()['partial_results']
    assert r['requested_files_present']==['draft.py'] and r['requested_files_missing']==['missing.py']
    assert 'real compiler failure' in r['last_error'] and r['last_successful_verification_checkpoint_id']=='ck_saved'
    export=c.post('/api/work/projects/'+p['id']+'/export',headers=h).json()['artifact']
    assert export['verification_status']=='unverified' and export['filename'].endswith('-unverified.zip')
    calls=[]
    s.work_manager.submit_job=lambda **kw: calls.append(kw) or s.work_store.create_job(**kw)
    result=c.post('/api/work/jobs/'+job['id']+'/continue',json={'model_id':'another-model'},headers=h)
    assert result.status_code==200 and calls[0]['project_id']==p['id'] and calls[0]['model_id']=='another-model'
    assert s.work_store.get_job(job['id'])['status']=='failed'
    s.work_store.update_job(job['id'],state={'pending_operation':{'id':'ambiguous'}})
    assert c.post('/api/work/jobs/'+job['id']+'/continue',json={'model_id':'another-model'},headers=h).status_code==409
    c.close()

def test_alpha_unknown_capability_is_not_failure():
    levels=measured_capabilities('untested-model')
    assert len(levels)==8 and all(v['level']=='unknown' and not v['certified'] for v in levels.values())
