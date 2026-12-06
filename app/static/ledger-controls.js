/* Attribute filters, configurable columns, and server-wide sorting. */
const operatorLabels = {
  contains:'contains', not_contains:'does not contain', eq:'equals', neq:'does not equal',
  starts_with:'starts with', ends_with:'ends with', gt:'greater than / after',
  gte:'at least / on or after', lt:'less than / before', lte:'at most / on or before',
  between:'between (inclusive)', is_empty:'is empty', not_empty:'is not empty'
};
const moneyFields = new Set(['Unit_Price','Sales_Amount','Cost_Amount','Profit']);
const metadataFields = new Set(['storage_group','version','updated_at','found_in']);

function saveViewPreferences() {
  try {localStorage.setItem('merchant-ledger-view',JSON.stringify({columns:ui.columns,sortBy:ui.sortBy,sortDir:ui.sortDir}));} catch { /* Optional storage. */ }
}
function fieldDefinition(key) {
  return ui.fields.find(f=>f.key===key) || {key,label:label(key),type:numeric.has(key)?'number':'text'};
}
function fieldOptions(selected) {
  return ui.fields.map(field=>`<option value="${escapeHTML(field.key)}" ${field.key===selected?'selected':''}>${escapeHTML(field.label)}</option>`).join('');
}
async function loadQueryFields() {
  if(ui.fields.length)return;
  try {
    const schema=await api('/schema');
    ui.fields=schema.query_fields;
    const allowed=new Set(ui.fields.map(f=>f.key));
    ui.columns=ui.columns.filter(key=>allowed.has(key));
    if(!ui.columns.length)ui.columns=[...defaultColumns];
    if(!allowed.has(ui.sortBy))ui.sortBy='Transaction_ID';
    $('#sort-field').innerHTML=fieldOptions(ui.sortBy);
    syncSortControls();
    renderFilterRows();
    renderTableHead();
  } catch(error) {toast('Attribute controls could not load: '+error.message,true);}
}
function cellHTML(row,key) {
  if(key==='storage_group')return placement(row.storage_group);
  if(key==='found_in')return escapeHTML(row.found_in.map(s=>s==='sql'?'SQL':'MongoDB').join(' + '));
  const value=metadataFields.has(key)?row[key]:row.data[key];
  if(key==='updated_at'&&value)return escapeHTML(new Date(value).toISOString().replace('T',' ').replace('.000Z','Z'));
  if(moneyFields.has(key))return amount(value);
  if(fieldDefinition(key).type==='number')return fmt(value);
  return escapeHTML(display(value));
}
function renderTableHead() {
  $('#records-head').innerHTML='<tr>'+ui.columns.map(key=>{
    const field=fieldDefinition(key),active=ui.sortBy===key;
    return `<th scope="col" ${field.type==='number'?'class="align-right"':''} aria-sort="${active?(ui.sortDir==='asc'?'ascending':'descending'):'none'}"><button class="column-sort" data-sort-field="${escapeHTML(key)}" aria-label="Sort by ${escapeHTML(field.label)}">${escapeHTML(field.label)}${active?` <small>${ui.sortDir}</small>`:''}</button></th>`;
  }).join('')+'<th scope="col"><span class="sr-only">Inspect</span></th></tr>';
  $$('[data-sort-field]').forEach(button=>button.addEventListener('click',()=>{
    const key=button.dataset.sortField;
    ui.sortDir=ui.sortBy===key&&ui.sortDir==='asc'?'desc':'asc';ui.sortBy=key;
    sortChanged();
  }));
}
function renderTable(rows) {
  renderTableHead();
  $('#records-body').innerHTML=rows.length?rows.map(row=>'<tr>'+ui.columns.map(key=>{
    const classes=[fieldDefinition(key).type==='number'?'align-right amount':'',key==='Transaction_ID'?'record-id':''].filter(Boolean).join(' ');
    return `<td data-column="${escapeHTML(key)}" class="${classes}">${cellHTML(row,key)}</td>`;
  }).join('')+`<td><button class="inspect-button" data-inspect="${escapeHTML(row.id)}" aria-label="Inspect ${escapeHTML(row.id)}">Inspect</button></td></tr>`).join(''):
    `<tr><td colspan="${ui.columns.length+1}" class="empty">No entries match your search.<br>Try different filters, a product, customer, or archive.</td></tr>`;
  $$('[data-inspect]').forEach(button=>button.addEventListener('click',()=>openRecord(button.dataset.inspect)));
}
function syncSortControls() {
  $('#sort-field').value=ui.sortBy;
  $('#sort-direction').textContent=ui.sortDir==='asc'?'Ascending':'Descending';
}
function sortChanged() {
  ui.page=1;syncSortControls();renderTableHead();saveViewPreferences();loadRecords();
}
$('#sort-field').addEventListener('change',()=>{ui.sortBy=$('#sort-field').value;sortChanged();});
$('#sort-direction').addEventListener('click',()=>{ui.sortDir=ui.sortDir==='asc'?'desc':'asc';sortChanged();});

