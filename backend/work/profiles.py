"""Measured Work evidence, kept separate from model discovery/admission."""
import json
from pathlib import Path


CAPABILITIES = ('conversational', 'single_tool_execution', 'simple_file_generation', 'simple_python_projects', 'multi_file_project_creation', 'existing_project_repair', 'autonomous_compilation_and_testing', 'complex_autonomous_software_development')

def measured_capabilities(model_id, fingerprint=None):
    report = Path(__file__).resolve().parents[2] / 'reports/model_capability_observations.json'
    try:
        data = json.loads(report.read_text())
        observations = data.get('models', {}).get(model_id, {}) if data.get('fingerprints', {}).get(model_id) == fingerprint else {}
    except (OSError, ValueError):
        observations = {}
    result = {}
    for key in CAPABILITIES:
        evidence = observations.get(key, [])
        outcomes = {item['outcome'] for item in evidence}
        level = 'unknown' if not outcomes else 'mixed_observations' if len(outcomes) > 1 else 'observed_' + next(iter(outcomes))
        result[key] = {'level': level, 'evidence': evidence, 'certified': False}
    return result


def work_profiles(catalog):
    report = Path(__file__).resolve().parents[2] / 'reports' / 'work_model_profiles.json'
    try:
        measured = json.loads(report.read_text()).get('models', {})
    except (OSError, ValueError):
        measured = {}
    result = []
    for model in catalog.entries:
        evidence = measured.get(model.id)
        fingerprint = {'size_bytes': model.path.stat().st_size, 'mtime_ns': model.path.stat().st_mtime_ns} if model.path.is_file() else None
        mismatch = bool(evidence and evidence.get('file_fingerprint') != fingerprint)
        if mismatch:
            evidence = None
        capabilities = measured_capabilities(model.id, fingerprint)
        observations = [observation for value in capabilities.values() for observation in value['evidence']]
        status = evidence.get('status') if evidence else ('Specific trials recorded' if observations else 'untested')
        result.append({'model_id': model.id, 'admitted': model.available, 'work_evidence': evidence, 'capabilities': capabilities,
                       'status': status, 'identity_match': 'metadata_fingerprint' if evidence or observations else 'mismatch' if mismatch else 'no_evidence',
                       'note': 'Load/admission alone does not establish tool or agent capability.'})
    return result
