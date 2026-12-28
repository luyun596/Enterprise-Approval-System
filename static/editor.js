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
      out[input.dataset.key] = ['checkbox','radio'].includes(input.type) ? input.checked : input.value;
    }
    const choices = container.querySelector('.file-choices');
    if (choices) out.files = selectedFiles(choices);
    return out;
  }

  function selectedFiles(box) {
    return [...box.querySelectorAll('input:checked')].map(input => Number(input.value));
  }

  function renderChoices(box, values) {
    box.replaceChildren(el('legend', {textContent:kind === 'purchase' ? '报价附件（可多选）' : '本行票据（可多选）'}));
    if (!files.length) box.append(el('small', {textContent:'请先在附件管理中上传文件。'}));
    for (const f of files) {
      const label = el('label', {className:'text-break'});
      const input = el('input', {type:'checkbox', value:f.id, checked:values.includes(f.id)});
      label.append(input, ' ' + f.name);
      box.append(label);
    }
  }

  function chooseFiles(parent, values = []) {
    const box = el('fieldset', {className:'file-choices full'});
    parent.append(box);
    renderChoices(box, values);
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

  const uploadInput = document.getElementById('upload-file');
  const uploadStatus = document.getElementById('upload-status');
  const retryList = document.getElementById('retry-list');
  const version = form.elements.version;

  function setBusy(busy) {
    uploading = busy;
    uploadInput.disabled = busy;
    for (const button of form.querySelectorAll('.save-bar button, #file-bank button, #retry-list button')) {
      button.disabled = busy;
    }
  }

  async function changeFile(url, file) {
    const body = new FormData();
    if (file) body.append('file', file);
    body.append('version', version.value);
    const response = await fetch(url, {
      method:'POST', headers:{'X-CSRFToken':form.elements.csrfmiddlewaretoken.value}, body
    });
    if (response.redirected) throw Error('请重新登录后再操作。');
    if (!response.headers.get('content-type')?.includes('application/json')) {
      throw Error('操作未完成，请刷新页面并确认申请状态。');
    }
    const result = await response.json();
    if (!response.ok) throw Error(result.error);
    version.value = result.version;
    return result;
  }

  function showFiles() {
    const ul = document.getElementById('file-bank');
    ul.replaceChildren();
    const bytes = files.reduce((n, f) => n + f.size, 0);
    document.getElementById('file-quota').textContent =
      '已上传 ' + files.length + ' / 20 个文件，共 ' + (bytes / 1048576).toFixed(2) + ' / 50 MiB';
    for (const f of files) {
      const li = el('li', {className:'text-break'});
      li.append(el('a', {textContent:f.name, href:'/attachments/'+f.id+'/preview/', target:'_blank', rel:'noopener'}));
      li.append(el('a', {textContent:'下载', className:'ms-3', href:'/attachments/'+f.id+'/download/'}));
      const button = el('button', {type:'button', disabled:uploading, className:'btn btn-sm btn-link text-danger', textContent:'删除附件'});
      button.onclick = async () => {
        if (!confirm('删除附件将同时解除明细关联，确认删除？')) return;
        setBusy(true);
        try {
          await changeFile('/attachments/'+f.id+'/delete/');
          files = files.filter(x => x.id !== f.id);
          showFiles();
          uploadStatus.textContent = '已删除附件。';
        } catch (error) {
          uploadStatus.textContent = '删除失败，' + error.message;
        } finally {
          setBusy(false);
        }
      };
      li.append(button);
      ul.append(li);
    }
    for (const box of form.querySelectorAll('.file-choices')) renderChoices(box, selectedFiles(box));
  }

  async function uploadFiles(batch) {
    setBusy(true);
    let failed = 0;
    for (const file of batch) {
      uploadStatus.textContent = '正在上传 ' + file.name;
      try {
        const result = await changeFile(form.dataset.upload, file);
        files.push(result);
        showFiles();
      } catch (error) {
        failed++;
        const item = el('li', {className:'text-danger text-break', textContent:file.name + '：' + error.message});
        const retry = el('button', {type:'button', disabled:true, className:'btn btn-sm btn-link', textContent:'重试'});
        retry.onclick = () => { item.remove(); uploadFiles([file]); };
        item.append(retry);
        retryList.append(item);
      }
    }
    uploadStatus.textContent = '本次上传成功 ' + (batch.length - failed) + ' 个，失败 ' + failed + ' 个。';
    if (kind !== 'travel' && batch.length > failed) uploadStatus.textContent += '请在相应明细中勾选附件。';
    setBusy(false);
  }

  uploadInput.onchange = () => {
    const batch = [...uploadInput.files];
    uploadInput.value = '';
    if (batch.length) uploadFiles(batch);
  };

  form.addEventListener('input', event => { if (event.target !== uploadInput) dirty = true; updateSummary(); });
  form.addEventListener('change', event => { if (event.target !== uploadInput) dirty = true; updateSummary(); });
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