function filterInputHTML(condition,index,upper=false) {
  const field=fieldDefinition(condition.field);
  const type={number:'number',date:'date',time:'time',datetime:'datetime-local'}[field.type]||'text';
  const prop=upper?'upper':'value';
  const description=`${upper?'Upper bound':'Value'} for condition ${index+1}`;
  return `<input class="condition-value" type="${type}" ${type==='number'?'step="any"':type==='time'||type==='datetime-local'?'step="1"':'maxlength="500"'} data-index="${index}" data-prop="${prop}" aria-label="${description}" placeholder="${upper?'Upper bound':'Value'}" value="${escapeHTML(condition[prop]??'')}">`;
}
function renderFilterRows() {
  $('#filter-rows').innerHTML=ui.filterDraft.length?ui.filterDraft.map((condition,index)=>{
    const definition=fieldDefinition(condition.field),noValue=['is_empty','not_empty'].includes(condition.operator);
    return `<div class="condition-row"><select class="condition-field" data-index="${index}" data-prop="field" aria-label="Attribute for condition ${index+1}">${fieldOptions(condition.field)}</select><select class="condition-operator" data-index="${index}" data-prop="operator" aria-label="Operator for condition ${index+1}">${definition.operators.map(op=>`<option value="${op}" ${op===condition.operator?'selected':''}>${operatorLabels[op]}</option>`).join('')}</select><div class="condition-values">${noValue?'<span class="no-value-note">No value needed</span>':filterInputHTML(condition,index)+(condition.operator==='between'?filterInputHTML(condition,index,true):'')}</div><button class="remove-condition" type="button" data-remove-filter="${index}" aria-label="Remove condition ${index+1}">×</button></div>`;
  }).join(''):'<p class="no-conditions">No attribute conditions. Add one to search any field.</p>';
  $$('#filter-rows [data-prop]').forEach(input=>input.addEventListener(input.tagName==='SELECT'?'change':'input',()=>{
    const condition=ui.filterDraft[Number(input.dataset.index)],prop=input.dataset.prop;
    condition[prop]=input.value;
    if(prop==='field'){
      const field=fieldDefinition(input.value);
      condition.operator=field.type==='text'?'contains':'eq';condition.value='';condition.upper='';
      renderFilterRows();
    }else if(prop==='operator')renderFilterRows();
    $('#filter-error').textContent='';
  }));
  $$('[data-remove-filter]').forEach(button=>button.addEventListener('click',()=>{
    ui.filterDraft.splice(Number(button.dataset.removeFilter),1);renderFilterRows();
  }));
  $('#add-filter').disabled=ui.filterDraft.length>=32;
}
$('#add-filter').addEventListener('click',async()=>{
  await loadQueryFields();if(!ui.fields.length)return;
  ui.filterDraft.push({field:'Customer_Name',operator:'contains',value:''});
  renderFilterRows();
  $$('#filter-rows .condition-field').at(-1)?.focus();
});
$('#apply-filters').addEventListener('click',()=>{
  for(let index=0;index<ui.filterDraft.length;index++){
    const c=ui.filterDraft[index];
    if(!['is_empty','not_empty'].includes(c.operator)&&(!String(c.value??'').trim()||(c.operator==='between'&&!String(c.upper??'').trim()))){
      $('#filter-error').textContent=`Enter ${c.operator==='between'?'both bounds':'a value'} for condition ${index+1}.`;return;
    }
    const inputs=$$(`#filter-rows [data-index="${index}"].condition-value`);
    if(inputs.some(el=>!el.checkValidity())){$('#filter-error').textContent=`Check the value for condition ${index+1}.`;return;}
  }
  ui.filters=ui.filterDraft.map(c=>({...c}));ui.page=1;
  $('#filter-count').textContent=ui.filters.length?`(${ui.filters.length} applied)`:'';
  $('#filter-error').textContent='';loadRecords();
});
$('#clear-filters').addEventListener('click',()=>{
  ui.filters=[];ui.filterDraft=[];ui.page=1;$('#filter-count').textContent='';$('#filter-error').textContent='';renderFilterRows();loadRecords();
});

