'use strict';
const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => [...root.querySelectorAll(s)];
const escapeHTML = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmt = value => value == null ? '—' : Number(value).toLocaleString('en-US');
const amount = value => value == null ? '—' : Number(value).toLocaleString('en-US', {minimumFractionDigits:2, maximumFractionDigits:2});
const display = value => value == null || value === '' ? '—' : String(value);
const label = key => key.replaceAll('_', ' ');
const stamp = value => new Date(value).toLocaleString([], {month:'short', day:'numeric', hour:'2-digit', minute:'2-digit', second:'2-digit'});
const archiveName = source => source === 'sql' ? 'Royal Archive · SQL' : 'Guild Records · MongoDB';
const numeric = new Set(['Customer_Age','Quantity','Unit_Price','Discount_Percentage','Sales_Amount','Cost_Amount','Profit','Delivery_Days','Customer_Rating','Inventory_Level','Order_Year']);
const immutable = new Set(['Transaction_ID','Sales_Amount','Profit','Order_Year']);
const defaultColumns = ['Transaction_ID','Customer_Name','Product_Name','Sales_Amount','storage_group'];
const ui = {source:'all',page:1,size:20,total:0,view:'ledger',ready:false,paused:false,key:null,detail:null,editing:null,request:0,statusBusy:false,logBusy:false,
  fields:[],columns:[...defaultColumns],sortBy:'Transaction_ID',sortDir:'asc',filters:[],filterDraft:[],columnDraft:[],lastRecords:null};
try {
  const saved = JSON.parse(localStorage.getItem('merchant-ledger-view') || 'null');
  if (Array.isArray(saved?.columns) && saved.columns.length && saved.columns.every(k=>typeof k==='string')) ui.columns=[...new Set(saved.columns)];
  if(typeof saved?.sortBy==='string')ui.sortBy=saved.sortBy;
  if(['asc','desc'].includes(saved?.sortDir))ui.sortDir=saved.sortDir;
} catch { /* Browser storage is optional. */ }
let toastTimer;

async function api(path, options = {}) {
  const response = await fetch('/api' + path, {headers:{'Content-Type':'application/json'}, ...options});
  const data = await response.json();
  if (!response.ok) {
    const detail = typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail);
    throw new Error(detail || `Request failed (${response.status})`);
  }
  return data;
}
function toast(message, error = false) {
  clearTimeout(toastTimer);
  const el = $('#toast');
  el.textContent = message; el.classList.toggle('error', error); el.hidden = false;
  toastTimer = setTimeout(() => {el.hidden = true;}, 6000);
}
function placement(group) {
  return `<span class="pill ${group}">${group === 'both' ? '⚭ Both archives' : group === 'sql' ? 'SQL only' : 'MongoDB only'}</span>`;
}
function statusPill(status) {
  const names = {synced:'Synced',pending:'Pending delivery',failed:'Delivery failed',local:'Local edit'};
  return `<span class="pill ${escapeHTML(status)}">${escapeHTML(names[status] || status)}</span>`;
}
function setView(view) {
  ui.view = view;
  $$('.view').forEach(el => {el.hidden = el.id !== 'view-' + view;});
  $$('.nav-item').forEach(el => el.classList.toggle('active', el.dataset.view === view));
  $('#breadcrumb').textContent = {ledger:'Transaction ledger', archives:'Examine archives', courier:'Courier’s log'}[view];
  if (view === 'archives') loadArchives();
  if (view === 'courier') loadLogs();
}
$$('[data-view]').forEach(button => button.addEventListener('click', () => setView(button.dataset.view)));
$$('[data-browse]').forEach(button => button.addEventListener('click', () => {setSource(button.dataset.browse);setView('ledger');}));
function setSource(source) {
  ui.source = source; ui.page = 1;
  $$('.archive-tabs button').forEach(button => button.classList.toggle('selected', button.dataset.source === source));
  loadRecords();
}
$$('[data-source]').forEach(button => button.addEventListener('click', () => setSource(button.dataset.source)));

