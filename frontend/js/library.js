import { renderMarkdownAndMath } from "./render.js";
// Unified Library and the shared exact-version picker. All uploaded text is untrusted.
export function initLibrary({Api, onChatAttach}) {
  const $ = id => document.getElementById(id);
  const el = (tag, text, cls) => {const e=document.createElement(tag); if(text!==undefined)e.textContent=text;if(cls)e.className=cls;return e;};
  const button = (text, run, cls='btn sm') => {const b=el('button',text,cls);b.type='button';b.onclick=()=>Promise.resolve().then(run).catch(error);return b;};
  const view=el('section',undefined,'library-view hidden');view.id='library-view';view.setAttribute('aria-label','Library');
  view.innerHTML=`<header class="library-header"><h2>Library</h2><button class="btn sm" id="library-close">Close</button></header>
  <div class="library-toolbar"><input id="library-search" type="search" placeholder="Search files, tags and indexed text" aria-label="Search Library">
  <select id="library-sort" aria-label="Sort files"><option value="modified">Modified</option><option value="name">Name</option><option value="created">Created</option><option value="size">Size</option><option value="type">Type</option></select>
  <select id="library-filter" aria-label="File filter"><option value="">All files</option><option value="favourite">Favourites</option><option value="trash">Trash</option></select>
  <button class="btn sm" id="library-view-toggle">Grid</button><button class="btn sm" id="library-folder">New folder</button><button class="btn sm primary" id="library-upload">Upload</button><button class="btn sm" id="library-directory">Upload folder</button>
  <input hidden type="file" multiple id="library-file-input"><input hidden type="file" multiple webkitdirectory id="library-dir-input"></div>
  <nav id="library-breadcrumb" aria-label="Library folders"></nav><div class="library-selection" id="library-selection"></div>
  <p id="library-status" role="status" aria-live="polite"></p><div class="library-body"><nav id="library-folders" aria-label="Folders"></nav><div class="library-main"><div id="library-items"></div><button id="library-more" class="btn sm hidden">Load more</button></div><aside id="library-preview" class="hidden" aria-label="File preview"></aside></div><footer id="library-storage"></footer>`;
  document.querySelector('.main')?.append(view) || document.body.append(view);
  let autoSave=false, limits={max_file_bytes:100*1024**2,max_batch_bytes:1024**3};
  const autoLabel=el('label');const autoCheck=el('input');autoCheck.type='checkbox';autoLabel.append(autoCheck,document.createTextNode('Auto-save new Chat artifacts'));$('library-storage').before(autoLabel);autoCheck.onchange=()=>Api.put('/api/library/preferences',{auto_save_chat_artifacts:autoCheck.checked}).then(()=>{autoSave=autoCheck.checked;}).catch(error);
  const filters=el('details');filters.append(el('summary','Filters'));const filterBox=el('div',undefined,'library-toolbar');filters.append(filterBox);$('library-toolbar')?.append(filters)||$('library-search').parentElement.after(filters);
  for(const [key,options] of [['category',['','document','spreadsheet','archive','image','audio','video','text']],['origin',['','user_upload','chat_attachment','chat_generated_artifact','work_generated_artifact','work_project_export','imported_file']],['verification',['','unverified','verified']]]){const select=el('select');select.id='library-filter-'+key;select.setAttribute('aria-label',key);for(const value of options){const o=el('option',value.replaceAll('_',' ')||'Any '+key);o.value=value;select.append(o);}select.onchange=()=>load().catch(error);filterBox.append(select);}
  const tagFilter=el('input');tagFilter.placeholder='Tag';tagFilter.id='library-filter-tag';tagFilter.onchange=()=>load().catch(error);filterBox.append(tagFilter);
  let parent=localStorage.getItem('rigel_library_folder')||null, items=[], selected=new Set(), folders=[], stack=[], picker=null, grid=localStorage.getItem('rigel_library_view')==='grid', xhr=null, offset=0;
  function error(e){$('library-status').textContent=String(e.message||e);}
  async function load(append=false){
    const params=new URLSearchParams({q:$('library-search').value,sort:$('library-sort').value,offset:String(append?offset:0),limit:'100'});
    for(const key of ['category','origin','verification','tag'])if($('library-filter-'+key).value)params.set(key,$('library-filter-'+key).value);
    if(parent)params.set('parent',parent);
    if($('library-filter').value)params.set($('library-filter').value,'true');
    const data=await Api.get('/api/library/items?'+params);items=append?[...items,...data.items]:data.items;offset=items.length;selected.clear();render();
    $('library-more').classList.toggle('hidden',data.items.length<100);
    limits=await Api.get('/api/library/capabilities');
    const stats=await Api.get('/api/library/stats');$('library-storage').textContent=`${stats.files} files · ${bytes(stats.logical_bytes)} logical · ${bytes(stats.physical_bytes)} physical · ${bytes(stats.deduplication_savings)} deduplicated · ${stats.versions} versions`;
    const all=await Api.get('/api/library/items?kind=folder&sort=name&limit=200');folders=all.items;$('library-folders').replaceChildren(button('Recent files',()=>{parent=null;stack=[];return load();}),button('All folders',()=>{parent=null;stack=[];return load();}));
    for(const f of folders)$('library-folders').append(button('▱ '+f.name,()=>enter(f)));
    if(all.items.length===200){const more=button('More folders',async()=>{const page=await Api.get('/api/library/items?kind=folder&sort=name&limit=200&offset='+folders.length);folders.push(...page.items);for(const f of page.items)more.before(button('▱ '+f.name,()=>enter(f)));if(page.items.length<200)more.remove();});$('library-folders').append(more);} 
    localStorage.setItem('rigel_library_folder',parent||'');
  }
  function bytes(n){return n<1024?`${n||0} B`:n<1048576?`${(n/1024).toFixed(1)} KB`:`${(n/1048576).toFixed(1)} MB`;}
  function enter(f){parent=f.id;stack.push(f);$('library-search').value='';return load();}
  function render(){
    const list=$('library-items');list.replaceChildren();list.className=grid?'library-grid':'library-list';
    $('library-breadcrumb').replaceChildren(button('Library',()=>{parent=null;stack=[];return load();}));
    for(let n=0;n<stack.length;n++)$('library-breadcrumb').append(button(stack[n].name,()=>{parent=stack[n].id;stack=stack.slice(0,n+1);return load();}));
    if(!items.length)list.append(el('p','No files here. Upload files or choose a folder.','library-empty'));
    for(const item of items){
      const row=el('article',undefined,'library-file');const check=el('input');check.type='checkbox';check.setAttribute('aria-label','Select '+item.name);check.checked=selected.has(item.id);check.onchange=()=>{check.checked?selected.add(item.id):selected.delete(item.id);selection();};
      const name=button((item.kind==='folder'?'▱ ':'')+item.name,()=>item.kind==='folder'?enter(item):preview(item),'library-file-name');
      row.append(check,name,el('span',item.kind==='folder'?'Folder':`${bytes(item.size)} · ${item.extension||item.mime}`,'library-file-meta'));
      const menu=el('details',undefined,'library-file-menu');menu.append(el('summary','Actions'));const actions=el('div',undefined,'library-menu-actions');
      const update=c=>Api.patch('/api/library/items/'+item.id,c).then(()=>load());
      actions.append(button('Rename',()=>{const name=prompt('Filename',item.name);if(name)return update({name});}),button('Move',()=>move(item)),button(item.favourite?'Unfavourite':'Favourite',()=>update({favourite:!item.favourite})),button('Tags',()=>{const tags=prompt('Tags separated by commas',item.tags.join(', '));if(tags!==null)return update({tags:tags.split(',').map(t=>t.trim()).filter(Boolean)});}));
      if(item.kind==='file')actions.append(button('Copy',()=>{const name=prompt('Copy filename',item.name+' copy');if(name)return Api.post('/api/library/items/'+item.id+'/copy',{name,parent:item.parent}).then(()=>load());}),button('Versions',()=>versions(item)));
      if(item.trashed){actions.append(button('Restore',()=>update({trashed:false})),button('Delete permanently',()=>{if(confirm('Permanently delete '+item.name+'?'))return Api.del('/api/library/items/'+item.id+'?confirmation='+encodeURIComponent(item.name)).then(()=>load());}));}
      else actions.append(button('Move to trash',()=>update({trashed:true})));
      menu.append(actions);row.append(menu);list.append(row);
    }
    selection();
  }
  function selection(){
    const bar=$('library-selection');bar.replaceChildren();if(!selected.size)return;
    bar.append(el('span',selected.size+' selected'),button('Download ZIP',async()=>{const response=await Api.request('/api/library/download-zip',{method:'POST',json:{items:[...selected]}});saveBlob(await response.blob(),'library.zip');}));
    if(picker)bar.append(button('Use selected files',async()=>{const chosen=items.filter(i=>selected.has(i.id)&&i.kind==='file');await picker(chosen);close();},'btn sm primary'));
    else bar.append(button('Trash selected',async()=>{for(const id of selected)await Api.patch('/api/library/items/'+id,{trashed:true});await load();}));
  }
  function saveBlob(blob,name){const url=URL.createObjectURL(blob),a=el('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}
  async function move(item){
    const pane=$('library-preview');pane.classList.remove('hidden');pane.replaceChildren(el('h3','Move '+item.name),button('Close',()=>pane.classList.add('hidden')));
    for(const f of [{id:null,name:'Library root'},...folders])pane.append(button(f.name,()=>Api.patch('/api/library/items/'+item.id,{parent:f.id}).then(()=>{pane.classList.add('hidden');return load();})));
  }
  async function preview(item){
    const pane=$('library-preview');pane.classList.remove('hidden');pane.replaceChildren(button('Close preview',()=>pane.classList.add('hidden')),el('h3',item.name),el('p',`${item.mime} · ${bytes(item.size)} · ${item.verification}`));
    const link=el('a','Download exact version','btn sm');link.href=`/api/library/items/${item.id}/download?version=${item.current_version}`;pane.append(link,button('Version history',()=>versions(item)));
    if(picker)pane.append(button('Use this file',async()=>{await picker([item]);close();}));
    const result=await Api.get(`/api/library/items/${item.id}/preview?version=${item.current_version}`);
    if(result.kind==='text'||result.kind==='document'){
      const pre=el('pre');const code=el('code',result.text);pre.append(code);pane.append(pre);if(window.hljs)window.hljs.highlightElement(code);
      if(item.extension==='.md'&&window.DOMPurify){pane.append(renderMarkdownAndMath(result.text));}
      if(result.kind==='text'&&!result.truncated)pane.append(button('Edit text',()=>{const input=el('textarea');input.value=result.text;input.rows=16;pane.append(input);const editorHost=el('div');pane.append(editorHost);let editor=null;if(window.RigelCodeEditor){input.hidden=true;editor=window.RigelCodeEditor(editorHost,result.text,item.name,()=>{});}pane.append(button('Save new version',async()=>{const form=new FormData();form.append('file',new Blob([editor?editor.value():input.value],{type:item.mime}),item.name);form.append('item',item.id);form.append('expected',item.current_version);await Api.request('/api/library/upload',{method:'POST',body:form});await load();pane.classList.add('hidden');}));}));
    } else if(['image','pdf','audio','video'].includes(result.kind)){
      const media=el(result.kind==='image'?'img':result.kind==='pdf'?'iframe':result.kind);media.src=result.kind==='image'&&result.thumbnail_base64?'data:image/jpeg;base64,'+result.thumbnail_base64:link.href+'&inline=true';media.setAttribute('title',item.name);if(['audio','video'].includes(result.kind))media.controls=true;if(result.kind==='pdf')media.setAttribute('sandbox','');pane.append(media);
    }else if(result.kind==='table'){const table=el('table');for(const row of result.rows){const tr=el('tr');for(const cell of row)tr.append(el('td',cell));table.append(tr);}pane.append(table);}
    else if(result.kind==='archive'){const pre=el('pre',result.entries.map(e=>`${e.name} (${bytes(e.size)})`).join('\n'));pane.append(pre);}
    else pane.append(el('p',result.reason||'Preview unavailable. Download this file to open it.'));
  }
  async function versions(item){
    const pane=$('library-preview');pane.classList.remove('hidden');pane.replaceChildren(el('h3','Versions: '+item.name),button('Close',()=>pane.classList.add('hidden')));
    const data=await Api.get(`/api/library/items/${item.id}/versions`);
    for(const v of data.versions){const row=el('div',undefined,'library-version');const a=el('a',`${new Date(v.created*1000).toLocaleString()} · ${bytes(v.size)}`);a.href=`/api/library/items/${item.id}/download?version=${v.id}`;row.append(a,button('Restore as new version',()=>Api.post(`/api/library/items/${item.id}/restore-version/${v.id}?expected=${item.current_version}`,{}).then(()=>load()).then(()=>preview(items.find(i=>i.id===item.id)))));if(v.id!==item.current_version)row.append(button('Delete historical version',async()=>{if(confirm('Permanently delete this historical version? Referenced versions remain protected.')){await Api.del(`/api/library/items/${item.id}/versions/${v.id}?confirmation=${v.id}`);await versions(item);}}));pane.append(row);}
    if(data.versions.length>1)pane.append(button('Compare latest two',async()=>{const d=await Api.get(`/api/library/items/${item.id}/diff?a=${data.versions[1].id}&b=${data.versions[0].id}`);pane.append(el('pre',d.diff));}));
  }
  async function uploadFiles(files){
    const parents=new Map();let total=0;for(const file of files)total+=file.size;
    if(total>limits.max_batch_bytes)throw new Error('Batch upload exceeds configured limit');
    if([...files].some(file=>file.size>limits.max_file_bytes))throw new Error('A file exceeds the configured size limit');
    for(const file of files){let target=parent;const parts=(file.webkitRelativePath||file.name).split('/');
      for(let n=0;n<parts.length-1;n++){const key=parts.slice(0,n+1).join('/');if(!parents.has(key))parents.set(key,(await Api.post('/api/library/folders',{name:parts[n],parent:target})).id);target=parents.get(key);}
      const form=new FormData();form.append('file',file,parts.at(-1));if(target)form.append('parent',target);
      await new Promise((resolve,reject)=>{xhr=new XMLHttpRequest();xhr.open('POST','/api/library/upload');if(Api.csrfToken)xhr.setRequestHeader('X-CSRF-Token',Api.csrfToken);xhr.upload.onprogress=e=>{$('library-status').textContent=`Uploading ${file.name}: ${e.lengthComputable?Math.round(e.loaded/e.total*100)+'%':bytes(e.loaded)}`;};xhr.onload=()=>xhr.status<300?resolve():reject(new Error(xhr.responseText));xhr.onerror=()=>reject(new Error('Upload failed'));xhr.onabort=()=>reject(new Error('Upload cancelled'));xhr.send(form);});
    }
    xhr=null;$('library-status').textContent='Upload complete';await load();
  }
  function close(){view.classList.add('hidden');localStorage.setItem('rigel_library_open','');picker=null;}
  async function open(callback=null){picker=callback;view.style.zIndex=callback?'110':'';view.classList.remove('hidden');localStorage.setItem('rigel_library_open',callback?'':'1');await load();}
  $('library-close').onclick=close;$('library-upload').onclick=()=>$('library-file-input').click();$('library-directory').onclick=()=>$('library-dir-input').click();
  for(const id of ['library-file-input','library-dir-input'])$(id).onchange=e=>uploadFiles([...e.target.files]).catch(error).finally(()=>{e.target.value='';});
  view.ondragover=e=>e.preventDefault();view.ondrop=e=>{e.preventDefault();uploadFiles([...e.dataTransfer.files]).catch(error);};
  $('library-upload').after(button('Cancel upload',()=>{xhr?.abort();}));
  $('library-folder').onclick=()=>{const name=prompt('Folder name');if(name)Api.post('/api/library/folders',{name,parent}).then(()=>load()).catch(error);};
  let timer;$('library-search').oninput=()=>{clearTimeout(timer);timer=setTimeout(()=>load().catch(error),200);};$('library-sort').onchange=()=>load().catch(error);$('library-filter').onchange=()=>load().catch(error);
  $('library-view-toggle').onclick=()=>{grid=!grid;localStorage.setItem('rigel_library_view',grid?'grid':'list');$('library-view-toggle').textContent=grid?'List':'Grid';render();};$('library-more').onclick=()=>load(true).catch(error);
  document.getElementById('mode-library-btn').onclick=()=>open().catch(error);
  window.addEventListener('rigel-library-pick',e=>open(e.detail).catch(error));
  return {open, openItem:async(id)=>{await open();await preview(await Api.get('/api/library/items/'+id));}, saveArtifact:artifact=>Api.post('/api/library/save',{component:'chat_artifact',source:String(artifact.id)}), autoSaveArtifacts:artifacts=>{if(autoSave)for(const artifact of artifacts)Api.post('/api/library/save',{component:'chat_artifact',source:String(artifact.id)}).catch(error);}, restore:()=>{Api.get('/api/library/preferences').then(p=>{autoSave=p.auto_save_chat_artifacts;autoCheck.checked=autoSave;}).catch(error);if(localStorage.getItem('rigel_library_open'))open().catch(error);}};
}
