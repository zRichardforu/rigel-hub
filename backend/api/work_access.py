"""Ownership checks for persistent Work resources."""
from fastapi import HTTPException


def owns_project(state, project, session):
    owner = (project.get("meta") or {}).get("owner", state.cfg.auth.username)
    return owner == session.get("username")


def owned_project(state, project_id, session):
    project = state.work_store.get_project(project_id)
    if not project or not owns_project(state, project, session):
        raise HTTPException(status_code=404, detail="Project not found")
    return project


def owned_job(state, job_id, session):
    job = state.work_store.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Work job not found")
    if job.get("project_id"):
        owned_project(state, job["project_id"], session)
    elif session.get("username") != state.cfg.auth.username:
        raise HTTPException(status_code=404, detail="Work job not found")
    return job


def checkpoint_summary(checkpoint):
    return {key: value for key, value in checkpoint.items() if key not in ('manifest', 'job_state')} | {
        'manifest': {key: value for key, value in checkpoint.get('manifest', {}).items() if key != 'files'}
    }
