"""Local read-only GPUHome watchlist. Never start the upstream automation engine."""
import argparse
import csv
import json
import math
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import gpuhome as gp
from .workflow import Workflow

WEB = Path(__file__).resolve().parents[1] / 'web' / 'desk'
ASSETS = {'/': ('index.html', 'text/html'), '/desk.css': ('desk.css', 'text/css'),
          '/desk.js': ('desk.js', 'text/javascript')}


def keychain():
    try:
        result = subprocess.run(
            ['/usr/bin/security', 'find-generic-password', '-s', 'gpu-radar.gpuhome.cc',
             '-a', 'workspace', '-w'], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=15, check=True)
        return result.stdout.decode().strip()
    except (subprocess.SubprocessError, OSError, UnicodeError):
        return ''


def notify(count, price):
    # Only numbers enter the system notification. No provider text or credentials.
    msg = f'智川云有 {count} 个单卡配置符合条件，最低 ¥{price:.2f}/时。请在面板核对。'
    try:
        subprocess.run(['/usr/bin/osascript', '-e',
                        f'display notification "{msg}" with title "GPU Radar"'],
                       timeout=5, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def inventory(token):
    # Do not start browser import, read upstream credentials or follow redirects.
    opener = urllib.request.build_opener(NoRedirect())
    def read(path):
        request = urllib.request.Request(gp.API_ORIGIN + path, headers={
            'Authorization': 'Bearer ' + token, 'Accept': 'application/json',
            'Origin': gp.WEB_ORIGIN, 'Referer': gp.WEB_ORIGIN + '/console/instances/list'})
        with opener.open(request, timeout=15) as response:
            payload = json.load(response)
        if payload.get('code') not in (0, 200, '0', 'Success'):
            if gp._auth_like(payload.get('code'), str(payload.get('msg'))):
                raise gp.GpAuthError('auth')
            raise gp.GpError('api')
        data = payload.get('data')
        if not isinstance(data, list):
            raise gp.GpError('unexpected schema')
        return data
    products = read('/api/v1/products/list')
    try:
        centers = read('/api/v1/data_center/tag?d_type=all')
        mapping = {int(dc['data_center_id']): {'name': str(dc['data_center_name'])}
                   for dc in centers}
    except (OSError, gp.GpError, KeyError, TypeError, ValueError):
        mapping = {}
    return products, mapping


def model_name(name):
    value = re.sub(r'[\s_-]+', '', name.upper())
    value = re.sub(r'^(?:NVIDIA)?(?:GEFORCE)?(?:RTX)?', '', value)
    return re.sub(r'(?<=5090)\(?32GB?\)?$', '', value)


def catalog(products, centers, target):
    models = {dc: set() for dc in centers}
    for product in products:
        for sku in product.get('product_skus') or []:
            try:
                dc = int(sku['datacenter_id'])
            except (KeyError, ValueError, TypeError):
                continue
            name = product.get('gpu_name')
            if dc > 0 and name:
                models.setdefault(dc, set()).add(name)
    return [dict(id=dc, name=centers.get(dc, {}).get('name', f'机房 {dc}'),
                 models=sorted(names), match=any(model_name(m) == model_name(target) for m in names))
            for dc, names in sorted(models.items())]


def shortlist(products, centers, target, limit, cores, selected=(), minimum=1):
    safe = []
    for product in products:
        if model_name(product.get('gpu_name', '')) != model_name(target):
            continue
        for sku in product.get('product_skus') or []:
            # Upstream accepts a minimum GPU count and falls back to 1 if absent.
            # Here unknown quantity, unknown price, and multi-card SKUs all fail closed.
            try:
                qty = float(sku.get('gpu_num', product.get('gpu_num')))
                cents = float(sku['current_price'])
                vcpu = float(sku.get('cpu_per_gpu', product.get('cpu_per_gpu')))
                if not (qty == 1 and 0 < cents <= round(limit * 100)
                        and cents.is_integer() and vcpu.is_integer() and vcpu >= cores
                        and int(sku['gpu_sku_id']) > 0 and int(sku['datacenter_id']) > 0):
                    continue
                filters = dict(datacenters=selected, min_nodes=minimum)
                rows = gp.build_candidates([dict(product, product_skus=[sku])], filters, centers)
                if rows:
                    row = rows[0]
                    safe.append(dict(key=row['key'], name=row['gpu_name'], center=row['dc_name'],
                                     cpu=int(vcpu), ram=row['mem_per_gpu_gb'], count=row['nodes_left'],
                                     price=row['price_total'], url=gp.create_url(row)))
            except (TypeError, ValueError, KeyError, OverflowError):
                continue
    return sorted(safe, key=lambda c: (c['price'], -c['cpu'], c['key']))


class Watch:
    def __init__(self, cfg):
        self.target = cfg['target']
        self.hours = cfg['hours']
        self.cores = int(cfg['min_vcpu'])
        self.limit = float(cfg['max_hourly'])
        self.interval = max(int(cfg['interval']), 10)
        self.selected, self.minimum, self.catalog = [], 1, []
        self.alert = True
        if self.cores < 1 or not 0 < self.limit <= 10000:
            raise ValueError('配置错误')
        self.lock = threading.Lock()
        self.event = threading.Event()
        self.event.set()
        self.note = '未启动'
        self.rows = []
        self.last = None

    def snapshot(self):
        with self.lock:
            return dict(target=self.target, limit=self.limit, cores=self.cores, hours=self.hours,
                        active=not self.event.is_set(), interval=self.interval, note=self.note,
                        rows=self.rows, last=self.last, selected=self.selected, minimum=self.minimum,
                        catalog=self.catalog, alert=self.alert)

    def stop(self):
        with self.lock:
            self.event.set()
            self.note, self.rows, self.last = '已停止', [], None

    def start(self, limit, cores, selected=None, minimum=1, interval=None, alert=True):
        selected = [] if selected is None else selected
        interval = self.interval if interval is None else interval
        if (not isinstance(selected, list) or any(type(i) is not int or i <= 0 for i in selected)
                or type(minimum) is not int or not 1 <= minimum <= 999
                or type(interval) is not int or not 5 <= interval <= 600 or type(alert) is not bool):
            raise ValueError('请核对机房、间隔和库存门槛')
        if not (math.isfinite(limit) and 0.01 <= limit <= 10000 and 1 <= cores <= 256
                and limit == round(limit, 2)):
            raise ValueError('请核对限价和 vCPU 数量')
        with self.lock:
            if not self.event.is_set():
                raise ValueError('请先停止再修改筛选条件')
            self.limit, self.cores = limit, cores
            self.selected, self.minimum, self.interval, self.alert = selected, minimum, interval, alert
            self.note = '正在读取钥匙串'
            self.event = threading.Event()
            self.rows, self.last = [], None
            threading.Thread(target=self.poll, args=(self.event,), daemon=True).start()

    def poll(self, event):
        token = keychain()
        if not token:
            with self.lock:
                if not event.is_set():
                    self.note = '未读取到凭证，请先配置钥匙串'
                    event.set()
            return
        previous = set()
        delay = self.interval
        while not event.is_set():
            failed = auth = False
            rows = []
            try:
                products, centers = inventory(token)
                places = catalog(products, centers, self.target)
                rows = shortlist(products, centers, self.target, self.limit, self.cores,
                                 self.selected, self.minimum)
            except urllib.error.HTTPError as e:
                failed, auth = True, e.code in (401, 403)
            except gp.GpAuthError:
                failed = auth = True
            except Exception:
                # Never put provider responses or request headers in UI, logs or notifications.
                failed = True
            with self.lock:
                if event.is_set():
                    return
                self.rows = rows
                if auth:
                    self.note = '认证失败，请更新钥匙串后再启动'
                    event.set()
                    return
                if failed:
                    delay = min(600, max(30, delay * 2))
                    self.note = f'查询失败，{delay} 秒后重试'
                else:
                    self.catalog = places
                    delay = self.interval
                    self.last = time.time()
                    self.note = '监控中'
            if not failed:
                fresh = [r for r in rows if r['key'] not in previous]
                previous = {r['key'] for r in rows}
                if fresh and self.alert and not event.is_set():
                    notify(len(fresh), fresh[0]['price'])
            if event.wait(delay):
                return


def server(workflow, port):
    watch = Watch(workflow.cfg)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, status, content, mime='application/json'):
            if mime == 'application/json':
                content = json.dumps(content, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', mime + '; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(content)))
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy',
                             "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(content)

        def allowed(self):
            host = f'127.0.0.1:{self.server.server_port}'
            return (self.headers.get('Host') == host and
                    self.headers.get('Origin', '' if self.command == 'POST' else 'http://' + host)
                    == 'http://' + host)

        def do_GET(self):
            if not self.allowed():
                return self.send(403, {})
            url = urllib.parse.urlsplit(self.path)
            if url.path in ASSETS:
                name, mime = ASSETS[url.path]
                return self.send(200, (WEB / name).read_bytes(), mime)
            if url.path == '/health':
                return self.send(200, {'service': 'gpu-radar-desk'})
            if url.path == '/api/state':
                run = urllib.parse.parse_qs(url.query).get('run', [None])[0]
                try:
                    data = workflow.inspect(run)
                except (csv.Error, OSError, ValueError) as e:
                    data = dict(error=str(e) if type(e) is ValueError else '请检查清单或账本')
                return self.send(200, dict(watch=watch.snapshot(), experiment=data))
            self.send(404, {})

        def do_POST(self):
            if not self.allowed() or self.headers.get_content_type() != 'application/json':
                return self.send(403, {})
            try:
                n = int(self.headers.get('Content-Length', 0))
                if not 1 <= n <= 4096:
                    return self.send(400, {})
                body = json.loads(self.rfile.read(n))
                if self.path == '/api/start':
                    watch.start(float(body['limit']), int(str(body['cores'])), body.get('selected'),
                                body.get('minimum', 1), body.get('interval'), body.get('alert', True))
                elif self.path == '/api/catalog':
                    token = keychain()
                    if not token:
                        return self.send(400, dict(error='请先用「GPU 凭证」配置钥匙串'))
                    try:
                        return self.send(200, catalog(*inventory(token), watch.target))
                    except Exception:
                        return self.send(503, dict(error='机房查询失败，请检查凭证和网络'))
                elif self.path == '/api/stop':
                    watch.stop()
                elif self.path == '/api/verify':
                    return self.send(200, workflow.inspect(body['run'], check=True))
                else:
                    return self.send(404, {})
                self.send(200, watch.snapshot())
            except (csv.Error, OSError, KeyError, TypeError, ValueError, OverflowError) as e:
                self.send(400, dict(error=str(e) if type(e) is ValueError else '请求或校验失败'))

    return ThreadingHTTPServer(('127.0.0.1', port), Handler)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('config')
    parser.add_argument('--port', type=int, default=8921)
    options = parser.parse_args()
    with server(Workflow(options.config), options.port) as httpd:
        httpd.serve_forever()
