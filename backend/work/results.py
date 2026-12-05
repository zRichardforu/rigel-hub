"""Observed partial results; file presence never implies task verification."""
def partial_results(job, files):
    state = job.get('state') or {}
    present = {entry['path'] for entry in files}
    requested = (state.get('pending_task') or {}).get('requested_filenames') or []
    tests = state.get('test_results') or []
    failed = next((test for test in reversed(tests) if not test.get('ok')), None)
    return {
        'verification_status': 'unverified',
        'task_status': job['status'],
        'files_present': sorted(present),
        'requested_files_present': [name for name in requested if name in present],
        'requested_files_missing': [name for name in requested if name not in present],
        'incomplete': ([] if job['status'] == 'completed' else ['Task completion and final deliverable verification pending']),
        'last_error': ((failed.get('stderr') or '') + '\n' + (failed.get('stdout') or ''))[-6000:] if failed else job.get('error_text', ''),
        'last_successful_verification_checkpoint_id': state.get('last_verified_checkpoint_id'),
        'latest_checkpoint_id': state.get('last_checkpoint_id'),
        'note': 'Files present are partial deliverables, not proof of correctness. Exports are unverified snapshots.',
    }
