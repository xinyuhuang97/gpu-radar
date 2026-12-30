"""GPUHome desk with opt-in local rental control. Never start the upstream automation engine."""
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
from . import rental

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


def notify(count, price, target):
    msg = f'{target} × 1 · 智川云有 {count} 种配置，最低 ¥{price:.2f}/时。请在面板核对。'
    message(msg)


def message(msg):
    try:
        subprocess.run(['/usr/bin/osascript', '-e', 'on run argv', '-e',
                        'display notification (item 1 of argv) with title "GPU Radar"',
                        '-e', 'end run', msg],
                       timeout=5, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        pass


def inventory(token):
    def read(path):
        data = rental.request(token, path)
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
    value = re.sub(r'\(?(\d+)GB?\)?$', r'\1G', value)
    return {'509032G': '5090', '409024G': '4090', '309024G': '3090'}.get(value, value)


def gpu_target(name):
    if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 ._()+/-]{0,62}', name):
        raise ValueError('请使用具体的显卡型号')
    name = ' '.join(name.split())
    if not any(c.isdigit() for c in name):
        raise ValueError('请使用具体的显卡型号')
    return 'RTX ' + name if re.fullmatch(r'[2345]0[5-9]0', name) else name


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
                                     sku=str(sku.get('gpu_sku_code') or ''),
                                     cpu=int(vcpu), ram=row['mem_per_gpu_gb'], count=row['nodes_left'],
                                     price=row['price_total'], url=gp.create_url(row)))
            except (TypeError, ValueError, KeyError, OverflowError):
                continue
    return sorted(safe, key=lambda c: (c['price'], -c['cpu'], c['key']))


class Watch:
    def __init__(self, cfg, book=None):
        self.book = book
        self.image = None
        self.submitting = False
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
        self.revision = 0

    def snapshot(self):
        with self.lock:
            return dict(target=self.target, limit=self.limit, cores=self.cores, hours=self.hours,
                        active=not self.event.is_set(), interval=self.interval, note=self.note,
                        rows=self.rows, last=self.last, selected=self.selected, minimum=self.minimum,
                        catalog=self.catalog, alert=self.alert, revision=self.revision,
                        auto=bool(self.image and not self.event.is_set()), image=self.image,
                        submitting=self.submitting, order=self.book.receipt if self.book else {})

    def stop(self):
        with self.lock:
            if self.submitting:
                raise ValueError('已开始提交，请核对结果，停止监控无法撤单')
            self.revision += 1
            self.event.set()
            self.note, self.rows, self.last = '已停止', [], None

    def start(self, limit, cores, selected=None, minimum=1, interval=None, alert=True,
              target=None, replace_revision=None, once=False, image=None, after=None):
        target = gpu_target(self.target if target is None else target)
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
            if self.submitting:
                raise ValueError('正在提交订单，不能变更条件')
            if image is not None:
                if not self.book or type(image) is not int or image <= 0:
                    raise ValueError('请核对镜像与租用权限')
                self.book.check_previous(after)
            if once:
                self.target, self.limit, self.cores = target, limit, cores
                self.selected, self.minimum = selected, minimum
                return
            if not self.event.is_set():
                if type(replace_revision) is not int or replace_revision != self.revision:
                    raise ValueError('已有监控，请确认是否替换当前条件')
                self.event.set()
            if self.target != target:
                self.catalog = []
            self.target = target
            self.image = image
            self.revision += 1
            self.limit, self.cores = limit, cores
            self.selected, self.minimum, self.interval, self.alert = selected, minimum, interval, alert
            self.note = '正在读取钥匙串'
            self.event = threading.Event()
            self.rows, self.last = [], None
            threading.Thread(target=self.poll, args=(self.event,), daemon=True).start()

    def rent(self, token, event, rows):
        with self.lock:
            if event.is_set():
                return
            image, limit, target = self.image, self.limit, self.target
            cores, selected, minimum = self.cores, self.selected, self.minimum
            self.note = '命中，正在复核下单条件'
        try:
            if not rental.public_image(token, image):
                raise ValueError('未找到指定公共镜像，未下单')
            before = rental.instances(token)
            # Use a second inventory response, not the cached SKU or the UI price.
            products = rental.request(token, '/api/v1/products/list')
            again = shortlist(products, {}, target, limit, cores, selected, minimum)
            by_key = {(x['key'], x['sku']): x for x in rows if x['sku']}
            options = [x for x in again if (x['key'], x['sku']) in by_key]
            if not by_key:
                raise ValueError('库存缺少 SKU 编码，未下单')
            if not options:
                with self.lock:
                    if not event.is_set():
                        self.rows, self.note = [], '报价或库存变化，继续监控'
                return
            match = options[0]
            match['center'] = by_key[match['key'], match['sku']]['center']
            with self.lock:
                if event.is_set():
                    return
                self.book.reserve(match, image, limit)
                self.note, self.submitting = '正在提交单台按量订单', True
        except Exception as exc:
            with self.lock:
                if event.is_set():
                    return
                self.note = (str(exc) if type(exc) is ValueError and str(exc).endswith('未下单')
                             else '订单预检失败，未下单')
                event.set()
            message(self.note)
            return
        note = '订单状态待核对，已停止自动下单'
        try:
            record = self.book.submit(token, before)
            note = {'listed':'已在实例列表确认新订单，请检查开机与计费',
                    'accepted':'平台已受理，请核对实例与计费',
                    'recheck':'发现可能对应的新实例，请核对订单'}.get(record['state'], note)
        except Exception:
            pass
        with self.lock:
            self.submitting, self.note, self.rows = False, note, []
            event.set()
        message(f'{target} · {note}')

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
            if not failed and self.image and rows:
                self.rent(token, event, rows)
            elif not failed:
                fresh = [r for r in rows if r['key'] not in previous]
                previous = {r['key'] for r in rows}
                if fresh and self.alert and not event.is_set():
                    notify(len(fresh), fresh[0]['price'], self.target)
            if event.wait(delay):
                return


