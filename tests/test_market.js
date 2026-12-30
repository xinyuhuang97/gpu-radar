// Offline checkout fixture. No browser, accounts or network.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const code = fs.readFileSync(require.resolve('../radar/market.js'), 'utf8');
const expected = {name:'RTX 5090', cpu:8, ram:64, center:'机房', price:218, limit:218,
                  sku:'1:2', version:'2.8.0-CUDA12.8-Py3.11-Ubuntu22'};
function checkout(change={}) {
  let clicks = 0;
  const node = (innerText, props={}) => ({
    innerText, getClientRects:()=>[1], getAttribute:()=>null, ...props
  });
  const spec = {地区:'机房', GPU型号:'RTX 5090 (32GB) 1 卡', vCPU:'8 核心',
                内存:'64 GB', 数据盘:'免费 50 GB', ...change.spec};
  const location = new URL('https://gpuhome.cc/market/create-instance?billing=pay_as_you_go&gpu_count=1&gpu_model=RTX+5090&data_center_id=1&gpu_sku_id=2');
  for (const [key,value] of Object.entries(change.query || {})) location.searchParams.set(key,value);
  const controls = {
    'a': [new URL('https://gpuhome.cc/console')],
    '.instance-spec-preview .spec-column': Object.entries(spec).map(([k,v])=>
      node(k+'\n'+v,{querySelector:()=>node(k)})),
    '.filter-button-active':['按量计费','1','基础镜像'].map(x=>node(x)),
    '.disk-expand-checkbox-label input[type=checkbox]':[node('',{checked:!!change.expand})],
    '.pricing-row':[node('配置费用：¥'+(change.price || '2.18')+' / 时')],
    '.image-card-active':[node('PyTorch')],
    '.n-base-selection':[node(change.version || expected.version)],
    '.action-buttons button':[node('创建并开机',{disabled:change.disabled, click:()=>clicks++})]
  };
  const document = {querySelectorAll:key=>controls[key] || [], querySelector:key=>controls[key]?.[0]};
  const handle = vm.runInNewContext(code,{location,document,URLSearchParams,getComputedStyle:()=>({visibility:'visible'})});
  const result = handle(change.action || 'purchase',{...expected,...change.expected});
  return [result.status, clicks];
}
test('preparation never submits; matched purchase clicks exactly once',()=>{
  assert.deepEqual(checkout({action:'prepare'}),['checked',0]);
  assert.deepEqual(checkout(),['clicked',1]);
});
test('checkout fails closed on any changed order details',()=>{
  for (const change of [{price:'2.19'},{price:'2.17'},{expected:{limit:217}},{query:{gpu_count:2}},
    {query:{billing:'monthly'}},{query:{gpu_sku_id:3}},{query:{gpu_model:'RTX 5090D'}},
    {spec:{GPU型号:'RTX 5090D 1 卡'}},{spec:{地区:'其他'}},{spec:{vCPU:'4 核心'}},{spec:{内存:'16 GB'}},
    {spec:{数据盘:'100 GB'}},{expand:true},{version:'other'},{disabled:true}]) {
    assert.equal(checkout(change)[1],0,JSON.stringify(change));
  }
});