async function loadStatus() {
  if (ui.statusBusy) return;
  ui.statusBusy = true;
  try {
    const data = await api('/status');
    const previouslyReady = ui.ready;
    ui.ready = data.ready;
    ui.paused = data.paused;
    for (const source of ['sql','mongo']) {
      $('#' + source + '-dot').classList.toggle('online', !!data.databases[source]?.online);
      $('#' + source + '-dot').title = data.databases[source]?.online ? 'Connected' : (data.databases[source]?.error || 'Disconnected');
    }
    const banner = $('#connection-banner');
    const offline = Object.entries(data.databases).filter(([,db]) => !db.online).map(([source]) => source.toUpperCase());
    banner.hidden = data.ready && !offline.length && !data.error;
    banner.textContent = !data.ready ? 'The archives are getting ready. ' + (data.error || 'Importing the original manifest…') + ' If the databases are offline, start Docker Desktop and run docker compose up --build.' : offline.length ? `${offline.join(' and ')} unavailable. Results may be incomplete; queued deliveries remain stored for retry.` : data.error || '';
    if (data.counts) {
      const c = data.counts;
      $('#stat-total').textContent = fmt(c.sql_only + c.mongo_only + c.shared);
      for (const key of ['sql','mongo','shared']) $('#stat-' + key).textContent = fmt(c[key]);
      $('#stat-sql-only').textContent = fmt(c.sql_only);
      $('#stat-mongo-only').textContent = fmt(c.mongo_only);
    }
    updateCourier();
    if (!previouslyReady && ui.ready) {await loadQueryFields();loadRecords();if(ui.view==='archives')loadArchives();}
  } catch (error) {
    $('#connection-banner').hidden = false;
    $('#connection-banner').textContent = 'The counting house is unreachable. Check that the application is running. ' + error.message;
  } finally {ui.statusBusy = false;}
}

async function loadRecords() {
  const request = ++ui.request;
  const params = new URLSearchParams({source:ui.source, q:$('#search').value.trim(), page:ui.page, size:ui.size,
    year:$('#year').value,category:$('#category').value,group:$('#group').value,
    filters:JSON.stringify(ui.filters),sort_by:ui.sortBy,sort_dir:ui.sortDir});
  $('#records-body').setAttribute('aria-busy','true');
  try {
    const data = await api('/records?' + params);
    if (request !== ui.request) return;
    ui.total = data.total;
    $('#results-warning').hidden = !data.partial;
    $('#results-warning').textContent = data.partial ? 'Partial results: ' + Object.keys(data.errors).map(k=>k.toUpperCase()).join(', ') + ' unavailable. Shared entries may show only one available copy.' : '';
    ui.lastRecords=data.records;
    renderTable(data.records);
    const start = data.total ? (ui.page - 1) * ui.size + 1 : 0;
    $('#result-count').textContent = `${fmt(start)}–${fmt(Math.min(ui.page * ui.size, data.total))} of ${fmt(data.total)} transactions${data.partial ? ' (partial)' : ''} · Amounts as recorded in CSV`;
    $('#page-label').textContent = `Page ${ui.page} of ${Math.max(1,Math.ceil(data.total / ui.size))}`;
    $('#previous').disabled = ui.page <= 1;
    $('#next').disabled = ui.page * ui.size >= data.total;
  } catch (error) {
    if (request !== ui.request) return;
    $('#records-body').innerHTML = `<tr><td colspan="${ui.columns.length+1}" class="empty">${escapeHTML(error.message)}</td></tr>`;
    $('#result-count').textContent = 'Archives unavailable';
  } finally {if(request===ui.request)$('#records-body').removeAttribute('aria-busy');}
}
let searchTimer;
$('#search').addEventListener('input', () => {clearTimeout(searchTimer);searchTimer=setTimeout(()=>{ui.page=1;loadRecords();},300);});
$('#search-form').addEventListener('submit', event => {event.preventDefault();clearTimeout(searchTimer);ui.page=1;loadRecords();});
for (const id of ['year','category','group']) $('#' + id).addEventListener('change',()=>{ui.page=1;loadRecords();});
$('#refresh').addEventListener('click',()=>{loadRecords();loadStatus();});
$('#previous').addEventListener('click',()=>{if(ui.page>1){ui.page--;loadRecords();}});
$('#next').addEventListener('click',()=>{if(ui.page*ui.size<ui.total){ui.page++;loadRecords();}});
document.addEventListener('keydown', event => {if(event.key==='/'&&!['INPUT','TEXTAREA','SELECT'].includes(document.activeElement.tagName)&&!$('#record-dialog').open&&!$('#columns-dialog').open){event.preventDefault();setView('ledger');$('#search').focus();}});

