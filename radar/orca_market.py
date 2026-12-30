"""GPUHome controls in a dedicated, signed-in Orca browser tab."""
import json
import os
import subprocess
import threading
import time
import zlib
from pathlib import Path

ORIGIN = 'https://gpuhome.cc'
MARKET = ORIGIN + '/market#gpu-radar-watch'
CONSOLE = ORIGIN + '/console/instances/list'
# The former desk used upstream preset 11. Match the visible version on the site.
IMAGE = '2.8.0-CUDA12.8-Py3.11-Ubuntu22'
JS = Path(__file__).with_name('market.js').read_text()
LOCK = threading.RLock()


class LoginRequired(Exception):
    pass


class BrowserError(Exception):
    pass


def cli(*args):
    exe = os.environ.get('ORCA_CLI_COMMAND') or '/Applications/Orca.app/Contents/Resources/bin/orca'
    proc = subprocess.run([exe,'browser',*args,'--json'], stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, timeout=25)
    result = json.loads(proc.stdout)
    if not result.get('ok'):
        raise BrowserError('Orca 操作失败')
    return result['result']


def workspace():
    return os.environ.get('GPU_RADAR_WORKTREE', 'active')


def tab(url, focus=False):
    tabs = cli('tab','list','--worktree',workspace())['tabs']
    for entry in tabs:
        if entry.get('url') == url and entry.get('browserPageId'):
            page = entry['browserPageId']
            if focus or not entry.get('loaded', True):
                cli('tab','switch','--page',page,*(['--focus'] if focus else []))
            return page
    return cli('tab','create','--url',url,'--worktree',workspace(),
               *(['--focus'] if focus else []))['browserPageId']


def evaluate(page, action, expected=None):
    expr = '(%s)(%s,%s)' % (JS, json.dumps(action), json.dumps(expected or {}))
    value = cli('eval','--page',page,'--expression',expr)['result']
    data = json.loads(value) if isinstance(value,str) else value
    if data['status'] == 'login':
        raise LoginRequired()
    return data


def wait_for(page, action, expected=None, timeout=10):
    deadline = time.monotonic() + timeout
    while True:
        result = evaluate(page, action, expected)
        if result['status'] != 'loading' or time.monotonic() >= deadline:
            return result
        time.sleep(.28)


def rows(cards):
    # Local identifiers only. The actual SKU is read from the configuration page.
    products, centers, seen = [], {}, set()
    for item in cards:
        name, center = item['name'], item['center']
        if not name or not center or not all(type(item[k]) is int and item[k]>0 for k in ('cpu','ram','price')):
            continue
        code = json.dumps([center, name, item['cpu'], item['ram']], ensure_ascii=False)
        dc = zlib.crc32(center.encode()) + 1
        local = zlib.crc32(code.encode()) + 1
        if dc in centers and centers[dc]['name'] != center:
            raise BrowserError('机房标识冲突')
        centers[dc] = {'name':center}
        if (dc, local) in seen:
            continue
        seen.add((dc,local))
        sku = dict(gpu_num=1, gpu_sku_id=local, gpu_sku_code=f'ui-{local}', datacenter_id=dc,
                   cpu_per_gpu=item['cpu'], mem_per_gpu=item['ram']*2**30, current_price=item['price'],
                   nodes_left=1 if item['available'] is True else 0)
        products.append(dict(gpu_name=name, product_skus=[sku]))
    if not products:
        raise BrowserError('未读到市场卡片')
    return products, centers


class Market:
    def __init__(self):
        self.page = None
        self.last_load = 0

    def inventory(self):
        with LOCK:
            try:
                if not self.page:
                    self.page = tab(MARKET)
                    self.last_load = time.monotonic()
                result = wait_for(self.page,'cards')
                if result['status'] != 'ready':
                    raise BrowserError('库存页面不可用')
                # A suspended background tab may stop ticking. Periodically obtain a new page.
                if time.monotonic() - self.last_load > (180 if result['refresh'] else 30):
                    cli('reload','--page',self.page,'--expect-url',MARKET)
                    self.last_load = time.monotonic()
                    result = wait_for(self.page,'cards')
                    if result['status'] != 'ready':
                        raise BrowserError('库存页面未刷新')
                return rows(result['cards'])
            except Exception:
                self.page = None
                raise

    def prepare(self, candidate, limit, image):
        if image != 11:
            raise ValueError('当前只支持已验证的基础镜像，未下单')
        expected = dict(name=candidate['name'], center=candidate['center'], cpu=candidate['cpu'],
                        ram=candidate['ram'], price=round(candidate['price']*100),
                        limit=round(limit*100), version=IMAGE)
        if expected['price'] > expected['limit'] or not self.page:
            return None
        page = self.page
        opened = evaluate(page,'open',expected)
        if opened['status'] == 'gone':
            return None
        if opened['status'] != 'opened':
            raise BrowserError('无法核对配置页')
        self.page = None
        result = wait_for(page,'prepare',expected,timeout=14)
        if result['status'] == 'gone':
            return None
        if result['status'] != 'checked':
            raise ValueError('请检查智川云配置页、镜像和报价，未下单')
        return page, dict(expected,sku=result['sku'])


def purchase(prepared):
    page, expected = prepared
    result = evaluate(page,'purchase',expected)
    if result['status'] != 'clicked':
        return 'not_sent'
    reply = wait_for(page,'result',expected,timeout=12)
    return reply['status'] if reply['status'] in ('accepted','recheck','manual') else 'unknown'


market = Market()

if __name__ == '__main__':
    tab(CONSOLE,focus=True)
