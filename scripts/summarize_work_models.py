"""Publish measured Work evidence separately from admission heuristics."""
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from backend.config.loader import load_config
from backend.models.catalog import ModelCatalog

root=Path(__file__).resolve().parents[1]
config,_=load_config(base_dir=root);catalog=ModelCatalog(config);catalog.scan()
report=json.loads((root/'reports/live_work_high_2026-12-03.json').read_text())
models={}
for row in report['models']:
    model=catalog.get(row['model'])
    if not model:continue
    stats=model.path.stat()
    entry=models.setdefault(model.id,{'file_fingerprint':{'size_bytes':stats.st_size,'mtime_ns':stats.st_mtime_ns},'status':'Work trials recorded','model_load_observed':True,'coherent_tool_arguments_observed':True,'cpp_creation_verified':False,'cpp_repair_verified':False,'trials':[]})
    entry['trials'].append({k:row[k] for k in ('task','status','seconds','tools','tool_failures','strict_task_passed','peak_model_rss_bytes','peak_device_vram_used_bytes')})
    if row['strict_task_passed']:entry['cpp_'+('creation' if row['task'] == 'create' else row['task'])+'_verified']=True
    entry['status']='repair tested' if entry['cpp_repair_verified'] else 'Work acceptance pending'
moe=root/'reports/live_work_moe_2026-12-03.json'
if moe.exists():
    row=json.loads(moe.read_text());model=catalog.get(row['model']);stats=model.path.stat()
    models[model.id]={'file_fingerprint':{'size_bytes':stats.st_size,'mtime_ns':stats.st_mtime_ns},'status':'Work timed out','model_load_observed':True,'coherent_tool_arguments_observed':bool(row['job']['state'].get('tools_used')),'cpp_creation_verified':False,'cpp_repair_verified':False,'trials':[{'task':'explicit_api_cpp_creation','status':row['job']['status'],'seconds':row['seconds'],'peak_model_rss_bytes':row['peak_model_rss_bytes'],'peak_device_vram_used_bytes':row['peak_device_vram_used_bytes'],'explicit_context_override':row.get('explicit_context_override')} ]}
recovery=root/'reports/live_work_recovery_verified_2026-12-03.json'
if recovery.exists():
    row=json.loads(recovery.read_text());model=catalog.get(row['model'])
    if model:
        stats=model.path.stat()
        entry=models.setdefault(model.id,{'file_fingerprint':{'size_bytes':stats.st_size,'mtime_ns':stats.st_mtime_ns},'trials':[]})
        job=row['controlled_repair']['job']
        entry['cpp_repair_verified']=bool(row.get('controlled_repair_passed'))
        entry['status']='C++ repair and recovery tested; creation pending'
        entry['trials'].append({'task':'controlled_compiler_error_repair','effort':'low','status':job['status'],'strict_task_passed':row.get('controlled_repair_passed'),'seconds':round(job['finished_at']-job['created_at'],2),'tools':job['state'].get('tools_used'),'report':recovery.name,'runtime_sha256':row['runtime_sha256']})
        entry['recovery_evidence']={key:row.get(key) for key in ('continued_without_browser','workspace_restored','shutdown_status','restart_status','no_duplicate_call_ids','resource_interruption_passed')}
final=root/'reports/live_work_cpp_verified_2026-12-03.json'
if final.exists():
    row=json.loads(final.read_text());model=catalog.get(row['model']);stats=model.path.stat()
    entry=models.setdefault(model.id,{'file_fingerprint':{'size_bytes':stats.st_size,'mtime_ns':stats.st_mtime_ns},'trials':[]})
    entry['cpp_creation_verified']=bool(row.get('passed'))
    entry['status']='C++ creation tested' if row.get('passed') else 'Work acceptance pending'
    entry['runtime_sha256']=row.get('runtime_sha256')
    entry['trials'].append({'task':row['task_variant'],'effort':row['effort'],'status':row['job']['status'],'passed_independent_oracle':row.get('passed'),'seconds':row['seconds'],'peak_model_rss_bytes':row['peak_model_rss_bytes'],'peak_device_vram_used_bytes':row['peak_device_vram_used_bytes']})
for trial in sorted((root/'reports/work_trials').glob('*_2026-12-04.json')):
    row=json.loads(trial.read_text());model=catalog.get(row.get('model',''))
    if not model or 'job' not in row:
        continue
    stats=model.path.stat();job=row['job'];state=job.get('state',{})
    entry=models.setdefault(model.id,{'file_fingerprint':{'size_bytes':stats.st_size,'mtime_ns':stats.st_mtime_ns},'status':'Work acceptance pending','model_load_observed':True,'cpp_creation_verified':False,'cpp_repair_verified':False,'trials':[]})
    entry['trials'].append({'task':row.get('task_variant'),'status':job['status'],'strict_task_passed':bool(row.get('passed')),'seconds':row.get('seconds'),'tools':state.get('tools_used',0),'peak_model_rss_bytes':row.get('peak_model_rss_bytes'),'peak_device_vram_used_bytes':row.get('peak_device_vram_used_bytes'),'report':str(trial.relative_to(root)),'effort':row.get('effort'),'timing_note':row.get('timing_note'),'resumed_from_job':row.get('resumed_from_job'),'runtime_sha256':row.get('runtime_sha256')})
output={'note':'Individual measured trials, not broad agent certification. Earlier runtime/prompt versions and effort levels differ; timings are not controlled head-to-head comparisons. Tool errors include real compiler failures. Matching uses model file size/mtime metadata, not a cryptographic model identity. No admission-only model is labelled agent capable.','models':models}
(root/'reports/work_model_profiles.json').write_text(json.dumps(output,indent=2))
print(json.dumps({key:value['status'] for key,value in models.items()},indent=2))