async function loadArchives() {
  try {
    const [schema, status] = await Promise.all([api('/schema'),api('/status')]);
    $('#archive-overview').innerHTML = ['sql','mongo'].map(source=>{
      const db = schema[source];
      const structure = source === 'sql' ? Object.entries(db.tables).map(([table,fields])=>`<details ${table==='transactions'?'open':''}><summary>${escapeHTML(table)} · ${fields.length} columns</summary><table class="schema-table"><tbody>${fields.map(f=>`<tr><td>${escapeHTML(f.name)}</td><td>${escapeHTML(f.type)}</td></tr>`).join('')}</tbody></table></details>`).join('') : Object.entries(db.collections).map(([collection,fields])=>`<details open><summary>${escapeHTML(collection)} collection</summary><pre class="document-example">${fields.map(f=>escapeHTML(f)).join('\n')}</pre></details>`).join('');
      return `<article class="archive-card"><span class="pill ${source}">${db.engine}</span><h2 style="margin-top:16px">${source==='sql'?'Royal Archive':'Guild Records'}</h2><p>Database: <strong>${db.database}</strong> · ${fmt(status.counts?.[source])} sales records</p><p>${source==='sql'?'Structured rows, typed columns, a primary key, and transactional audit events.':'Flexible documents, unique transaction IDs, and a replica set for atomic edits and audit events.'}</p>${structure}</article>`;
    }).join('');
    const report = status.import_report;
    if(report) $('#import-report').innerHTML = `<div class="import-numbers"><div><strong>${fmt(report.csv_rows)}</strong><span>Original CSV rows</span></div><div><strong>${fmt(report.unique_transactions)}</strong><span>Unique transactions</span></div><div><strong>${fmt(report.duplicates_skipped)}</strong><span>Duplicate rows skipped</span></div></div><p>${escapeHTML(report.duplicate_policy)} Blank CSV cells are stored as null. Each third contains ${fmt(report.groups.sql)} unique transactions; shared records count once in the master ledger.</p>`;
  } catch(error) {$('#archive-overview').innerHTML=`<div class="notice">${escapeHTML(error.message)}</div>`;}
}

