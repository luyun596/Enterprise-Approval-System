const designer = document.getElementById('designer');
const fields = document.getElementById('fields');
const nodes = document.getElementById('nodes');
const initial = JSON.parse(document.getElementById('initial-config').textContent);

function renumber(list) {
  Array.from(list.children).forEach((row, i) => {
    row.querySelector('.index').textContent = i + 1;
    if (list === nodes) {
      row.querySelector('.up').disabled = i === 0;
      row.querySelector('.down').disabled = i === list.children.length - 1;
    }
  });
}

function addRow(list, data = {}) {
  const isField = list === fields;
  const template = document.getElementById(isField ? 'field-template' : 'node-template');
  const row = template.content.firstElementChild.cloneNode(true);
  for (const input of row.querySelectorAll('[data-key]')) {
    const key = input.dataset.key;
    if (!(key in data)) continue;
    if (key === 'required') input.checked = data.required;
    else if (key === 'options') input.value = data.options.join('\n');
    else input.value = data[key];
  }
  const select = row.querySelector('select');
  function showOptions() {
    for (const label of row.querySelectorAll('[data-for]')) {
      label.hidden = !label.dataset.for.split(' ').includes(select.value);
    }
  }
  select.onchange = showOptions;
  showOptions();
  row.querySelector('.remove').onclick = () => {
    row.remove();
    renumber(list);
  };
  if (!isField) {
    row.querySelector('.up').onclick = () => {
      list.insertBefore(row, row.previousElementSibling);
      renumber(list);
    };
    row.querySelector('.down').onclick = () => {
      list.insertBefore(row.nextElementSibling, row);
      renumber(list);
    };
  }
  list.appendChild(row);
  renumber(list);
}

function readRows(list) {
  const rows = [];
  for (const row of list.children) {
    const data = {};
    for (const input of row.querySelectorAll('[data-key]')) {
      if (input.closest('[hidden]')) continue;
      data[input.dataset.key] = input.type === 'checkbox' ? input.checked : input.value.trim();
    }
    rows.push(data);
  }
  return JSON.stringify(rows);
}

for (const field of initial.fields || []) addRow(fields, field);
for (const node of initial.nodes || []) addRow(nodes, node);
document.getElementById('add-field').onclick = () => addRow(fields);
document.getElementById('add-node').onclick = () => addRow(nodes);
designer.onsubmit = () => {
  designer.elements.fields.value = readRows(fields);
  designer.elements.nodes.value = readRows(nodes);
};
