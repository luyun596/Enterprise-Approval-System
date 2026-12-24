// 提交前确认，防止同一页面连续点击。服务器仍会核对操作令牌和版本。
for (const form of document.querySelectorAll('form[data-confirm], #decision-form')) {
  form.addEventListener('submit', event => {
    if (form.dataset.busy) {
      event.preventDefault();
      return;
    }
    const button = event.submitter;
    let question = form.dataset.confirm;
    if (form.id === 'decision-form') {
      const action = button?.dataset.decision;
      if (!action) {
        event.preventDefault();
        return;
      }
      const opinion = form.elements.opinion;
      if (action === 'reject' && !opinion.value.trim()) {
        event.preventDefault();
        opinion.focus();
        alert('驳回必须填写原因。');
        return;
      }
      question = action === 'reject' ? '确认驳回此申请？' : '确认批准当前节点？';
    }
    if (!confirm(question)) {
      event.preventDefault();
      return;
    }
    if (form.id === 'decision-form' || form.elements.action_key) {
      if (button?.hasAttribute('formaction')) form.action = button.formAction;
      form.dataset.busy = '1';
      for (const b of form.querySelectorAll('button')) b.disabled = true;
      if (button) {
        button.dataset.label = button.textContent;
        button.textContent = '正在处理…';
      }
    }
  });
}

window.addEventListener('pageshow', () => {
  for (const form of document.querySelectorAll('form[data-busy]')) {
    delete form.dataset.busy;
    for (const button of form.querySelectorAll('button')) {
      button.disabled = false;
      if (button.dataset.label) button.textContent = button.dataset.label;
    }
  }
});

const unread = document.getElementById('unread');
if (unread) {
  // 从本页加载时该用户的最新通知开始，避免切换账号时沿用旧游标。
  let cursor = Number(unread.dataset.cursor);
  let fetching = false;
  const box = document.getElementById('live-notice');

  async function poll() {
    if (document.hidden || fetching) return;
    fetching = true;
    try {
      const response = await fetch(unread.dataset.poll + '?after=' + cursor, {cache:'no-store'});
      if (!response.ok || response.redirected) return;
      const data = await response.json();
      if (String(data.user_id) !== unread.dataset.owner) return;
      unread.textContent = data.unread;
      cursor = data.cursor;
      if (data.rows.length) {
        const link = document.createElement('a');
        link.className = 'alert alert-info d-block';
        if (data.rows.length === 1) {
          const notice = data.rows[0];
          link.href = '/applications/' + notice.application_id + '/';
          link.textContent = notice.title + '，查看详情';
        } else {
          link.href = '/notifications/';
          link.textContent = '收到多条审批消息，查看通知中心';
        }
        box.replaceChildren(link);
      } else if (!data.unread) {
        box.replaceChildren();
      }
    } catch (error) {
      // 网络恢复后继续从上一次成功的游标查询。
    } finally {
      fetching = false;
    }
  }
  poll();
  setInterval(poll, 15000);
  document.addEventListener('visibilitychange', poll);
}