function eventHTML(event) {
  return `<article class="event-card"><div class="event-top"><div class="event-meta"><strong>${escapeHTML(event.transaction_id)}</strong><span>Version ${event.version}</span><time>${escapeHTML(stamp(event.created_at))}</time></div>${statusPill(event.status)}</div><p class="event-route">${escapeHTML(archiveName(event.source))} ${event.destination ? ' → ' + escapeHTML(archiveName(event.destination)) : ' · Local record'} · ${event.attempts} delivery attempt${event.attempts===1?'':'s'}</p>${event.error?`<p class="error-text">${escapeHTML(event.error)}</p>`:''}<details><summary>${Object.keys(event.changes).length} changed field${Object.keys(event.changes).length===1?'':'s'} · view amendment & delivery history</summary>${Object.entries(event.changes).map(([key,value])=>`<div class="change-row"><span>${escapeHTML(label(key))}</span><span class="change-before">${escapeHTML(display(value.before))}</span><span class="change-after">${escapeHTML(display(value.after))}</span></div>`).join('')}<ol class="history">${event.history.map(h=>`<li><time>${escapeHTML(stamp(h.at))}</time>${escapeHTML(h.message)}</li>`).join('')}</ol><small class="record-sub">Event ${escapeHTML(event.id)}</small></details></article>`;
}
function updateCourier(pending = 0) {
  $('#courier-state').textContent = ui.paused ? 'Courier resting' : pending ? 'Deliveries awaiting confirmation' : 'Courier on duty';
  $('#courier-route').classList.toggle('delivering', !ui.paused && pending > 0);
  $('#toggle-courier').textContent = ui.paused ? 'Resume courier' : 'Pause courier';
  $('#courier-description').textContent = ui.paused ? 'Delivery is paused. Edits are saved safely in their source archive until you resume.' : 'Shared amendments are delivered automatically every two seconds.';
}
async function loadLogs() {
  if (!ui.ready || ui.logBusy) return;
  ui.logBusy = true;
  try {
    const data = await api('/events');
    ui.paused = data.paused;
    const pending = data.events.filter(e=>['pending','failed'].includes(e.status)).length;
    $('#pending-badge').textContent = pending;
    $('#pending-badge').hidden = !pending;
    updateCourier(pending);
    const expanded = new Set($$('#event-list details[open]').map(el=>el.closest('.event-card').dataset.id));
    $('#event-list').innerHTML = data.events.length ? data.events.map(e=>eventHTML(e).replace('class="event-card"',`class="event-card" data-id="${escapeHTML(e.id)}"`)).join('') : '<div class="empty">No amendments yet. Your first edit starts the story.<br>Open a transaction and choose “Amend this copy”.</div>';
    $$('#event-list .event-card').forEach(el=>{if(expanded.has(el.dataset.id))$('details',el).open=true;});
    $('#log-errors').hidden = !Object.keys(data.errors).length;
    $('#log-errors').textContent = 'Some audit records are unavailable: ' + Object.keys(data.errors).join(', ') + '. Existing source events remain stored.';
  } catch(error) {$('#log-errors').hidden=false;$('#log-errors').textContent=error.message;}
  finally {ui.logBusy=false;}
}
$('#toggle-courier').addEventListener('click', async()=>{
  try{const data=await api('/courier',{method:'POST',body:JSON.stringify({paused:!ui.paused})});ui.paused=data.paused;updateCourier();loadLogs();toast(ui.paused?'Courier paused. Amendments remain in the durable outbox.':'Courier resumed. Pending amendments will be delivered.');}catch(error){toast(error.message,true);}
});
$('#retry-courier').addEventListener('click',async()=>{
  const button=$('#retry-courier');button.disabled=true;button.textContent='Delivering…';
  try{await api('/courier/retry',{method:'POST'});await loadLogs();toast('Delivery attempts completed. Check the log for confirmation.');}catch(error){toast(error.message,true);}finally{button.disabled=false;button.textContent='Retry deliveries';}
});

