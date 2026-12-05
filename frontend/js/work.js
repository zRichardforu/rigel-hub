import { enhanceSelector } from "./model-popover.js";
import { initProjectEditor } from "./work-editor.js";
// Rigel Work Workspace controller (mode foundation, projects, jobs, files, terminal, results)

export function initWorkWorkspace({ Api, ICONS, state, getModels, onModeChanged }) {
  const $ = (id) => document.getElementById(id);

  const workState = {
    modelProfiles: {},
    projects: [],
    jobs: [],
    activeProjectId: localStorage.getItem("rigel_work_project") || "",
    activeJobId: null,
    activeJob: null,
    pendingFiles: [],
    mobileTab: "activity",
    desktopTab: "files",
    inspectorCollapsed: localStorage.getItem("rigel_inspector_closed") === "1",
    librarySources: [],
    files: [],
    selectedFilePath: null,
    dirtyContent: null,
    termLog: [],
    eventSource: null,
    lastSeq: 0,
    elapsedTimer: null,
  };

  const projectEditor = initProjectEditor({Api, projectId: () => workState.activeProjectId, refreshSummary});

  function closeJobStream() {
    if (workState.eventSource) {
      try { workState.eventSource.close(); } catch {}
      workState.eventSource = null;
    }
    if (workState.elapsedTimer) {
      clearInterval(workState.elapsedTimer);
      workState.elapsedTimer = null;
    }
  }

  function updateJobControls(job) {
    const st = job?.status || "idle";
    if ($("work-job-state-pill")) $("work-job-state-pill").textContent = st;
    const isRunning = ["queued", "preparing_workspace", "planning", "executing_tool", "running_tests", "waiting_for_chat"].includes(st);
    const canResume = ["paused", "interrupted"].includes(st);
    for(const id of ['work-follow-model','work-follow-effort']){const field=$(id);if(field){field.disabled=isRunning;const trigger=field.nextElementSibling?.querySelector('button');if(trigger)trigger.disabled=isRunning;}}
    $("work-pause-btn")?.classList.toggle("hidden", !isRunning);
    $("work-resume-btn")?.classList.toggle("hidden", !canResume);
    $("work-cancel-btn")?.classList.toggle("hidden", !(isRunning || canResume));

    const summaryEl = $("work-exec-summary");
    if (summaryEl) {
      summaryEl.textContent =
        st === "idle" ? "Project workspace ready" :
        st === "waiting_for_chat" ? "Paused cleanly while Chat handles quick request" :
        st === "interrupted" ? "Hub restarted; durable checkpoint saved for Resume or Retry" :
        st === "completed" ? (job.result_summary || "Completed") :
        st === "failed" ? (job.error_text || "Job failed") :
        st === "paused" ? "Paused by user" :
        st === "cancelled" ? "Cancelled" :
        `Running (${st.replace(/_/g, " ")})…`;
    }
    if ($("work-job-elapsed") && !job) $("work-job-elapsed").textContent = "";
    if ($('work-job-elapsed') && job?.timing) {
      const t=job.timing;$('work-job-elapsed').textContent=`${Math.round(t.active_seconds)}s active · ${Math.round(t.remaining_seconds)}s remaining`;
      $('work-job-elapsed').title=`Total ${Math.round(t.total_elapsed_seconds)}s · paused for Chat ${Math.round(t.paused_for_chat_seconds)}s · model loading ${Math.round(t.model_loading_seconds)}s`;
    }
  }

  function renderJobEventNode(ev) {
    const list = $("work-events-list");
    if (!list) return;
    if (ev.seq <= workState.lastSeq) return;
    workState.lastSeq = ev.seq;

    const p = ev.payload || {};
    if (ev.event_type === "file_changed") projectEditor.changedByAgent().catch(projectEditor.error);
    else if (["done", "checkpoint", "artifact"].includes(ev.event_type)) projectEditor.refresh().catch(projectEditor.error);
    const raw = $('work-raw-activity');
    if(raw) raw.textContent = (raw.textContent + JSON.stringify(ev, null, 2) + '\n').slice(-400000);
    const card = document.createElement("div");
    card.className = `work-event-card work-ev-${ev.event_type}`;

    const head = document.createElement("div");
    head.className = "work-event-head";
    const tag = document.createElement("span");
    tag.className = "work-event-tag";
    tag.textContent = ev.event_type;
    const seqSpan = document.createElement("span");
    seqSpan.className = "work-event-seq";
    seqSpan.textContent = `#${ev.seq}`;
    head.append(tag, seqSpan);

    const body = document.createElement("div");
    body.className = "work-event-body";
    if (ev.event_type === "status") {
      body.textContent = `${p.status || ""}${p.detail ? " — " + p.detail : ""}`;
      if (workState.activeJob) {
        workState.activeJob.status = p.status || workState.activeJob.status;
        updateJobControls(workState.activeJob);
      }
    } else if (ev.event_type === "plan" && p.budgets) {
      body.textContent = `${p.summary || ""} Budgets: ${JSON.stringify(p.budgets)}`;
    } else if (ev.event_type === "tool_call") {
      body.textContent = `${p.name || "tool"} ${p.arguments ? JSON.stringify(p.arguments) : ""}`;
    } else if (ev.event_type === "tool_result") {
      body.textContent = `${p.name || "tool"} -> ${p.is_error ? "ERROR: " : ""}${String(p.output || p.preview || "").slice(0, 400)}`;
    } else if (ev.event_type === "test_result") {
      body.textContent = `${p.actor || 'agent'}: ${p.ok ? 'passed' : 'failed'} · exit ${p.exit_code ?? '?'}\n${p.verification_error || ''}\n${String(p.stdout || p.stderr || '').slice(0,1200)}`;
      const tests = $('work-tests-summary');
      if (tests) { if (tests.textContent === 'No test runs yet.') tests.textContent = ''; const row = document.createElement('div'); row.textContent = body.textContent; tests.append(row); }
    } else if (ev.event_type === "terminal") {
      const line = p.text !== undefined ? `[${p.actor || "agent"}/${p.stream || "stdout"}] ${p.text}` : `[${p.actor || "agent"}] $ ${p.command || ""}\n${p.stdout || ""}${p.stderr || ""}\n`;
      if ($("work-term-output")) {
        $("work-term-output").textContent = ($("work-term-output").textContent + line).slice(-200000);
        $("work-term-output").scrollTop = $("work-term-output").scrollHeight;
      }
      body.textContent = p.text !== undefined ? `${p.stream || "stdout"}: ${p.text.slice(0, 400)}` : `$ ${p.command || ""} (exit ${p.exit_code ?? "?"})`;
    } else if (ev.event_type === "done" || ev.event_type === "error") {
      body.textContent = p.summary || p.error || JSON.stringify(p);
      refreshSummary();
      safeGet(`/api/work/jobs/${encodeURIComponent(workState.activeJobId)}`).then(renderPartial);
    } else if (ev.event_type === "user_followup") {
      body.textContent = `User follow-up: ${p.text || ""}`;
    } else {
      body.textContent = p.detail || p.summary || p.message || JSON.stringify(p);
    }
    const labels = {list_files:'Inspecting the project', read_file:'Reading a source file', write_file:'Creating a source file', write_files:'Creating source files', edit_file:'Updating the implementation', apply_patch:'Updating the implementation', run_command:'Executing a command', run_tests:'Running verification', run_python:'Running Python', export_project:'Preparing downloadable files', register_artifact:'Preparing a downloadable file', search_files:'Searching project files'};
    if(ev.event_type==='inference'){$('work-exec-summary').textContent=({processing_context:'Processing context',generating_response:'Generating response',selecting_operation:'Selecting next operation'})[p.stage]||'Preparing operation';}
    if(ev.event_type==='followup_delivered'){for(const node of list.querySelectorAll('.work-ev-user_followup'))if(node.textContent.startsWith(p.text))node.textContent=p.text+'\nAccepted into execution context';return;}
    if (['terminal','checkpoint','plan','reasoning','resource_notice','inference'].includes(ev.event_type)) return;
    if(!['tool_call','tool_result','test_result','artifact','file_changed','user_followup','done','error'].includes(ev.event_type))return;
    if(ev.event_type === 'tool_call') {
      const details=document.createElement('details');details.className='work-action';details.dataset.callName=p.name;
      const summary=document.createElement('summary');summary.textContent=labels[p.name]||'Executing operation';
      const command=document.createElement('pre');command.textContent=p.arguments?.command || p.arguments?.path || (p.arguments?.files?Object.keys(p.arguments.files).join('\n'):'');details.append(summary,command);list.append(details);return;
    }
    if(ev.event_type==='tool_result') {
      const action=[...list.querySelectorAll('.work-action')].reverse().find(e=>e.dataset.callName===p.name&&!e.dataset.finished);
      if(action){action.dataset.finished='1';action.querySelector('summary').textContent += p.executed===false?' · blocked':p.is_error?' · failed':' · finished';const result=document.createElement('pre');result.textContent=`${p.duration_ms ? (p.duration_ms/1000).toFixed(2)+'s · ' : ''}exit ${p.exit_code ?? '—'}\n${readableToolOutput(p.output)}`;action.append(result);return;}
      body.textContent=p.is_error?'Operation failed: '+String(p.output||'').slice(0,600):'Operation finished';
    }
    if(ev.event_type==='test_result') return; // Evidence is shown in its command group and Outputs.
    if(ev.event_type==='artifact'){renderArtifact(p,card);list.append(card);return;}
    if(ev.event_type==='file_changed'){body.textContent='Updated '+(p.path||'file');}
    if(ev.event_type==='user_followup'){body.textContent=(p.text||'')+'\nQueued for the next safe operation';card.classList.add('work-user-message');}
    if(ev.event_type==='done'||ev.event_type==='error'){body.textContent=p.summary||p.error||'Execution stopped';}
    card.append(body);
    list.append(card);
    list.scrollTop = list.scrollHeight;
  }

  function readableToolOutput(output){
    try{const value=JSON.parse(output||'');if(value&&typeof value==='object'){
      if('stdout' in value||'stderr' in value)return [value.stdout,value.stderr,value.verification_error].filter(Boolean).join('\n');
      if('content' in value)return value.content;
      if(value.files)return value.files.map(f=>typeof f==='string'?f:f.path||f.name||'').filter(Boolean).join('\n');
      if(value.path)return value.path;
      return value.ok===false?'Operation failed. Inspect Activity for diagnostics.':'Operation recorded. Details available in Activity.';
    }}catch{}return String(output||'');
  }

  function shortTitle(goal){return String(goal||'Work session').split('\n')[0].slice(0,64);}
  function renderSources(job){const pane=$('work-panel-sources');pane.replaceChildren();for(const source of [...(job?.attachments||[]),...workState.librarySources]){const card=document.createElement('div');card.className='work-source';card.textContent=(source.filename||'Library file')+' · exact version '+(source.version||'');if(source.item){const a=document.createElement('a');a.textContent='Download source';a.href=source.id?'/api/library/references/'+source.id+'/download':'/api/library/items/'+source.item+'/download?version='+source.version;card.append(a);}pane.append(card);}if(!pane.childElementCount)pane.textContent='No selected Library sources.';}
  function renderArtifact(artifact,container){container.replaceChildren();const name=document.createElement('strong');name.textContent=artifact.filename||'Output';const info=document.createElement('p');info.textContent=(artifact.mime_type||'file')+' · '+(artifact.byte_size||0)+' bytes · '+(artifact.verification_status||'unverified');container.append(name,info);if(artifact.rel_path&&/\.(py|cpp|hpp|c|h|js|ts|json|md|txt|css|html|sh)$/i.test(artifact.rel_path)){const edit=document.createElement('button');edit.type='button';edit.className='btn sm';edit.textContent='Open in editor';edit.onclick=()=>{setWorkTab('files');projectEditor.open(artifact.rel_path).catch(projectEditor.error);};container.append(edit);}if(artifact.download_url){const a=document.createElement('a');a.className='btn sm';a.textContent='Download';a.href=artifact.download_url;container.append(a);}const save=document.createElement('button');save.type='button';save.className='btn sm';save.textContent='Save to Library';save.onclick=()=>Api.post('/api/library/save',{component:'work_artifact',source:artifact.id}).then(()=>{save.textContent='Saved to Library';save.disabled=true;}).catch(projectEditor.error);container.append(save);}

  async function loadCheckpointChanges(){
    if(!workState.activeProjectId)return;
    const pane=$('work-panel-changes');pane.replaceChildren();const data=await Api.get('/api/work/projects/'+workState.activeProjectId+'/checkpoints');
    const snapshots=data.checkpoints.filter(c=>c.manifest.kind==='workspace_cas_v1');if(snapshots.length<2){pane.textContent='Create at least two filesystem checkpoints to compare changes.';return;}
    const left=document.createElement('select'),right=document.createElement('select');left.className=right.className='reasoning-select';left.setAttribute('aria-label','Earlier checkpoint');right.setAttribute('aria-label','Later checkpoint');
    for(const ck of snapshots){for(const select of [left,right]){const option=document.createElement('option');option.value=ck.id;option.textContent=ck.label+' · '+new Date(ck.created_at*1000).toLocaleString();select.append(option);}}
    left.selectedIndex=1;right.selectedIndex=0;const list=document.createElement('div'),diff=document.createElement('pre');diff.className='work-file-diff';pane.append(left,right,list,diff);
    async function compare(){list.replaceChildren();diff.textContent='';const base='/api/work/projects/'+workState.activeProjectId+'/changes?a='+left.value+'&b='+right.value;const result=await Api.get(base);if(!result.changes.length)list.textContent='No filesystem changes';for(const change of result.changes){const button=document.createElement('button');button.type='button';button.className='btn sm';button.textContent=change.operation+' · '+change.path;button.onclick=()=>Api.get(base+'&path='+encodeURIComponent(change.path)).then(d=>{diff.textContent=d.diff||'Metadata-only change';}).catch(projectEditor.error);list.append(button);}}
    left.onchange=()=>compare().catch(projectEditor.error);right.onchange=left.onchange;await compare();
  }

  async function safeGet(url, fallback = null) {
    try {
      return await Api.get(url);
    } catch {
      return fallback;
    }
  }

  function injectWorkIcons() {
    if ($("work-hero-emblem")) $("work-hero-emblem").innerHTML = ICONS.spark;
    if ($("new-work-icon")) $("new-work-icon").innerHTML = ICONS.plus;
    if ($("work-start-btn")) $("work-start-btn").innerHTML = ICONS.send;
    if ($("work-folder-icon")) $("work-folder-icon").innerHTML = ICONS.folder;
    if ($("work-inspector-icon")) $("work-inspector-icon").innerHTML = ICONS.drawer;
    if ($("work-inspector-close-btn")) $("work-inspector-close-btn").innerHTML = ICONS.close;
  }

  function syncModels() {
    const sel = $("work-model-select");
    if (!sel) return;
    const prev = sel.value || state.selectedWorkModelId || "";
    const models = getModels() || [];
    sel.replaceChildren();
    if (!models.length) {
      const opt = document.createElement("option");
      opt.value = "gemma4_e4b";
      opt.textContent = "No installed model";
      opt.disabled = true;
      sel.append(opt);
      return;
    }
    const available = models.filter((m) => m.available !== false);
    const list = models;
    for (const m of list) {
      const opt = document.createElement("option");
      opt.value = m.id;
      opt.disabled=m.available===false;
      const measured = workState.modelProfiles[m.id];
      opt.textContent = `${m.work_name || m.filename || m.id}`;
      opt.dataset.details = [m.architecture,m.size_label,m.quantization,m.filename,m.available===false?"Unavailable":"Installed",m.memory_estimate?.admission_mode,measured?.status || "Untested",m.availability_note].filter(Boolean).join(" · ");
      opt.title = Object.entries(measured?.capabilities || {}).map(([key,value]) => `${key.replace(/_/g,' ')}: ${value.level}`).join('\n') + '\nObserved trials only; no broad certification.';
      sel.append(opt);
    }
    if (prev && [...sel.options].some((o) => o.value === prev)) {
      sel.value = prev;
    } else {
      const pref = available.find(m => m.profile_key === "gemma4_e4b") || available.find(m => m.profile_key === "qwen25_coder_7b") || available[0] || list[0];
      if (pref) sel.value = pref.id;
    }
    state.selectedWorkModelId = sel.value;
    const showCapabilities = () => { const caps=workState.modelProfiles[sel.value]?.capabilities || {}; $('work-model-capabilities').textContent = Object.entries(caps).map(([key,v]) => `${key.replace(/_/g,' ')}: ${v.level.replace(/_/g,' ')}`).join('\n') + '\nSpecific observations only; no broad certification.'; };
    sel.onchange=showCapabilities; showCapabilities();
    const follow=$('work-follow-model');if(follow){const value=follow.value;while(follow.options.length>1)follow.remove(1);for(const option of sel.options)follow.append(option.cloneNode(true));follow.value=value;}
  }

  function renderPendingFiles() {
    const strip = $("work-att-strip");
    if (!strip) return;
    strip.replaceChildren();
    strip.classList.toggle("hidden", workState.pendingFiles.length === 0);
    workState.pendingFiles.forEach((item, idx) => {
      const chip = document.createElement("span");
      chip.className = "att-chip";
      const label = document.createElement("span");
      label.textContent = `${item.relPath} (${Math.max(1, Math.round((item.file?.size || 0) / 1024))} KB)`;
      const rm = document.createElement("button");
      rm.type = "button";
      rm.className = "att-remove";
      rm.textContent = "×";
      rm.title = "Remove";
      rm.onclick = () => {
        workState.pendingFiles.splice(idx, 1);
        renderPendingFiles();
      };
      chip.append(label, rm);
      strip.append(chip);
    });
  }

  function addFilesFromInput(fileList) {
    for (const f of fileList || []) {
      const rel = f.webkitRelativePath || f.name;
      workState.pendingFiles.push({ file: f, relPath: rel });
    }
    renderPendingFiles();
  }

  function setWorkTab(tab) {
    const t = ["activity", "files", "terminal", "results", "sources", "changes", "diagnostics"].includes(tab) ? tab : "activity";
    workState.mobileTab = t;
    if(t==="changes")loadCheckpointChanges().catch(projectEditor.error);
    if (t !== "activity") workState.desktopTab = t;

    for (const btn of document.querySelectorAll("#work-mobile-tabs .work-tab-btn")) {
      btn.classList.toggle("active", btn.dataset.workTab === t);
    }
    for (const btn of document.querySelectorAll(".work-inspector-tabs .work-tab-btn")) {
      btn.classList.toggle("active", btn.dataset.workTab === workState.desktopTab);
    }

    localStorage.setItem("rigel_inspector_closed",workState.inspectorCollapsed?"1":"0");
    const isNarrow = window.innerWidth <= 900;
    const actPane = $("work-activity-pane");
    const insPane = $("work-inspector");
    if (actPane) actPane.classList.toggle("hidden", isNarrow && t !== "activity");
    if (insPane) {
      if (isNarrow) {
        insPane.classList.toggle("hidden", t === "activity");
      } else {
        insPane.classList.toggle("hidden", workState.inspectorCollapsed);
      }
    }
    const showTab = isNarrow ? t : workState.desktopTab;
    for (const panel of ["files", "terminal", "results", "sources", "changes", "diagnostics"]) {
      const el = $(`work-panel-${panel}`);
      if (el) el.classList.toggle("hidden", panel !== showTab);
    }
  }

  function renderProjectAndJobLists() {
    const sel = $("work-project-select");
    if (sel) {
      const current = workState.activeProjectId || sel.value;
      sel.replaceChildren();
      const blank = document.createElement("option");
      blank.value = "";
      blank.textContent = "Choose project…";
      sel.append(blank);
      for (const p of workState.projects) {
        const opt = document.createElement("option");
        opt.value = p.id;
        opt.textContent = p.name;
        sel.append(opt);
      }
      if (current && [...sel.options].some((o) => o.value === current)) sel.value = current;
    }

    const renderSidebarList = (containerId, items, emptyText, onClick) => {
      const el = $(containerId);
      if (!el) return;
      el.replaceChildren();
      if (!items.length) {
        const em = document.createElement("div");
        em.className = "work-sb-empty";
        em.textContent = emptyText;
        el.append(em);
        return;
      }
      for (const it of items) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "work-sb-item";
        btn.textContent = it.label;
        if (it.badge) {
          const b = document.createElement("span");
          b.className = `work-sb-badge ${it.status || ""}`;
          b.textContent = it.badge;
          btn.append(b);
        }
        btn.onclick = () => onClick(it.raw);
        el.append(btn);
      }
    };

    renderSidebarList(
      "work-projects-sidebar-list",
      workState.projects.map((p) => ({ label: p.name, raw: p })),
      "No projects yet",
      (p) => selectProject(p.id)
    );
    renderSidebarList(
      "work-jobs-sidebar-list",
      workState.jobs.map((j) => ({ label: j.goal || j.id, badge: j.status, status: j.status, raw: j })),
      "No jobs yet",
      (j) => openJob(j.id)
    );

    const recentJobs = $("work-recent-jobs");
    if (recentJobs) {
      recentJobs.replaceChildren();
      if (!workState.jobs.length) {
        recentJobs.innerHTML = `<div class="work-empty-note">No Work jobs started yet. Enter a task above to start in an isolated workspace.</div>`;
      } else {
        for (const j of workState.jobs.slice(0, 6)) {
          const card = document.createElement("button");
          card.type = "button";
          card.className = "work-recent-card";
          const title = document.createElement("div");
          title.className = "work-recent-card-title";
          title.textContent = j.goal || j.id;
          const meta = document.createElement("div");
          meta.className = "work-recent-card-meta";
          meta.textContent = `${j.status || "queued"} · ${j.thinking_effort || "medium"}`;
          card.append(title, meta);
          card.onclick = () => openJob(j.id);
          recentJobs.append(card);
        }
      }
    }

    const recentProjects = $("work-recent-projects");
    if (recentProjects) {
      recentProjects.replaceChildren();
      if (!workState.projects.length) {
        recentProjects.innerHTML = `<div class="work-empty-note">Create an empty project, upload a directory, or import a ZIP/TAR.GZ archive.</div>`;
      } else {
        for (const p of workState.projects.slice(0, 6)) {
          const card = document.createElement("button");
          card.type = "button";
          card.className = "work-recent-card";
          const title = document.createElement("div");
          title.className = "work-recent-card-title";
          title.textContent = p.name;
          const meta = document.createElement("div");
          meta.className = "work-recent-card-meta";
          meta.textContent = `${p.file_count ?? 0} files`;
          card.append(title, meta);
          card.onclick = () => selectProject(p.id, true);
          recentProjects.append(card);
        }
      }
    }

    const hasRunning = workState.jobs.some((j) =>
      ["queued", "preparing_workspace", "planning", "executing_tool", "running_tests", "waiting_for_chat", "paused"].includes(j.status)
    );
    $("work-active-dot")?.classList.toggle("hidden", !hasRunning);
  }

  function showLauncher() {
    $("work-launch-view")?.classList.remove("hidden");
    $("work-active-view")?.classList.add("hidden");
    $("work-inspector-toggle-btn")?.classList.add("hidden");
  }

  function showActiveWorkspace() {
    if (!workState.activeJob) {
      updateJobControls(null);
      if ($("work-job-title")) $("work-job-title").textContent = "Project workspace";
    }
    $("work-launch-view")?.classList.add("hidden");
    $("work-active-view")?.classList.remove("hidden");
    if (state.appMode === "work") {
      $("work-inspector-toggle-btn")?.classList.remove("hidden");
    }
    setWorkTab(window.innerWidth <= 900 ? workState.mobileTab : workState.desktopTab);
  }

  function updateEffortBudgets(){const policy=workState.effortPolicies?.[$('work-effort-select').value];if(policy)for(const key of ['tools','tokens','seconds','failures'])$('work-budget-'+key).placeholder=String(policy[key]);}
  async function refreshWorkMetadata(){
    const [measured,profiles,policies]=await Promise.all([Api.get('/api/work/models/profiles'),Api.get('/api/work/development/profiles'),Api.get('/api/work/runtime/policies')]);
    workState.modelProfiles=Object.fromEntries(measured.models.map(m=>[m.model_id,m]));workState.effortPolicies=policies.policies;syncModels();updateEffortBudgets();
    const select=$('work-profile'),value=select.value,keep=select.options[0];select.replaceChildren(keep);
    for(const entry of profiles.profiles){const option=document.createElement('option');option.value=entry.id;option.textContent=entry.label+(entry.available?'':' · not provisioned');option.disabled=!entry.available;select.append(option);}select.value=value;
  }

  async function refreshSummary() {
    const [pRes, jRes, rRes, rtRes] = await Promise.all([
      safeGet("/api/work/projects", null),
      safeGet("/api/work/jobs", null),
      safeGet("/api/resources/status", null),
      safeGet("/api/work/runtime/status", null),
    ]);
    if (pRes?.projects) workState.projects = pRes.projects;
    if (jRes?.jobs) workState.jobs = jRes.jobs;
    if (rRes?.lease && $("resource-lease-chip")) {
      const chip = $("resource-lease-chip");
      chip.textContent = `${rRes.lease.consumer}: ${rRes.lease.model_label || rRes.lease.model_id}`;
      chip.classList.remove("hidden");
    }
    if (rtRes && $("work-env-pill")) {
      $("work-env-pill").textContent = rtRes.image_ready
        ? `Podman (${rtRes.network_policy || "none"})`
        : (rtRes.podman_available ? "Work image not built" : "Podman unavailable");
    }
    renderProjectAndJobLists();
  }

  function selectProject(projectId, openWorkspace = false) {
    if (workState.activeProjectId !== String(projectId || "")) {
      if (!projectEditor.canSwitch()) return;
      projectEditor.reset();
    }
    if (workState.activeJob && String(workState.activeJob.project_id) !== String(projectId || "")) {
      closeJobStream();
      workState.activeJob = null; workState.activeJobId = null; workState.lastSeq = 0;
      $("work-events-list")?.replaceChildren();
      if ($("work-term-output")) $("work-term-output").textContent = "";
    }
    workState.activeProjectId = String(projectId || "");
    if (workState.activeProjectId) localStorage.setItem("rigel_work_project", workState.activeProjectId);
    if ($("work-project-select")) $("work-project-select").value = workState.activeProjectId;
    const proj = workState.projects.find((p) => String(p.id) === workState.activeProjectId);
    if ($("work-job-project-badge")) {
      $("work-job-project-badge").textContent = proj ? proj.name : "Workspace";
    }
    projectEditor.refresh().catch(projectEditor.error);
    if (openWorkspace) {
      showActiveWorkspace();
      setWorkTab("files");
    }
  }

  function renderPartial(detail) {
    const p = detail?.partial_results;
    if (!p) return;
    $('work-partial-results').textContent = [p.note, 'Files present: '+p.files_present.join(', '), 'Requested files missing: '+(p.requested_files_missing.join(', ') || 'none listed'), ...p.incomplete, 'Last successful verification checkpoint: '+(p.last_successful_verification_checkpoint_id || 'none recorded'), 'Latest checkpoint: '+(p.latest_checkpoint_id || 'none'), 'Last failure: '+(p.last_error || 'none recorded')].join('\n');
    const select = $('work-continue-model'); select.replaceChildren();
    for (const model of getModels() || []) { const option = document.createElement('option'); option.value=model.id; option.textContent=model.work_name || model.filename || model.id; select.append(option); }
    if (detail.job?.model_id) select.value=detail.job.model_id;
    $('work-continue-btn').disabled = !['failed','cancelled','completed','paused','interrupted'].includes(detail.job.status);
  }

  async function openJob(jobId) {
    closeJobStream();
    workState.activeJobId = jobId;
    workState.lastSeq = 0;
    $("work-raw-activity").textContent="";
    $("work-full-activity").href="/api/work/jobs/"+encodeURIComponent(jobId)+"/events?format=ndjson";
    $("work-events-list") && ($("work-events-list").replaceChildren());
    $("work-term-output") && ($("work-term-output").textContent = "");

    const detail = await safeGet(`/api/work/jobs/${encodeURIComponent(jobId)}`, null);
    if (detail?.job) {
      renderPartial(detail);
      workState.activeJob = detail.job;
      if ($("work-job-title")) $("work-job-title").textContent = shortTitle(detail.job.title||detail.job.goal);
      if (detail.project) selectProject(detail.project.id, false);
      updateJobControls(detail.job);
      const user=document.createElement('div');user.className='work-user-message';user.textContent=detail.job.goal;$('work-events-list').append(user);
      renderSources(detail.job);
      for (const ev of detail.events || []) {
        renderJobEventNode(ev);
      }
      if ($("work-term-output") && (detail.terminal_logs || []).length) {
        $("work-term-output").textContent = detail.terminal_logs
          .map((l) => `[${l.actor}] $ ${l.command}\n${l.stdout || ""}${l.stderr || ""}[exit=${l.exit_code ?? "?"}]\n`)
          .join("\n");
      }
    }
    showActiveWorkspace();

    const st = detail?.job?.status || "";
    const isTerminal = ["completed", "failed", "cancelled"].includes(st);
    if (!isTerminal && typeof EventSource !== "undefined") {
      const es = new EventSource(`/api/work/jobs/${encodeURIComponent(jobId)}/events?after_seq=${workState.lastSeq}`);
      workState.eventSource = es;
      const handleMsg = (e) => {
        try {
          const ev = JSON.parse(e.data);
          renderJobEventNode(ev);
        } catch {}
      };
      for (const t of ["status", "plan", "reasoning", "tool_call", "tool_result", "terminal", "file_changed", "test_result", "checkpoint", "resource_notice", "user_followup", "followup_delivered", "inference", "artifact", "done", "error"]) {
        es.addEventListener(t, handleMsg);
      }
      es.onmessage = handleMsg;
      es.onerror = () => {
        if (workState.activeJob && ["completed", "failed", "cancelled"].includes(workState.activeJob.status)) {
          closeJobStream();
        }
      };
      workState.elapsedTimer = setInterval(() => {
        safeGet(`/api/work/jobs/${encodeURIComponent(workState.activeJobId)}`).then(detail=>{if(detail?.job){workState.activeJob=detail.job;updateJobControls(detail.job);}});
      }, 3000);
    }
  }

  async function submitNewJob() {
    const goal = ($("work-prompt-input")?.value || "").trim();
    if (!goal) return;
    const banner = $("work-resource-banner");
    try {
      if (workState.pendingFiles.length) {
        const form = new FormData();
        for (const item of workState.pendingFiles) form.append('files', item.file, item.relPath);
        if (workState.activeProjectId) await Api.request(`/api/work/projects/${workState.activeProjectId}/upload`, {method: 'POST', body: form});
        else {
          form.append('name', goal.slice(0,48));
          const imported = await Api.request('/api/work/projects/import', {method: 'POST', body: form});
          selectProject(imported.project.id);
        }
      }
      if($('work-profile')?.value){
        if(!workState.activeProjectId){const project=await Api.post('/api/work/projects',{name:shortTitle(goal)});selectProject(project.project.id);}
        await Api.patch('/api/work/projects/'+workState.activeProjectId,{development_profile:$('work-profile').value});
      }
      const res = await Api.post("/api/work/jobs", {
        goal,
        project_id: workState.activeProjectId || null,
        model_id: $("work-model-select")?.value || null,
        thinking_effort: $("work-effort-select")?.value || "medium",
        attachments: [...workState.librarySources,...workState.pendingFiles.map(f=>({filename:f.relPath,kind:'workspace_copy',origin:'user_upload',size:f.file.size}))],
        budget: Object.fromEntries(["tools", "tokens", "seconds", "failures"].filter(k => $("work-budget-"+k)?.value).map(k => [k, Number($("work-budget-"+k).value)])),
      });
      if ($("work-prompt-input")) $("work-prompt-input").value = "";
      workState.pendingFiles = [];
      renderPendingFiles();
      if (banner) banner.classList.add("hidden");
      await refreshSummary();
      if (res?.job?.id) await openJob(res.job.id);
    } catch (err) {
      if (banner) {
        banner.textContent = err.message || "Work job runtime not initialized yet.";
        banner.classList.remove("hidden");
      }
    }
  }

  function wireWorkEvents() {
    injectWorkIcons();
    const fullActivity=document.createElement('a');fullActivity.id='work-full-activity';fullActivity.className='btn sm';fullActivity.textContent='Download complete activity';fullActivity.download='activity.ndjson';$('work-raw-activity').before(fullActivity);
    const profile=document.createElement('select');profile.id='work-profile';profile.className='reasoning-select';profile.setAttribute('aria-label','Development profile');const profileKeep=document.createElement('option');profileKeep.value='';profileKeep.textContent='Project environment';profile.append(profileKeep);$('work-library-btn').after(profile);

    syncModels();
    enhanceSelector($('work-model-select'),option=>option.textContent+' · '+(option.dataset.details||''));
    enhanceSelector($('work-effort-select'),option=>option.textContent+' · '+({off:'Direct action, basic verification',low:'Short plan and tests',medium:'Implementation and functional checks',high:'Deeper planning and bounded recovery',xhigh:'Extended verification and audit'}[option.value]||''));
    $('work-library-btn').onclick=()=>window.dispatchEvent(new CustomEvent('rigel-library-pick',{detail:async items=>{
      if(!workState.activeProjectId){const result=await Api.post('/api/work/projects',{name:'Library project'});workState.activeProjectId=result.project.id;}
      for(const item of items){const result=await Api.post('/api/library/work/import',{project_id:workState.activeProjectId,item:item.id,version:item.current_version,archive:/\.(zip|tgz|tar\.gz)$/i.test(item.name)&&confirm("Import archive contents through the safe project importer?"),job_id:workState.activeJobId});workState.librarySources.push({...result.reference,filename:item.name});if(result.continuation_job_id)await openJob(result.continuation_job_id);}
      await projectEditor.refresh();renderSources(workState.activeJob);renderPendingFiles();
    }}));
    $('work-job-title').title='Rename conversation';$('work-job-title').tabIndex=0;$('work-job-title').onclick=async()=>{if(!workState.activeJobId)return;const title=prompt('Conversation title',$('work-job-title').textContent);if(title){await Api.patch('/api/work/jobs/'+workState.activeJobId+'/title',{title});$('work-job-title').textContent=title;}};
    const fileMenu=document.createElement('details');fileMenu.className='work-file-menu';const summary=document.createElement('summary');summary.textContent='More';fileMenu.append(summary);$('work-files-toolbar')?.append(fileMenu)||document.querySelector('.work-files-toolbar').append(fileMenu);
    for(const id of ['work-file-move-btn','work-file-delete-btn','work-project-duplicate-btn','work-project-delete-btn','work-file-new-btn','work-file-upload-btn','work-project-checkpoint-btn','work-project-export-btn'])fileMenu.append($(id));
    const followModel=document.createElement('select');followModel.id='work-follow-model';followModel.setAttribute('aria-label','Continuation model');const keep=document.createElement('option');keep.value='';keep.textContent='Current model';followModel.append(keep);
    const followEffort=document.createElement('select');followEffort.id='work-follow-effort';followEffort.setAttribute('aria-label','Continuation effort');for(const [value,label] of [['','Current effort'],['off','Off'],['low','Low'],['medium','Medium'],['high','High'],['xhigh','XHigh']]){const option=document.createElement('option');option.value=value;option.textContent=label;followEffort.append(option);}
    $('work-followup-input').before(followModel,followEffort);enhanceSelector(followModel);enhanceSelector(followEffort);
    const followLibrary=document.createElement('button');followLibrary.type='button';followLibrary.className='btn xs';followLibrary.textContent='Library';followLibrary.onclick=()=>$('work-library-btn').click();$('work-followup-input').before(followLibrary);
    const followFiles=document.createElement('input');followFiles.type='file';followFiles.multiple=true;followFiles.hidden=true;const attach=document.createElement('button');attach.type='button';attach.className='btn xs';attach.textContent='+ Files';attach.onclick=()=>followFiles.click();attach.after(followFiles);$('work-followup-input').before(attach,followFiles);followFiles.onchange=async()=>{const form=new FormData();for(const f of followFiles.files)form.append('files',f);try{await Api.request('/api/work/projects/'+workState.activeProjectId+'/upload',{method:'POST',body:form});await Api.post('/api/work/jobs/'+workState.activeJobId+'/followup',{text:'Additional files are now in the workspace: '+[...followFiles.files].map(f=>f.name).join(', ')});await openJob(workState.activeJobId);}catch(e){projectEditor.error(e);}finally{followFiles.value='';}};
    const advanced=document.createElement('details');advanced.className='work-launch-settings';const advancedTitle=document.createElement('summary');advancedTitle.textContent='Settings';advanced.append(advancedTitle);document.querySelector('.work-composer-dock').append(advanced);
    const caps=$('work-model-capabilities')?.closest('details');if(caps)advanced.append(caps);const budgets=document.querySelector('.work-budget-settings');if(budgets)advanced.append(budgets);
    const inspector=$('work-inspector');inspector.style.width=localStorage.getItem('rigel_inspector_width')||'';
    new ResizeObserver(()=>{if(window.innerWidth>900)localStorage.setItem('rigel_inspector_width',inspector.offsetWidth>0?inspector.offsetWidth+'px':localStorage.getItem('rigel_inspector_width')||'420px');}).observe(inspector);
    const publish=document.createElement('button');publish.type='button';publish.className='btn xs';publish.textContent='Save to Library';publish.onclick=async()=>{const path=projectEditor.selectedPath?.()||prompt('Relative file path to publish');if(path)try{await Api.post('/api/library/save',{component:'work_file',source:workState.activeProjectId,path});publish.textContent='Saved to Library';}catch(e){projectEditor.error(e);}};$('work-file-download-btn').after(publish);

    $('work-effort-select').addEventListener('change',updateEffortBudgets);

    $("new-work-btn") && ($("new-work-btn").onclick = showLauncher);
    $("work-back-launch-btn") && ($("work-back-launch-btn").onclick = showLauncher);
    $("work-attach-files-btn") && ($("work-attach-files-btn").onclick = () => $("work-files-input")?.click());
    $("work-attach-dir-btn") && ($("work-attach-dir-btn").onclick = () => $("work-dir-input")?.click());
    $("work-files-input") && ($("work-files-input").onchange = (e) => { addFilesFromInput(e.target.files); e.target.value = ""; });
    $("work-dir-input") && ($("work-dir-input").onchange = (e) => { addFilesFromInput(e.target.files); e.target.value = ""; });
    $("work-import-input") && ($("work-import-input").onchange = async e => {
      const file = e.target.files[0]; if (!file) return;
      const form = new FormData(); form.append('files', file); form.append('name', file.name);
      try { const result = await Api.request('/api/work/projects/import', {method: 'POST', body: form}); await refreshSummary(); selectProject(result.project.id, true); }
      catch(err) { projectEditor.error(err); }
      e.target.value = '';
    });
    $("work-file-upload-btn") && ($("work-file-upload-btn").onclick = () => $("work-editor-upload-input").click());
    $("work-editor-upload-input") && ($("work-editor-upload-input").onchange = async e => {
      const form = new FormData(); for (const file of e.target.files) form.append('files', file, file.webkitRelativePath || file.name);
      try { await Api.request(`/api/work/projects/${workState.activeProjectId}/upload`, {method: 'POST', body: form}); await projectEditor.refresh(); }
      catch(err) { projectEditor.error(err); }
      e.target.value = '';
    });
    $("work-import-btn") && ($("work-import-btn").onclick = () => $("work-import-input")?.click());
    $("work-project-select") && ($("work-project-select").onchange = (e) => selectProject(e.target.value, false));
    $("work-files-shortcut-btn") && ($("work-files-shortcut-btn").onclick = () => {
      workState.inspectorCollapsed=false;
      showActiveWorkspace();
      setWorkTab("files");
    });
    $("work-new-project-btn") && ($("work-new-project-btn").onclick = async () => {
      const name = window.prompt("Project name:");
      if (!name || !name.trim()) return;
      try {
        const res = await Api.post("/api/work/projects", { name: name.trim() });
        await refreshSummary();
        if (res?.project?.id) selectProject(res.project.id, true);
      } catch (err) {
        const banner = $("work-resource-banner");
        if (banner) {
          banner.textContent = err.message;
          banner.classList.remove("hidden");
        }
      }
    });
    $('work-continue-btn').onclick = async () => {
      try {
        $('work-continue-status').textContent = 'Creating continuation…';
        const result = await Api.post(`/api/work/jobs/${encodeURIComponent(workState.activeJobId)}/continue`, {model_id:$('work-continue-model').value, thinking_effort:$('work-effort-select').value});
        $('work-continue-status').textContent = ''; await openJob(result.job.id);
      } catch (error) { $('work-continue-status').textContent = error.message; }
    };
    $("work-start-btn") && ($("work-start-btn").onclick = submitNewJob);
    $("work-prompt-input") && ($("work-prompt-input").onkeydown = (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        submitNewJob();
      }
    });
    $("work-inspector-toggle-btn") && ($("work-inspector-toggle-btn").onclick = () => {
      if(window.innerWidth<=900){setWorkTab(workState.mobileTab==='activity'?workState.desktopTab:'activity');return;}
      workState.inspectorCollapsed = !workState.inspectorCollapsed;
      setWorkTab(workState.desktopTab);
    });
    $("work-inspector-close-btn") && ($("work-inspector-close-btn").onclick = () => {
      workState.inspectorCollapsed = true;
      setWorkTab(window.innerWidth<=900?"activity":workState.desktopTab);
    });
    $("work-pause-btn") && ($("work-pause-btn").onclick = async () => {
      if (!workState.activeJobId) return;
      const res = await Api.post(`/api/work/jobs/${encodeURIComponent(workState.activeJobId)}/pause`, {});
      if (res?.job) { workState.activeJob = res.job; updateJobControls(res.job); }
    });
    $("work-resume-btn") && ($("work-resume-btn").onclick = async () => {
      if (!workState.activeJobId) return;
      await Api.post(`/api/work/jobs/${encodeURIComponent(workState.activeJobId)}/resume`, {});
      await openJob(workState.activeJobId);
    });
    $("work-cancel-btn") && ($("work-cancel-btn").onclick = async () => {
      if (!workState.activeJobId) return;
      const res = await Api.post(`/api/work/jobs/${encodeURIComponent(workState.activeJobId)}/cancel`, {});
      if (res?.job) { workState.activeJob = res.job; updateJobControls(res.job); }
    });
    $("work-followup-send") && ($("work-followup-send").onclick = async () => {
      const inp = $("work-followup-input");
      const val = (inp?.value || "").trim();
      if (!val || !workState.activeJobId) return;
      const response=await Api.post(`/api/work/jobs/${encodeURIComponent(workState.activeJobId)}/followup`, { text: val, model_id:$("work-follow-model").value||null,thinking_effort:$("work-follow-effort").value||null });
      inp.value="";
      await openJob(response.job?.id||workState.activeJobId);
    });
    const runTermCommand = async () => {
      const inp = $("work-term-cmd");
      const cmd = (inp?.value || "").trim();
      if (!cmd) return;
      let pid = workState.activeProjectId || workState.activeJob?.project_id || "";
      if (!pid) {
        const created = await Api.post("/api/work/projects", { name: "Terminal Workspace" });
        pid = created?.project?.id || "";
        if (pid) { await refreshSummary(); selectProject(pid, false); }
      }
      if (!pid) return;
      inp.value = "";
      const out = $("work-term-output");
      if (out) { out.textContent += `[user] $ ${cmd}\n`; out.scrollTop = out.scrollHeight; }
      if ($("work-term-status")) $("work-term-status").textContent = "Running in container…";
      try {
        const response = await fetch(`/api/work/projects/${encodeURIComponent(pid)}/terminal/stream`, {
          method: "POST", credentials: "same-origin",
          headers: { "Content-Type": "application/json", "X-CSRF-Token": Api.csrfToken },
          body: JSON.stringify({ command: cmd, cwd: $("work-term-cwd")?.value || "/workspace" }),
        });
        if (!response.ok) throw new Error(await response.text());
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let pending = "";
        while (true) {
          const { value, done } = await reader.read();
          pending += decoder.decode(value, { stream: !done });
          const lines = pending.split("\n");
          pending = lines.pop();
          for (const line of lines) {
            if (!line.trim()) continue;
            const event = JSON.parse(line);
            if (event.type === "error") throw new Error(event.error);
            if (event.type === "stdout" || event.type === "stderr") {
              if (out) out.textContent = (out.textContent + event.data).slice(-200000);
            } else if (event.type === "result") {
              const r = event.result;
              if (out) out.textContent += `[exit=${r.exit_code} · ${r.duration_ms}ms]\n`;
              if ($("work-term-status")) $("work-term-status").textContent = `Container ${r.container} (${r.network_policy})`;
            }
            if (out) out.scrollTop = out.scrollHeight;
          }
          if (done) break;
        }
      } catch (err) {
        if (out) out.textContent += `ERROR: ${err.message}\n`;
        if ($("work-term-status")) $("work-term-status").textContent = err.message || "Command error";
      }
    };
    $("work-term-run-btn") && ($("work-term-run-btn").onclick = runTermCommand);
    $("work-term-cmd") && ($("work-term-cmd").onkeydown = (e) => {
      if (e.key === "Enter") { e.preventDefault(); runTermCommand(); }
    });
    $("work-term-stop-btn") && ($("work-term-stop-btn").onclick = async () => {
      const pid = workState.activeProjectId || workState.activeJob?.project_id;
      if (pid) await Api.post(`/api/work/projects/${encodeURIComponent(pid)}/terminal/stop`, {});
    });
    $("work-term-clear-btn") && ($("work-term-clear-btn").onclick = () => {
      if ($("work-term-output")) $("work-term-output").textContent = "";
    });
    for (const btn of document.querySelectorAll(".work-tab-btn")) {
      btn.onclick = () => setWorkTab(btn.dataset.workTab);
    }
    window.addEventListener("resize", () => {
      if (state.appMode === "work" && !$("work-active-view")?.classList.contains("hidden")) {
        setWorkTab(window.innerWidth <= 900 ? workState.mobileTab : workState.desktopTab);
      }
    });
  }

  wireWorkEvents();

  return {
    syncModels,
    refreshSummary,
    showLauncher,
    showActiveWorkspace,
    setWorkTab,
    openJob,
    selectProject,
    workState,
    onModeActivated: () => {
      refreshWorkMetadata().catch(projectEditor.error);
      syncModels();
      refreshSummary();
      onModeChanged?.("work");
    },
  };
}
