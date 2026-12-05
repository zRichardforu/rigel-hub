// Accessible searchable model/effort popover, retaining stable backing select IDs.
export function enhanceSelector(select, describe=option=>option.textContent) {
  if(!select)return;
  select.classList.add('selector-backing');select.tabIndex=-1;select.setAttribute('aria-hidden','true');
  const wrap=document.createElement('div');wrap.className='selector-popover';select.after(wrap);
  const trigger=document.createElement('button');trigger.type='button';trigger.className='btn sm selector-trigger';trigger.setAttribute('aria-haspopup','listbox');trigger.setAttribute('aria-expanded','false');
  const menu=document.createElement('div');menu.className='selector-menu hidden';const search=document.createElement('input');search.type='search';search.placeholder='Search';search.setAttribute('aria-label',select.getAttribute('aria-label')||'Search options');const list=document.createElement('div');list.role='listbox';menu.append(search,list);wrap.append(trigger,menu);
  const close=()=>{menu.classList.add('hidden');trigger.setAttribute('aria-expanded','false');};
  function sync(){trigger.textContent=select.selectedOptions[0]?.textContent?.split(' · ')[0]||'Choose model';}
  function render(){list.replaceChildren();for(const option of select.options){const text=describe(option);if(!text.toLowerCase().includes(search.value.toLowerCase()))continue;const row=document.createElement('button');row.type='button';row.role='option';row.setAttribute('aria-selected',String(option.selected));row.textContent=text;row.disabled=option.disabled;row.onclick=()=>{select.value=option.value;select.dispatchEvent(new Event('change',{bubbles:true}));sync();close();trigger.focus();};list.append(row);}}
  trigger.onclick=()=>{const open=menu.classList.contains('hidden');close();if(open){render();menu.classList.remove('hidden');trigger.setAttribute('aria-expanded','true');search.focus();}};
  search.oninput=render;menu.onkeydown=e=>{if(e.key==='Escape'){close();trigger.focus();}if(['ArrowDown','ArrowUp'].includes(e.key)){e.preventDefault();const rows=[...list.querySelectorAll('button:not(:disabled)')];const index=rows.indexOf(document.activeElement);rows[(index+(e.key==='ArrowDown'?1:-1)+rows.length)%rows.length]?.focus();}};
  document.addEventListener('pointerdown',e=>{if(!wrap.contains(e.target))close();});select.addEventListener('change',sync);new MutationObserver(sync).observe(select,{childList:true,subtree:true,characterData:true});sync();
}
