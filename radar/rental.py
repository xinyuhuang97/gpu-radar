"""One local authorization, one single-card GPUHome pay-as-you-go order."""
import json
import os
import re
import secrets
import time
import urllib.request
from pathlib import Path

from . import gpuhome as gp


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def request(token, path, payload=None):
    req = urllib.request.Request(gp.API_ORIGIN + path, headers={
        'Authorization': 'Bearer ' + token, 'Accept': 'application/json',
        'Content-Type': 'application/json', 'Origin': gp.WEB_ORIGIN,
        'Referer': gp.WEB_ORIGIN + '/console/instances/list'},
        data=json.dumps(payload).encode() if payload is not None else None)
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=15) as response:
        result = json.load(response)
    if result.get('code') not in (0, 200, '0', 'Success'):
        if gp._auth_like(result.get('code'), str(result.get('msg'))):
            raise gp.GpAuthError('auth')
        raise gp.GpError('api')
    return result.get('data')


def public_image(token, image_id):
    catalog = request(token, '/api/v1/images/public/display_list')
    return any(str(v.get('image_id')) == str(image_id) for group in catalog
               for v in group.get('display_versions', []))


def instances(token):
    result = request(token, '/api/v1/jupyter/list_notebook?page_no=1&page_size=100')
    rows = result['dataList']
    if not isinstance(rows, list):
        raise ValueError('无法确认已有实例')
    return {str(x.get('instance_uuid') or x.get('instance_id')): x for x in rows
            if x.get('instance_uuid') or x.get('instance_id')}


def create(token, sku, image):
    # This endpoint has no quoted-price lock. Verify the quote immediately before calling.
    return request(token, '/api/v1/order/create', {
        'product_sku_code':sku, 'pay_type':'usetime', 'gpu_num':1,
        'image_id':image, 'self_image_id':0,
    })


def read_receipt_id(result):
    if not isinstance(result, dict):
        return ''
    return str(result.get('instance_uuid') or result.get('webide_instance_uuid')
               or result.get('instance_id') or '')


class RentalBook:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        if (self.folder.is_symlink() or self.folder.stat().st_uid != os.getuid()
                or self.folder.stat().st_mode & 0o077):
            raise PermissionError('需要当前用户独享的订单目录')
        self.path = self.folder / 'order.json'
        self.receipt = json.loads(self.path.read_text()) if self.path.exists() else {}
        self.key = secrets.token_hex(32)

    def activate(self):
        # Publish only after successfully binding the loopback port.
        self.write(self.folder / 'control.key', self.key)

    def write(self, path, text):
        tmp = path.with_suffix('.' + secrets.token_hex(8) + '.tmp')
        with tmp.open('x', encoding='utf-8') as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(path)

    def authorize(self, header):
        return bool(header and secrets.compare_digest(self.key.encode(), header.encode()))

    def check_previous(self, after):
        if self.receipt and after != self.receipt.get('id'):
            raise ValueError('已有下单记录，请先核对上次结果，避免重复租用')

    def reserve(self, row, image, limit):
        if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', row['sku']):
            raise ValueError('缺少明确的 SKU 编码')
        self.receipt = dict(id=secrets.token_hex(8), at=time.time(), state='pending',
                            model=row['name'], center=row['center'], sku=row['sku'],
                            quote=row['price'], limit=limit, image=image, instance='')
        self.write(self.path, json.dumps(self.receipt))

    def submit(self, token, before):
        # No second POST even if the first reply is lost. The pending record survives crashes.
        record = self.receipt
        state = 'unknown'
        instance = ''
        try:
            result = create(token, record['sku'], record['image'])
            state = 'accepted'
            instance = read_receipt_id(result)
        except Exception:
            pass
        try:
            current = instances(token)
            added = [uid for uid, row in current.items() if uid not in before
                     and row.get('product_sku_code') == record['sku']
                     and str(row.get('req_gpu_count')) == '1'
                     and (not instance or instance in (uid, str(row.get('instance_id'))))]
            if len(added) == 1:
                instance = added[0]
                state = 'listed' if state == 'accepted' else 'recheck'
        except Exception:
            pass
        updated = dict(record, state=state, instance=instance)
        self.write(self.path, json.dumps(updated))
        self.receipt = updated
        return updated
