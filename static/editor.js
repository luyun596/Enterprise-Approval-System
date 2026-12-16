/* 页面负责编辑和预估，正式金额及业务校验以服务端为准。 */
const form = document.getElementById('application-form');
if (form) {
  const kind = form.dataset.kind;
  const data = JSON.parse(document.getElementById('initial-payload').textContent);
  let files = JSON.parse(document.getElementById('initial-files').textContent);
  let dirty = false;
  let uploading = false;
  const el = (tag, props = {}) => Object.assign(document.createElement(tag), props);
  const limits = {name:120, spec:120, unit:20, supplier:120, url:1000,
    purpose:kind === 'travel' ? 3000 : 300, receipt_number:100, no_receipt_reason:300,
    project:300, origin:300, destination:300, companions:300, transport:300};

  function field(parent, key, label, type = 'text', value = '', options = null) {
    const wrap = el('label', {textContent:label});
    let input;
    if (options) {
      input = el('select');
      for (const x of options) input.append(el('option', {value:x, textContent:x}));
    } else {
      input = type === 'textarea' ? el('textarea') : el('input', {type});
    }
    input.dataset.key = key;
    if (type === 'checkbox' || type === 'radio') {
      input.checked = value === true;
      input.className = 'form-check-input ms-2';
      if (type === 'radio') input.name = 'selected-supplier';
    } else {
      input.value = value ?? '';
      input.maxLength = limits[key] || 3000;
      if (type === 'number') {
        input.step = key === 'quantity' ? '0.001' : '0.01';
        input.min = '0';
        input.max = key === 'quantity' ? '999999999.999' : '999999999999.99';
      }
    }
    wrap.append(input);
    parent.append(wrap);
    return input;
  }

  const business = document.getElementById('business-fields');
  const definitions = kind === 'purchase' ? [
    ['reason','采购原因','textarea'], ['expected_date','期望到货日期','date'],
    ['project','所属项目'], ['budget','预算上限','number'],
    ['selection_reason','选择供应商理由','textarea'],
    ['non_lowest_reason','未选最低价的原因（选择非最低价时必填）','textarea'],
    ['single_source_reason','单一来源原因（仅一家报价时必填）','textarea']
  ] : kind === 'travel' ? [
    ['origin','出发地点'], ['destination','目的地'],
    ['start_at','开始时间（北京时间）','datetime-local'],
    ['end_at','结束时间（北京时间）','datetime-local'],
    ['purpose','出差目的','textarea'], ['companions','同行人员（可选）'],
    ['transport','交通方式'], ['budget','费用预算','number'],
    ['zero_reason','零预算说明（预算为零时必填）','textarea']
  ] : [
    ['description','报销说明','textarea'],
    ['independent_reason','独立报销说明（不关联申请时必填）','textarea']
  ];
  for (const [key, label, type] of definitions) field(business, key, label, type, data[key]);

  function read(container) {
    const out = {};
    for (const input of container.querySelectorAll('[data-key]')) {
      out[input.dataset.key] = ['checkbox','radio'].includes(input.type) ? input.checked
        : input.multiple ? [...input.selectedOptions].map(o => Number(o.value)) : input.value;
    }
    return out;
  }

  function refreshSelect(select) {
    const selected = new Set(JSON.parse(select.dataset.values || '[]').map(Number));
    select.replaceChildren();
    for (const f of files) {
      select.append(el('option', {value:f.id, textContent:f.name, selected:selected.has(f.id)}));
    }
    select.onchange = () => {
      select.dataset.values = JSON.stringify([...select.selectedOptions].map(o => Number(o.value)));
    };
  }

  function chooseFiles(parent, values = []) {
    const label = el('label', {textContent:'关联票据 / 报价附件（按住 Ctrl 可多选）'});
    const select = el('select', {multiple:true});
    select.dataset.key = 'files';
    select.dataset.values = JSON.stringify(values);
    label.append(select);
    parent.append(label);
    refreshSelect(select);
  }

  function addRow(type, value = {}) {
    const host = document.getElementById(type === 'quote' ? 'quotes' : 'items');
    const maximum = type === 'quote' ? 20 : 100;
    if (host.children.length >= maximum) {
      alert('最多添加' + maximum + '行。');
      return;
    }
    const card = el('div', {className:'editor-row'});
    const heading = el('div', {className:'page-heading'});
    const title = el('strong');
    heading.append(title);
    const del = el('button', {type:'button', className:'btn btn-sm btn-outline-danger', textContent:'删除本行'});
    del.onclick = () => {
      if (confirm('确认删除此行？')) {
        card.remove();
        dirty = true;
        updateSummary();
      }
    };
    heading.append(del);
    card.append(heading);
    const grid = el('div', {className:'form-grid'});
    card.append(grid);
    if (type === 'quote') {
      for (const [k,l,t] of [
        ['supplier','供应商名称'], ['quoted_date','报价日期','date'],
        ['amount','报价总额','number'], ['basis','报价依据','textarea'],
        ['url','线上购买链接（有链接时须关联图片截图）','url'],
        ['selected','选择此供应商','radio']
      ]) field(grid,k,l,t,value[k]);
      chooseFiles(grid,value.files);
    } else if (kind === 'purchase') {
      for (const [k,l,t] of [
        ['name','物品或服务名称'], ['spec','规格（可选）'], ['quantity','数量','number'],
        ['unit','单位'], ['unit_price','预计单价','number']
      ]) field(grid,k,l,t,value[k]);
      card.append(el('p', {className:'row-amount text-secondary mt-3 mb-0'}));
    } else {
      field(grid,'category','费用类型','text',value.category || '交通',['交通','住宿','餐饮','办公','其他']);
      for (const [k,l,t] of [
        ['occurred_on','发生日期','date'], ['purpose','用途说明'], ['amount','费用金额','number'],
        ['receipt_number','票据号码（可选）'], ['no_receipt','无票支出例外','checkbox'],
        ['no_receipt_reason','无票原因（勾选无票时必填）']
      ]) field(grid,k,l,t,value[k]);
      chooseFiles(grid,value.files);
    }
    host.append(card);
  }

  // 金额按分累加；采购数量按千分位计算，避免常见的0.1+0.2误差。
  function scaled(value, places) {
    if (!/^\d+(\.\d+)?$/.test(value)) return null;
    const [whole, fraction = ''] = value.split('.');
    if (fraction.length > places) return null;
    const result = Number(whole) * 10 ** places + Number(fraction.padEnd(places,'0'));
    return Number.isSafeInteger(result) ? result : null;
  }

  function updateSummary() {
    document.querySelectorAll('#items .editor-row > .page-heading strong').forEach((x,i) => x.textContent = '业务明细 ' + (i+1));
    document.querySelectorAll('#quotes .editor-row > .page-heading strong').forEach((x,i) => x.textContent = '供应商报价 ' + (i+1));
    if (kind === 'travel') {
      const d = read(business);
      const hint = document.getElementById('travel-days');
      if (!d.start_at || !d.end_at) {
        hint.textContent = '填写起止时间后计算自然日天数（含开始和结束日期）。';
      } else if (d.end_at < d.start_at) {
        hint.textContent = '结束时间不得早于开始时间。';
      } else {
        const start = Date.parse(d.start_at.slice(0,10) + 'T00:00:00Z');
        const end = Date.parse(d.end_at.slice(0,10) + 'T00:00:00Z');
        hint.textContent = '出差天数：' + ((end-start)/86400000+1) + ' 天（按自然日，含首尾日期）。';
      }
      return;
    }
    let total = 0;
    let complete = document.querySelectorAll('#items .editor-row').length > 0;
    for (const card of document.querySelectorAll('#items .editor-row')) {
      const d = read(card);
      let amount = scaled(d.amount || '',2);
      if (kind === 'purchase') {
        const quantity = scaled(d.quantity,3);
        const price = scaled(d.unit_price,2);
        const product = quantity === null || price === null ? null : quantity * price;
        amount = product === null || !Number.isSafeInteger(product) ? null : Math.round(product/1000);
        card.querySelector('.row-amount').textContent = amount === null ? '行金额：待填写或提交时计算' : '行金额：¥' + (amount/100).toFixed(2);
      }
      if (amount === null) complete = false;
      else total += amount;
    }
    document.getElementById('live-total').textContent = complete && Number.isSafeInteger(total) ? (total/100).toFixed(2) : '待填写或提交时计算';
    if (kind === 'purchase') {
      const quotes = [...document.querySelectorAll('#quotes .editor-row')].map(read);
      const chosen = quotes.find(q => q.selected);
      const amounts = quotes.map(q => scaled(q.amount,2));
      let message = quotes.length === 1 ? '当前仅一家报价，请填写单一来源原因。' : '请选择一家供应商并填写选择理由。';
      if (chosen && amounts.every(a => a !== null) && scaled(chosen.amount,2) > Math.min(...amounts)) {
        message += ' 当前选择的不是最低报价，须填写原因。';
      }
      document.getElementById('quote-feedback').textContent = message;
    }
  }

  if (kind !== 'travel') {
    const rows = Array.isArray(data.items) ? data.items : Array.from({length:kind === 'purchase' ? 2 : 3},() => ({}));
    for (const value of rows) addRow('item',value);
    document.getElementById('add-item').onclick = () => { addRow('item'); dirty = true; updateSummary(); };
  }
  if (kind === 'purchase') {
    for (const value of (Array.isArray(data.quotes) ? data.quotes : [{},{}])) addRow('quote',value);
    document.getElementById('add-quote').onclick = () => { addRow('quote'); dirty = true; updateSummary(); };
  }

  function showFiles() {
    const ul = document.getElementById('file-bank');
    ul.replaceChildren();
    for (const f of files) {
      const li = el('li');
      li.append(el('a', {textContent:f.name, href:'/attachments/'+f.id+'/preview/', target:'_blank', rel:'noopener'}));
      const button = el('button', {type:'button', className:'btn btn-sm btn-link text-danger', textContent:'删除附件'});
      button.onclick = async () => {
        if (!confirm('确认删除草稿附件？')) return;
        try {
          const response = await fetch('/attachments/'+f.id+'/delete/', {
            method:'POST', headers:{'X-CSRFToken':form.querySelector('[name=csrfmiddlewaretoken]').value}
          });
          if (!response.ok) throw Error('删除失败，状态可能已变化。');
          files = files.filter(x => x.id !== f.id);
          showFiles();
          for (const s of form.querySelectorAll('select[multiple]')) refreshSelect(s);
          dirty = true;
        } catch (e) { alert(e.message); }
      };
      li.append(button);
      ul.append(li);
    }
  }

  document.getElementById('upload-file').onchange = async event => {
    const status = document.getElementById('upload-status');
    const input = event.target;
    uploading = true;
    input.disabled = true;
    form.querySelectorAll('.save-bar button').forEach(b => b.disabled = true);
    try {
      for (const file of input.files) {
        status.textContent = '正在上传 ' + file.name;
        const fd = new FormData();
        fd.append('file',file);
        const response = await fetch(form.dataset.upload, {
          method:'POST', headers:{'X-CSRFToken':form.querySelector('[name=csrfmiddlewaretoken]').value}, body:fd
        });
        const result = await response.json();
        if (!response.ok) throw Error(result.error || '上传失败');
        files.push(result);
        showFiles();
        for (const s of form.querySelectorAll('select[multiple]')) refreshSelect(s);
        status.textContent = '上传完成，请在对应明细中选择附件。';
        dirty = true;
      }
    } catch (e) {
      status.textContent = '上传未完成：' + e.message;
    } finally {
      input.value = '';
      input.disabled = false;
      uploading = false;
      form.querySelectorAll('.save-bar button').forEach(b => b.disabled = false);
    }
  };

  form.addEventListener('input', () => { dirty = true; updateSummary(); });
  form.addEventListener('change', () => { dirty = true; updateSummary(); });
  form.addEventListener('submit', event => {
    if (uploading) {
      event.preventDefault();
      document.getElementById('save-status').textContent = '请等待附件上传结束后再保存。';
      return;
    }
    const out = read(business);
    if (kind !== 'travel') out.items = [...document.querySelectorAll('#items .editor-row')].map(read);
    if (kind === 'purchase') out.quotes = [...document.querySelectorAll('#quotes .editor-row')].map(read);
    document.getElementById('payload').value = JSON.stringify(out);
    document.getElementById('next-page').value = event.submitter?.value || 'edit';
    dirty = false;
    form.querySelectorAll('.save-bar button').forEach(b => b.disabled = true);
    document.getElementById('save-status').textContent = '正在保存…';
  });
  window.addEventListener('beforeunload', event => {
    if (dirty) { event.preventDefault(); event.returnValue = ''; }
  });
  showFiles();
  updateSummary();
}