def server(workflow, port, book=None):
    watch = Watch(workflow.cfg, book)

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
                return self.send(200, {'service': 'gpu-radar-desk', 'watch_api': 2, 'rental_control': book is not None})
            if url.path == '/api/watch':
                return self.send(200, watch.snapshot())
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
                if not isinstance(body, dict):
                    return self.send(400, {})
                if self.path in ('/api/start', '/api/check', '/api/rent'):
                    paid = self.path == '/api/rent'
                    if paid and (not book or not book.authorize(self.headers.get('X-Radar-Key'))):
                        return self.send(403, dict(error='仅接受本机专用租用指令'))
                    if paid and (not body.get('target') or not body.get('image')):
                        return self.send(400, dict(error='缺少型号或公共镜像'))
                    once = self.path == '/api/check'
                    target_watch = Watch(workflow.cfg) if once else watch
                    target_watch.start(float(body['limit']), int(str(body['cores'])), body.get('selected'),
                                       body.get('minimum', 1), body.get('interval'), body.get('alert', True),
                                       body.get('target'), body.get('replace_revision'), once=once,
                                       image=body.get('image') if paid else None, after=body.get('after'))
                    if once:
                        return self.read_inventory(target_watch)
                elif self.path == '/api/catalog':
                    return self.read_inventory(watch, catalog_only=True)
                elif self.path == '/api/stop':
                    watch.stop()
                elif self.path == '/api/verify':
                    return self.send(200, workflow.inspect(body['run'], check=True))
                else:
                    return self.send(404, {})
                self.send(200, watch.snapshot())
            except (csv.Error, OSError, KeyError, TypeError, ValueError, OverflowError) as e:
                self.send(400, dict(error=str(e) if type(e) is ValueError else '请求或校验失败'))

        def read_inventory(self, request_watch, catalog_only=False):
            token = keychain()
            if not token:
                return self.send(400, dict(error='请先用「GPU 凭证」配置钥匙串'))
            try:
                products, centers = inventory(token)
                s = request_watch.snapshot()
                places = catalog(products, centers, s['target'])
                if catalog_only:
                    return self.send(200, places)
                s.update(catalog=places, last=time.time(), note='单次查询完成', alert=False,
                         rows=shortlist(products, centers, s['target'], s['limit'], s['cores'],
                                        s['selected'], s['minimum']))
                return self.send(200, s)
            except Exception:
                return self.send(503, dict(error='查询失败，请检查凭证和网络'))

    httpd = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    if book:
        book.activate()
    return httpd


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('config')
    parser.add_argument('--port', type=int, default=8921)
    parser.add_argument('--rental-dir', type=Path)
    options = parser.parse_args()
    book = rental.RentalBook(options.rental_dir) if options.rental_dir else None
    with server(Workflow(options.config), options.port, book) as httpd:
        httpd.serve_forever()
