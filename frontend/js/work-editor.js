// Persistent project inspector and locally bundled CodeMirror editor.
export function initProjectEditor({Api, projectId, refreshSummary, status}) {
  const $ = id => document.getElementById(id);
  let editor = null, selected = null, hash = '', original = '', dirty = false, loading = false;
  const base = () => `/api/work/projects/${encodeURIComponent(projectId())}`;
  const value = () => editor ? editor.value() : $('work-fallback-editor').value;
  function notice(text) { $('work-file-status').textContent = text; }
  function changed(text) {
    if (loading) return;
    dirty = text !== original;
    $('work-file-save-btn').disabled = !dirty || !selected;
    notice(`${selected || 'Select a file'}${dirty ? ' · unsaved' : ''}`);
  }
  function canSwitch() { return !dirty || window.confirm('Discard unsaved editor changes?'); }
  function reset() {
    editor?.destroy(); editor = null; selected = null; dirty = false;
    $('work-fallback-editor').value = ''; $('work-fallback-editor').classList.remove('hidden');
    $('work-file-save-btn').disabled = true;
  }
  async function open(path) {
    if (!canSwitch()) return;
    const data = await Api.get(`${base()}/file?path=${encodeURIComponent(path)}`);
    selected = path; hash = data.sha256; original = data.content; dirty = false;
    loading = true; editor?.destroy(); editor = null;
    const fallback = $('work-fallback-editor'); fallback.value = original;
    if (window.RigelCodeEditor) {
      fallback.classList.add('hidden');
      editor = window.RigelCodeEditor($('work-editor-container'), original, path, changed);
    } else fallback.classList.remove('hidden');
    loading = false; changed(original);
    $('work-file-run-py-btn').classList.toggle('hidden', !path.endsWith('.py'));
  }
  async function refresh() {
    if (!projectId()) return;
    const query = $('work-file-search')?.value || '';
    const data = await Api.get(`${base()}/files?query=${encodeURIComponent(query)}`);
    const tree = $('work-file-tree'); tree.replaceChildren();
    for (const file of data.files) {
      const button = document.createElement('button'); button.className = 'work-tree-file';
      button.textContent = file.path; button.title = `${file.size} bytes`;
      button.onclick = () => open(file.path).catch(error); tree.append(button);
    }
    const info = await Api.get(base());
    if(!selected&&!dirty)notice('Select a file');
    const checkpoints = $('work-checkpoints-list');
    if (checkpoints) {
      checkpoints.replaceChildren();
      for (const ck of info.checkpoints.slice(0, 20)) {
        const row = document.createElement('div');
        row.textContent = `${ck.label} · ${ck.manifest.actor || 'agent'} · ${ck.file_count} files `;
        if (ck.manifest.kind === 'workspace_cas_v1') {
          const button = document.createElement('button'); button.className = 'btn xs'; button.textContent = 'Restore';
          button.onclick = async () => {
            if (!canSwitch() || !window.confirm(`Restore ${ck.label}? Current files will be checkpointed first. Pause active jobs before restoring.`)) return;
            try {
              await Api.post(`${base()}/checkpoints/${ck.id}/restore`, {confirm: ck.id}); reset(); await refresh(); notice('Checkpoint restored');
            } catch (e) { error(e); }
          };
          row.append(button);
        }
        checkpoints.append(row);
      }
    }
    const artifacts = $('work-artifacts-list');
    if (artifacts) {
      artifacts.replaceChildren();
      for (const artifact of info.artifacts) {
        const card=document.createElement('div');card.className='work-output-card';
        const name=document.createElement('strong');name.textContent=artifact.filename;
        const meta=document.createElement('p');meta.textContent=`${artifact.mime_type} · ${artifact.byte_size} bytes · ${artifact.verification_status||'unverified'}`;
        const a = document.createElement('a'); a.href = artifact.download_url; a.textContent = 'Download'; a.className = 'btn xs'; a.download = artifact.filename;
        const save=document.createElement('button');save.type='button';save.className='btn xs';save.textContent='Save to Library';save.onclick=()=>Api.post('/api/library/save',{component:'work_artifact',source:artifact.id}).then(()=>{save.textContent='Saved to Library';save.disabled=true;}).catch(error);
        card.append(name,meta,a,save);artifacts.append(card);
      }
    }
  }
  function error(e) { notice(e.message || String(e)); }
  function action(id, handler) { if ($(id)) $(id).onclick = async () => { try { await handler(); } catch(e) { error(e); } }; }
  action('work-file-save-btn', async () => {
    if (!selected) return;
    const result = await Api.request(`${base()}/file`, {method: 'PUT', json: {path: selected, content: value(), expected_sha256: hash}});
    hash = result.file.sha256; original = value(); changed(original); notice(`${selected} · saved by you`); await refresh();
  });
  action('work-file-new-btn', async () => {
    if (!canSwitch()) return;
    const path = window.prompt('New file path relative to the project:'); if (!path) return;
    await Api.request(`${base()}/file`, {method: 'PUT', json: {path, content: '', expected_sha256: ''}}); await refresh(); await open(path);
  });
  action('work-file-move-btn', async () => {
    if (!selected || !canSwitch()) return;
    const destination = window.prompt('Rename or move to relative path:', selected); if (!destination || destination === selected) return;
    await Api.post(`${base()}/file/move`, {path: selected, destination, expected_sha256: hash}); dirty = false; await open(destination); await refresh();
  });
  action('work-file-delete-btn', async () => {
    if (!selected || !window.confirm(`Delete ${selected}?`)) return;
    await Api.request(`${base()}/file?path=${encodeURIComponent(selected)}&expected_sha256=${hash}`, {method: 'DELETE'}); reset(); await refresh();
  });
  action('work-file-download-btn', async () => {
    if (selected) window.location.href = `${base()}/file?path=${encodeURIComponent(selected)}&download=true`;
  });
  action('work-file-diff-btn', async () => {
    if (!selected) return;
    const result = await Api.post(`${base()}/file/diff`, {path: selected, content: value(), expected_sha256: hash});
    $('work-file-diff').textContent = result.diff || 'No differences'; $('work-file-diff').classList.remove('hidden');
  });
  action('work-file-run-py-btn', async () => {
    if (!selected || dirty) { notice('Save the file before running'); return; }
    const quoted = "'" + selected.replaceAll("'", "'\\''") + "'";
    const result = await Api.post(`${base()}/terminal/exec`, {command: `python3 -- ${quoted}`});
    $('work-term-output').textContent += `[user] python3 ${selected}\n${result.result.stdout}${result.result.stderr}\n[exit=${result.result.exit_code}]\n`;
    notice(`Python exit ${result.result.exit_code}`);
  });
  action('work-project-export-btn', async () => { const result = await Api.post(`${base()}/export`, {}); await refresh(); window.location.href = result.artifact.download_url; });
  action('work-export-btn', async () => { const result = await Api.post(`${base()}/export`, {}); await refresh(); window.location.href = result.artifact.download_url; });
  action('work-checkpoint-btn', async () => { await Api.post(`${base()}/checkpoints`, {label: 'Manual checkpoint'}); await refresh(); notice('Checkpoint saved'); });
  action('work-project-checkpoint-btn', async () => { await Api.post(`${base()}/checkpoints`, {label: 'Manual checkpoint'}); await refresh(); notice('Checkpoint saved'); });
  action('work-project-duplicate-btn', async () => { await Api.post(`${base()}/duplicate`, {}); await refreshSummary(); notice('Project duplicated'); });
  action('work-project-delete-btn', async () => {
    if (!projectId() || !window.confirm('Delete this project and its job history? This cannot be undone.')) return;
    await Api.request(base(), {method: 'DELETE', json: {confirm: projectId()}}); reset(); await refreshSummary(); notice('Project deleted');
  });
  action('work-file-refresh-btn', refresh);
  $('work-file-search')?.addEventListener('input', () => refresh().catch(error));
  $('work-fallback-editor').oninput = () => changed(value());
  window.addEventListener('beforeunload', e => { if (dirty) { e.preventDefault(); e.returnValue = ''; } });
  return {refresh, reset, canSwitch, error, selectedPath:()=>selected, open, async changedByAgent() { if (dirty) notice('Agent changed files; review diff before saving'); else if (selected) await open(selected); await refresh(); }};
}
