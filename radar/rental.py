"""One local authorization, one single-card GPUHome pay-as-you-go order."""
import json
import os
import re
import secrets
import time
from pathlib import Path

from . import orca_market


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

    def submit(self, prepared):
        # Never replay a possible click. A crash leaves the durable pending receipt.
        try:
            state = orca_market.purchase(prepared)
        except Exception:
            state = 'unknown'
        updated = dict(self.receipt, state=state)
        self.write(self.path, json.dumps(updated))
        self.receipt = updated
        return updated