function renderColumnChoices() {
  $('#selected-columns').innerHTML=ui.columnDraft.length?ui.columnDraft.map((key,index)=>`<div class="selected-column"><strong>${escapeHTML(fieldDefinition(key).label)}</strong><div><button type="button" data-move-column="${index}" data-offset="-1" ${index===0?'disabled':''} aria-label="Move ${escapeHTML(fieldDefinition(key).label)} earlier">Earlier</button><button type="button" data-move-column="${index}" data-offset="1" ${index===ui.columnDraft.length-1?'disabled':''} aria-label="Move ${escapeHTML(fieldDefinition(key).label)} later">Later</button><button type="button" data-remove-column="${escapeHTML(key)}" aria-label="Remove ${escapeHTML(fieldDefinition(key).label)} column">×</button></div></div>`).join(''):'<p class="no-conditions">Select at least one column below.</p>';
  const search=$('#column-search').value.trim().toLowerCase();
  const matching=ui.fields.filter(field=>(field.label+' '+field.key).toLowerCase().includes(search));
  $('#available-columns').innerHTML=matching.length?matching.map(field=>`<label class="column-choice"><input type="checkbox" id="pick-${escapeHTML(field.key)}" value="${escapeHTML(field.key)}" ${ui.columnDraft.includes(field.key)?'checked':''}><span>${escapeHTML(field.label)}</span></label>`).join(''):'<p>No attributes match.</p>';
  $$('#available-columns input').forEach(input=>input.addEventListener('change',()=>{
    ui.columnDraft=input.checked?[...ui.columnDraft,input.value]:ui.columnDraft.filter(key=>key!==input.value);
    const id=input.id;renderColumnChoices();document.getElementById(id)?.focus();$('#columns-error').textContent='';
  }));
  $$('[data-move-column]').forEach(button=>button.addEventListener('click',()=>{
    const index=Number(button.dataset.moveColumn),other=index+Number(button.dataset.offset);
    [ui.columnDraft[index],ui.columnDraft[other]]=[ui.columnDraft[other],ui.columnDraft[index]];renderColumnChoices();
  }));
  $$('[data-remove-column]').forEach(button=>button.addEventListener('click',()=>{
    ui.columnDraft=ui.columnDraft.filter(key=>key!==button.dataset.removeColumn);renderColumnChoices();
  }));
}
$('#open-columns').addEventListener('click',async()=>{
  await loadQueryFields();if(!ui.fields.length)return;
  ui.columnDraft=[...ui.columns];$('#column-search').value='';$('#columns-error').textContent='';renderColumnChoices();$('#columns-dialog').showModal();
});
$('#close-columns').addEventListener('click',()=>$('#columns-dialog').close());
$('#column-search').addEventListener('input',renderColumnChoices);
$('#reset-columns').addEventListener('click',()=>{ui.columnDraft=[...defaultColumns];renderColumnChoices();});
$('#apply-columns').addEventListener('click',()=>{
  if(!ui.columnDraft.length){$('#columns-error').textContent='Select at least one column.';return;}
  ui.columns=[...ui.columnDraft];saveViewPreferences();renderTable(ui.lastRecords||[]);$('#columns-dialog').close();
});
renderTableHead();
loadStatus();loadRecords();
setInterval(()=>{loadStatus();if(ui.ready)loadLogs();if(ui.key&&!ui.editing)openRecord(ui.key,true);},4000);