async function openRecord(key, background = false) {
  if(background && ui.editing)return;
  if(!background){ui.key=key;ui.editing=null;$('#detail-title').textContent=key;$('#detail-content').innerHTML='<div class="empty">Opening the archive copies…</div>';if(!$('#record-dialog').open)$('#record-dialog').showModal();}
  try {
    const data=await api('/records/'+encodeURIComponent(key));
    if(ui.key!==key || (background&&ui.editing))return;
    if(background && JSON.stringify(ui.detail)===JSON.stringify(data))return;
    ui.detail=data;
    renderDetail();
  }catch(error){if(!background)$('#detail-content').innerHTML=`<div class="empty">${escapeHTML(error.message)}</div>`;}
}
function renderDetail(){
  const data=ui.detail;
  const first=data.copies.sql || data.copies.mongo;
  const events=data.events;
  const waiting=events.some(e=>['pending','failed'].includes(e.status));
  const syncLabel=Object.keys(data.errors).length?'Cannot verify both archives':waiting?'Amendment awaiting delivery':data.copies_match?'Both archives agree':first?.storage_group==='both'?'Copies differ · investigate delivery':'Stored in one archive';
  $('#detail-content').innerHTML=`<div class="detail-toolbar"><div>${first?placement(first.storage_group):''} <span class="pill ${data.copies_match?'synced':waiting?'pending':'both'}">${escapeHTML(syncLabel)}</span></div><button class="button quiet" id="reload-detail">↻ Compare again</button></div><div class="copy-grid">${['sql','mongo'].map(source=>{
    const copy=data.copies[source],other=data.copies[source==='sql'?'mongo':'sql'];
    if(!copy)return `<section class="copy-card"><h3>${archiveName(source)}</h3><div class="empty">${escapeHTML(data.errors[source]?'Archive unavailable: '+data.errors[source]:'This transaction does not belong to this archive.')}</div></section>`;
    return `<section class="copy-card"><h3>${archiveName(source)}</h3><p class="copy-meta">Version ${copy.version} · Updated ${escapeHTML(stamp(copy.updated_at))}</p><div class="copy-fields">${Object.entries(copy.data).map(([key,value])=>`<div class="copy-field ${other&&JSON.stringify(other.data[key])!==JSON.stringify(value)?'different':''}"><span>${escapeHTML(label(key))}</span><strong>${escapeHTML(display(value))}</strong></div>`).join('')}</div><div class="action-row" style="margin-top:18px"><button class="button primary" data-edit="${source}" ${waiting?'disabled':''}>Amend this copy</button><button class="button quiet" data-json="${source}">View raw record</button></div><pre class="document-example" id="raw-${source}" hidden></pre></section>`;
  }).join('')}</div><div id="edit-container"></div><section class="detail-log"><h3>Delivery history for this transaction</h3>${events.length?events.map(eventHTML).join(''):'<p class="edit-note">No amendments yet. The original entry is version 1.</p>'}</section>`;
  $('#reload-detail').addEventListener('click',()=>openRecord(ui.key));
  $$('[data-edit]').forEach(button=>button.addEventListener('click',()=>startEdit(button.dataset.edit)));
  $$('[data-json]').forEach(button=>button.addEventListener('click',()=>{
    const source=button.dataset.json,el=$('#raw-'+source),copy=data.copies[source];
    el.textContent=JSON.stringify(source==='sql'?{...copy.data,storage_group:copy.storage_group,version:copy.version,updated_at:copy.updated_at}:{_id:copy.id,data:copy.data,storage_group:copy.storage_group,version:copy.version,updated_at:copy.updated_at},null,2);el.hidden=!el.hidden;
  }));
}
function startEdit(source){
  ui.editing=source;
  const copy=ui.detail.copies[source];
  $('#edit-container').innerHTML=`<section class="edit-area"><h3>Amend ${archiveName(source)}</h3><p class="edit-note">${copy.storage_group==='both'?'This edit is saved here first, then delivered to the other archive.':'This is a local-only entry. It will stay in this archive.'} Sales amount and profit recalculate when quantity, price, discount, or total cost changes. Transaction ID stays fixed. Cost amount is the total cost of this transaction; adjust it separately if needed.</p><form id="edit-form"><div class="edit-fields">${Object.entries(copy.data).filter(([key])=>!immutable.has(key)).map(([key,value])=>`<div class="edit-field"><label for="edit-${key}">${escapeHTML(label(key))}</label><input id="edit-${key}" name="${key}" type="${numeric.has(key)?'number':key==='Order_Date'?'date':key==='Order_Time'?'time':'text'}" ${numeric.has(key)?'step="any" min="0"':key==='Order_Time'?'step="1"':'maxlength="500"'} value="${escapeHTML(value??'')}"></div>`).join('')}</div><div class="edit-actions"><span id="edit-error" class="edit-error" role="alert"></span><div class="action-row"><button type="button" class="button" id="cancel-edit">Cancel</button><button class="button primary" id="save-edit" type="submit">Save amendment${copy.storage_group==='both'?' & queue delivery':''}</button></div></div></form></section>`;
  $('#cancel-edit').addEventListener('click',()=>{ui.editing=null;$('#edit-container').innerHTML='';});
  $('#edit-form').addEventListener('submit',async event=>{
    event.preventDefault();
    const changes={};
    for(const [key,value] of new FormData(event.currentTarget)){
      const parsed=numeric.has(key)?(value===''?null:Number(value)):(value.trim()||null);
      if(parsed!==copy.data[key])changes[key]=parsed;
    }
    if(!Object.keys(changes).length){$('#edit-error').textContent='Change at least one field before saving.';return;}
    $('#save-edit').disabled=true;
    try{
      const result=await api('/records/'+encodeURIComponent(ui.key)+'/'+source,{method:'PATCH',body:JSON.stringify({version:copy.version,changes})});
      ui.editing=null;
      toast(result.event.destination?`${source.toUpperCase()} saved. Amendment queued for ${result.event.destination.toUpperCase()}.`:`${source.toUpperCase()} saved. Local-only record amended.`);
      await openRecord(ui.key);loadRecords();loadLogs();
    }catch(error){$('#edit-error').textContent=error.message;$('#save-edit').disabled=false;}
  });
  $('#edit-container').scrollIntoView({behavior:'smooth',block:'start'});
}
$('#close-dialog').addEventListener('click',()=>$('#record-dialog').close());
$('#record-dialog').addEventListener('close',()=>{ui.key=null;ui.editing=null;});
