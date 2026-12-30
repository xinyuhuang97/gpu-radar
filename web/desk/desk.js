'use strict';
const el = id => document.getElementById(id);
function node(tag, text) {
  const n = document.createElement(tag);
  if (text != null) n.textContent = text;
  return n;
}
async function request(path, body) {
  const response = await fetch(path, body ? {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)} : {});
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || '工作台请求失败');
  return data;
}
let options, draft, places = [];
const storageKey = 'gpu-radar-prefs-orca-1';
function summary() {
  const n = options.selected.length;
  el('poll').textContent = (n ? n + ' 个机房' : '全部机房') + ' · 每 ' + options.interval + (current.auto ? ' 秒 · 自动租一台' : ' 秒 · 仅提醒');
}
let current, checking = false, pending = false, stamp, revision = 0;
function estimate() {
  if (!current) return;
  const h = current.hours, rate = Number(el('limit').value);
  el('estimate').textContent = h[0] + '–' + h[1] + ' 小时按限价估算 ¥' + (rate*h[0]).toFixed(2) + '–' + (rate*h[1]).toFixed(2) + '，另计存储等费用';
}
function watch(w) {
  const changed = current && (current.target !== w.target || current.revision !== w.revision);
  if (changed) {
    places = [];
    if (el('drawer').open) el('drawer').close();
  }
  if (!current || w.active || changed) {
    el('limit').value = w.limit.toFixed(2);
    el('cores').value = w.cores;
  }
  if (w.catalog.length && !el('drawer').open) places = w.catalog;
  if (!current || w.active || changed) {
    options = {interval:w.interval, minimum:w.minimum, selected:w.selected, alert:w.alert};
    if (!current && !w.active) {
      try {
        const saved = JSON.parse(localStorage.getItem(storageKey));
        if (saved && saved.target === w.target && Array.isArray(saved.selected)) {
          options = saved;
          el('limit').value = saved.limit;
          el('cores').value = saved.cores;
        }
      } catch {}
    }
  }
  current = w;
  el('target').textContent = w.target + ' × 1';
  el('toggle').textContent = w.active ? (w.auto ? '取消自动租用' : '停止监控') : '开始提醒';
  el('liveMode').textContent = w.auto ? '命中自动租用' : '仅提醒';
  el('liveMode').classList.toggle('paid', w.auto);
  const order = w.order;
  el('receipt').hidden = !order?.id;
  if (order?.id) {
    const state = {pending:'待核实', unknown:'状态未知，请核对平台', accepted:'平台已受理', listed:'已发现新增实例', recheck:'疑似已创建，需核实',manual:'需核对官网弹窗',not_sent:'报价或配置变化，未提交'};
    el('orderDetails').textContent = [new Date(order.at*1000).toLocaleString(), order.model + ' × 1', order.center,
      '提交前报价 ¥' + order.quote.toFixed(2) + '/时', state[order.state], order.instance].filter(Boolean).join(' · ');
  }
  el('toggle').disabled = pending || w.submitting;
  el('limit').disabled = el('cores').disabled = w.active;
  el('note').textContent = w.note;
  el('last').textContent = w.last ? '上次成功 ' + new Date(w.last*1000).toLocaleTimeString() : '';
  el('lamp').classList.toggle('on', w.active && w.note === '监控中');
  summary();
  estimate();
  el('count').textContent = w.active && w.note === '监控中' ? w.rows.length + ' 种配置' : '—';
  el('cards').replaceChildren();
  if (!w.rows.length) {
    const msg = w.auto ? '命中后复核报价并下单，自动停止盯卡。租用后持续计费，需手动释放。' : !w.active ? '启动后查询库存，有符合条件的机器时发送本机提醒。' :
      w.note === '监控中' ? '当前暂无满足全部条件的单卡配置。' : w.note;
    const p = node('p', msg);
    p.className = 'empty';
    el('cards').append(p);
  }
  for (const r of w.rows) {
    const item = node('div'), info = node('div'), link = node('a', '算力市场 ↗');
    item.className = 'offer';
    info.append(node('b', r.center + ' · ' + r.name), node('p', r.cpu + ' vCPU · ' + (r.ram || '未知') + ' GB 内存 · 可创建'));
    link.href = r.url; link.target = '_blank'; link.rel = 'noopener noreferrer';
    item.append(info, node('b', '¥' + r.price.toFixed(2) + ' / 时'));
    if (!w.auto) item.append(link);
    el('cards').append(item);
  }
}
function experiment(x) {
  if (x.error) {
    el('verify').disabled = true;
    el('pin').textContent = '请核查';
    el('phase').textContent = x.error;
    el('stages').replaceChildren();
    el('checks').textContent = '暂停验收';
    stamp = null;
    return;
  }
  const signature = JSON.stringify(x);
  if (signature !== stamp) {
    el('checks').textContent = '核对唯一键与 SHA-256，再独立复核统计和实例 ID。';
    stamp = signature;
  }
  el('title').textContent = x.title;
  el('pin').textContent = '计划已校验 · ' + x.plan_files + ' 份文件';
  const select = el('batch');
  if (JSON.stringify(x.runs) !== select.dataset.runs) {
    select.replaceChildren(new Option('选择结果批次',''), ...x.runs.map(r => new Option(r,r)));
    select.dataset.runs = JSON.stringify(x.runs);
  }
  select.hidden = !x.runs.length;
  select.value = x.run;
  const complete = x.stages.every(s => s.recorded === s.total);
  el('phase').textContent = !x.run ? (x.runs.length ? '请选定批次' : '等待同步 · 暂无本地结果') :
    complete ? '记录齐全 · 仍需验收' : '按已同步的唯一记录计数';
  el('verify').disabled = checking || !complete;
  el('stages').replaceChildren();
  for (const s of x.stages) {
    const item = node('div'), title = node('div'), b = node('b'), bar = node('progress');
    item.className = 'stage';
    b.append(node('small', s.device), s.label);
    title.append(b, node('span', s.done + ' / ' + s.total));
    bar.max = s.total; bar.value = s.done; bar.setAttribute('aria-label', s.label);
    item.append(title, bar);
    if (s.skipped || s.error) item.append(node('p', '跳过 ' + s.skipped + ' · 异常 ' + s.error));
    el('stages').append(item);
  }
}
async function refresh() {
  const rev = ++revision;
  try {
    const data = await request('/api/state?run=' + encodeURIComponent(el('batch').value));
    if (revision !== rev) return;
    watch(data.watch); experiment(data.experiment);
    el('error').textContent = '';
  } catch {
    el('error').textContent = '工作台连接已断开，显示的数据可能已过期。请重新打开 GPU Radar。';
    el('toggle').disabled = el('verify').disabled = true;
    el('cards').replaceChildren();
  }
}
el('toggle').onclick = async () => {
  if (!current.active && ![el('limit'),el('cores')].every(n => n.reportValidity())) return;
  if (!current.active) saveLocal();
  pending = el('toggle').disabled = true;
  try {
    await request(current.active ? '/api/stop' : '/api/start', options);
    await refresh();
  } catch (e) { el('error').textContent = e.message; }
  finally { pending = el('toggle').disabled = false; }
};
el('verify').onclick = async () => {
  const run = el('batch').value;
  checking = el('verify').disabled = el('batch').disabled = true;
  el('checks').textContent = '正在逐文件校验…';
  try {
    const r = await request('/api/verify', {run});
    el('checks').textContent = r.checked + ' 份文件校验通过 · 需核查的跳过或异常 ' + r.exceptions + ' 项 · ' + new Date().toLocaleTimeString();
  } catch(e) { el('checks').textContent = e.message; }
  finally { checking = el('verify').disabled = el('batch').disabled = false; }
};
el('batch').onchange = refresh;
el('limit').oninput = estimate;
refresh();
setInterval(() => { if (!pending && !checking) refresh(); }, 5000);

