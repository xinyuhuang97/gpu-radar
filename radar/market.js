// Only rendered controls and prices. The final click has its own distinct command.
(action, expected) => {
  if (location.origin !== 'https://gpuhome.cc') return {status:'wrong-site'};
  const text = node => node?.innerText?.trim() || '';
  const compact = node => text(node).replace(/\s/g, '');
  const all = selector => Array.from(document.querySelectorAll(selector));
  const visible = node => !!node && node.getClientRects().length > 0 && getComputedStyle(node).visibility === 'visible';
  const enabled = node => visible(node) && !node.disabled && node.getAttribute('aria-disabled') !== 'true';
  const cents = s => {
    const m = s.match(/^[¥￥]\s*(\d+)(?:\.(\d{1,2}))?$/);
    return m ? Number(m[1])*100 + Number((m[2] || '').padEnd(2,'0')) : null;
  };
  const login = location.pathname.startsWith('/auth/') || all('a[href*="/auth/login"]').some(visible);
  if (login) return {status:'login'};
  const consoleLink = all('a').some(a => a.origin === location.origin && a.pathname.startsWith('/console'));
  const blocked = () => all('[role=dialog],.n-modal,.n-dialog,.n-modal-mask').some(visible);
  if (action === 'result') {
    if (all('.n-message--success-type,.n-message--success,.n-notification-main').some(e=>/创建成功|下单成功/.test(text(e)))) return {status:'accepted'};
    if (location.pathname === '/console/instances/list' && document.body.innerText.includes(expected.name)
        && document.body.innerText.includes(expected.center)) return {status:'recheck'};
    return {status:blocked() ? 'manual' : 'loading'};
  }
  if (action === 'cards' || action === 'open') {
    if (location.pathname !== '/market' || location.hash !== '#gpu-radar-watch' || location.search) return {status:'wrong-tab'};
    const active = all('.filter-option-active,.count-option-active').map(compact);
    if (active.join('|') !== '按量计费|全部|全部|1' || !consoleLink) return {status:'loading'};
    const cards = [];
    for (const card of all('.market-card-item')) {
      const heading = card.querySelector('h3');
      const name = text(heading).replace(/\s*\/\s*\d+\s*GB\s*$/i,'');
      const center = text(heading?.nextElementSibling);
      const lines = text(card).split(/\n/).map(x=>x.trim());
      if (!name || !center || !lines.some(s=>/^1\s*[x×]\s*GPU\s*分配$/.test(s))) continue;
      const cpu = Number(lines[lines.indexOf('vCPU')+1]?.match(/^(\d+)\s*核心$/)?.[1]);
      const ram = Number(lines[lines.indexOf('内存')+1]?.match(/^(\d+)\s*GB$/)?.[1]);
      const p = lines.indexOf('按量');
      const price = cents(text(card.querySelector('.market-gradient-text')));
      if (!cpu || p < 0 || !price || price !== cents(lines[p+1]) || lines[p+2] !== '/时') continue;
      const button = card.querySelector('button.market-create-button');
      const available = enabled(button) && compact(button)==='立即创建';
      const row = {name,center,cpu,ram,price,available};
      if (action === 'open' && available && ['name','center','cpu','ram','price'].every(k=>row[k]===expected[k])) {
        if (blocked()) return {status:'manual'};
        button.click();
        return {status:'opened'};
      }
      cards.push(row);
    }
    if (action === 'open') return {status:'gone'};
    const refresh = document.querySelector('.market-refresh-status')?.title || '';
    return cards.length ? {status:'ready',cards,refresh} : {status:'loading'};
  }
  if (location.pathname !== '/market/create-instance' || !consoleLink) return {status:'loading'};
  const q = new URLSearchParams(location.search);
  if (q.get('billing') !== 'pay_as_you_go' || q.get('gpu_count') !== '1' ||
      q.get('gpu_model') !== expected.name || !/^\d+$/.test(q.get('gpu_sku_id')||'') ||
      !/^\d+$/.test(q.get('data_center_id')||'')) return {status:'mismatch'};
  const summary = all('.instance-spec-preview .spec-column').filter(visible);
  const spec = label => text(summary.find(e=>text(e.querySelector('.spec-label'))===label)).split('\n')[1]?.trim();
  if (!summary.length || !spec('地区') || spec('地区')==='未知地区') return {status:'loading'};
  const gpu = spec('GPU型号') || '';
  const model = gpu.replace(/[（(]\d+\s*GB[）)]/i,'').replace(/\s+1\s*卡$/,'').trim();
  const active = all('.filter-button-active').filter(visible).map(compact);
  const expansion = document.querySelector('.disk-expand-checkbox-label input[type=checkbox]');
  const fee = text(document.querySelector('.pricing-row')).match(/配置费用[:：]\s*([¥￥]\s*\d+(?:\.\d{1,2})?)\s*\/\s*时/);
  const price = fee && cents(fee[1]);
  if (!price || !spec('数据盘') || !text(document.querySelector('.image-card-active'))) return {status:'loading'};
  if (blocked()) return {status:'manual'};
  if (price !== expected.price || price > expected.limit) return {status:'gone'};
  if (model !== expected.name || !/\s+1\s*卡$/.test(gpu) || spec('地区') !== expected.center ||
      parseInt(spec('vCPU')) !== expected.cpu || parseInt(spec('内存')) !== expected.ram ||
      active.join('|') !== '按量计费|1|基础镜像' || expansion?.checked || !/^免费\s*\d+\s*GB$/.test(spec('数据盘')) ||
      text(document.querySelector('.image-card-active'))!=='PyTorch')
    return {status:'mismatch'};
  const selector = document.querySelector('.n-base-selection');
  if (text(selector)!==expected.version) {
    if (action !== 'prepare') return {status:'mismatch'};
    if (!visible(selector)) return {status:'loading'};
    const options = all('.n-base-select-option').filter(visible);
    if (options.length) {
      const opt = options.find(x=>text(x)===expected.version);
      if (!enabled(opt)) return {status:'image-missing'};
      opt.click();
    } else selector.click();
    return {status:'loading'};
  }
  const buttons = all('.action-buttons button').filter(b=>enabled(b) && compact(b)==='创建并开机');
  if (buttons.length!==1) return {status:'loading'};
  const sku = q.get('data_center_id') + ':' + q.get('gpu_sku_id');
  if (action==='prepare') return {status:'checked',sku};
  if (action==='purchase' && sku===expected.sku) {
    buttons[0].click();
    return {status:'clicked'};
  }
  return {status:'mismatch'};
}