function saveLocal() {
  Object.assign(options, {target:current.target, limit:el('limit').value, cores:el('cores').value});
  try { localStorage.setItem(storageKey, JSON.stringify(options)); } catch {}
}
function selection() {
  const names = [...draft].map(id => places.find(p => p.id === id)?.name || '#' + id);
  el('chosen').textContent = names.length ? names.join('、') : '当前不限机房';
}
function showPlaces() {
  el('places').replaceChildren();
  for (const p of places) {
    const b = node('button', p.name);
    b.title = p.models.join(' / ');
    b.classList.toggle('here', p.match);
    b.setAttribute('aria-pressed', draft.has(p.id));
    b.onclick = () => {
      el('models').textContent = p.name + ' · ' + (p.models.join(' / ') || '暂未返回卡型');
      if (!current.active && (p.match || draft.has(p.id))) {
        if (draft.has(p.id)) draft.delete(p.id); else draft.add(p.id);
        b.setAttribute('aria-pressed', draft.has(p.id));
        selection();
      }
    };
    el('places').append(b);
  }
  selection();
}
el('settings').onclick = () => {
  if (!current) return;
  draft = new Set(options.selected);
  el('seconds').value = options.interval;
  el('minimum').value = options.minimum;
  el('alert').checked = options.alert;
  el('mode').textContent = current.active ? '正在监控，停止后可修改。' :
    '只看 ' + current.target + ' × 1。绿色机房列有该卡型，可多选。点击灰色机房查看其他卡型。';
  for (const id of ['seconds','minimum','alert','clear','save','load']) el(id).disabled = current.active;
  el('loading').textContent = places.length ? '机房目录仅说明卡型，实际库存见主页。' :
    '通过 Orca 中已登录的算力市场读取。留空将监控全部机房。';
  el('models').textContent = '';
  showPlaces();
  el('drawer').showModal();
};
el('close').onclick = () => el('drawer').close();
el('clear').onclick = () => { draft.clear(); showPlaces(); };
el('load').onclick = async () => {
  el('load').disabled = true;
  el('loading').textContent = '正在查询机房…';
  try {
    places = await request('/api/catalog',{});
    el('loading').textContent = places.length + ' 个机房，' + places.filter(p => p.match).length + ' 个列有目标卡型。实际库存见主页。';
    if (el('drawer').open) showPlaces();
  } catch (e) { el('loading').textContent = e.message; }
  finally { el('load').disabled = current.active; }
};
el('save').onclick = () => {
  if (current.active || !el('seconds').reportValidity() || !el('minimum').reportValidity()) return;
  if (!el('limit').checkValidity() || !el('cores').checkValidity()) {
    el('loading').textContent = '请先返回主页校对整机限价和最低 vCPU。'; return;
  }
  options = {interval:Number(el('seconds').value), minimum:Number(el('minimum').value),
             alert:el('alert').checked, selected:[...draft]};
  saveLocal(); summary(); el('drawer').close();
};
