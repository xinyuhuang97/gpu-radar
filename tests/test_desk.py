import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from radar import desk
from radar.workflow import Workflow, digest, verify


def sku(**changes):
    default = dict(nodes_left=2, gpu_num=1, current_price=238, cpu_per_gpu=8,
                   datacenter_id=2, gpu_sku_id=10, mem_per_gpu=64 * 2**30)
    default.update(changes)
    return default


def products(*rows, name='NVIDIA GeForce RTX 5090'):
    return [dict(gpu_name=name, product_skus=rows)]


CONFIG = dict(target='RTX 5090', hours=[8, 10], max_hourly=2.38, min_vcpu=8, interval=30)


class Inventory(unittest.TestCase):
    def test_single_card(self):
        hits = desk.shortlist(products(sku(), sku(gpu_num=2, current_price=400),
                                       sku(gpu_num=2, current_price=230), sku(current_price=239),
                                       sku(nodes_left=0), sku(cpu_per_gpu=7)), {}, 'RTX 5090', 2.38, 8)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]['price'], 2.38)
        self.assertIn('gpu_count=1', hits[0]['url'])
        self.assertTrue(hits[0]['url'].startswith('https://gpuhome.cc/market/create-instance?'))

    def test_no_unknowns(self):
        for field in ('gpu_num', 'current_price', 'cpu_per_gpu', 'gpu_sku_id', 'datacenter_id'):
            row = sku()
            del row[field]
            self.assertFalse(desk.shortlist(products(row), {}, '5090', 3, 8))
        for value in (0, -1, None, 'NaN', 'abc', 'Infinity'):
            self.assertFalse(desk.shortlist(products(sku(current_price=value)), {}, '5090', 3, 8))

    def test_centers_and_minimum(self):
        listings = products(sku(), sku(nodes_left=1, datacenter_id=3), name='RTX 5090 32GB')
        listings += products(sku(datacenter_id=4), name='RTX 3090')
        places = desk.catalog(listings, {4: {'name':'四川'}}, '5090')
        self.assertEqual([d['match'] for d in places], [True, True, False])
        self.assertEqual(places[2]['models'], ['RTX 3090'])
        self.assertFalse(desk.shortlist(listings, {}, '5090', 3, 8, [3], 2))
        self.assertEqual(len(desk.shortlist(listings, {}, '5090', 3, 8, [2, 3], 2)), 1)
        self.assertFalse(desk.shortlist(listings, {}, '5090', 3, 8, [4]))

    def test_bad_policy(self):
        watch = desk.Watch(CONFIG)
        for kw in ({'interval': 0}, {'minimum': 0}, {'selected': ['a']}, {'alert': 2}):
            with self.assertRaises(ValueError):
                watch.start(2.38, 8, **kw)

    def test_wrong_model(self):
        for name in ('5090D', 'RTX 5090 Ti', 'RTX 4090'):
            self.assertFalse(desk.shortlist(products(sku(), name=name), {}, 'RTX5090', 3, 8))

    def test_no_credentials_never_calls_cloud(self):
        watch = desk.Watch(CONFIG)
        with patch.object(desk, 'keychain', return_value=''), patch.object(desk, 'inventory') as cloud:
            watch.start(2.38, 8)
            self.assertTrue(watch.event.wait(2))
            self.assertFalse(watch.snapshot()['active'])
            cloud.assert_not_called()

    def test_notification_only_on_arrival(self):
        watch = desk.Watch(CONFIG)
        event = threading.Event()
        watch.event = event
        goods = (products(sku()), {})
        with patch.object(desk, 'keychain', return_value='example-private-value'), \
             patch.object(desk, 'inventory', side_effect=[goods, goods, ([], {}), goods]), \
             patch.object(desk, 'notify') as notify, \
             patch.object(event, 'wait', side_effect=[False, False, False, True]), \
             patch.object(desk.gp, 'create_order') as order:
            watch.poll(event)
            self.assertEqual(notify.call_count, 2)
            self.assertNotIn('example-private-value', json.dumps(watch.snapshot()))
            order.assert_not_called()
        watch.stop()
        self.assertFalse(watch.snapshot()['rows'])

    def test_late_result(self):
        watch = desk.Watch(CONFIG)
        watch.event = threading.Event()
        def stopped(token):
            watch.stop()
            return products(sku()), {}
        with patch.object(desk, 'keychain', return_value='secret'), \
             patch.object(desk, 'inventory', side_effect=stopped), patch.object(desk, 'notify') as notify:
            watch.poll(watch.event)
            notify.assert_not_called()
            self.assertFalse(watch.snapshot()['rows'])


def manifest(root):
    out = root / 'SHA256SUMS.txt'
    out.write_text(''.join(f'{digest(p)}  {p.name}\n' for p in root.iterdir()
                           if p != out and p.is_file()))
    return digest(out)


class Desk(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.plan = self.root / 'plan'
        self.plan.mkdir()
        (self.plan / 'keys.csv').write_text('id,seed,use\na,1,y\na,2,y\nb,1,n\n')
        self.config = self.root / 'desk.json'
        stage = dict(label='audit', device='CPU', keys=['id', 'seed'], plan='keys.csv',
                     ledger='progress.csv', count=2, where={'use': 'y'})
        self.config.write_text(json.dumps(dict(CONFIG, title='Demo', plan_dir='plan',
                                               plan_manifest_sha256=manifest(self.plan),
                                               result_glob='run_*', stages=[stage])))
        self.work = Workflow(self.config)
        self.run = self.root / 'run_1'
        self.run.mkdir()
        self.ledger = self.run / 'progress.csv'
        self.ledger.write_text('id,seed,status,reason\na,1,done,\na,2,error,infra\n')
        manifest(self.run)

    def test_complete_with_exceptions(self):
        result = self.work.inspect(check=True)
        self.assertEqual(result['exceptions'], 1)
        self.assertEqual(result['checked'], 1)
        self.assertEqual(result['stages'][0]['done'], 1)

    def test_reject_bad_keys_and_counts(self):
        for row in ('a,1,done,', 'b,1,done,', 'a,2,skipped,', 'a,2,missing,'):
            self.ledger.write_text('id,seed,status,reason\na,1,done,\n' + row)
            with self.assertRaises(ValueError):
                self.work.inspect()
        self.ledger.write_text('id,seed,status\na,1,done\n')
        self.assertEqual(self.work.inspect()['stages'][0]['recorded'], 1)
        with self.assertRaises(ValueError):
            self.work.inspect(check=True)

    def test_corrupt_data(self):
        self.ledger.write_text(self.ledger.read_text().replace('infra','another'))
        with self.assertRaises(ValueError):
            self.work.inspect(check=True)
        (self.plan / 'keys.csv').write_text('changed')
        manifest(self.plan)
        with self.assertRaises(ValueError):
            self.work.inspect()

    def test_no_extra_or_outside_files(self):
        extra = self.run / 'extra'
        extra.write_text('not covered')
        with self.assertRaises(ValueError):
            verify(self.run, [])
        extra.unlink()
        extra.symlink_to(self.config)
        with self.assertRaises(ValueError):
            verify(self.run, [])
        (self.run / 'SHA256SUMS.txt').write_text(digest(self.config) + '  ../desk.json\n')
        with self.assertRaises(ValueError):
            verify(self.run, [])

    def test_explicit_batches(self):
        (self.root / 'run_2').mkdir()
        self.assertEqual(self.work.inspect()['run'], '')
        self.assertEqual(self.work.inspect('run_1', check=True)['checked'], 1)
        with self.assertRaises(ValueError):
            self.work.inspect('../plan')

    def test_only_local_read_only_routes(self):
        server = desk.server(self.work, 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        host = '127.0.0.1:' + str(server.server_port)
        def call(path, method='GET', host=host, origin='http://' + host):
            client = http.client.HTTPConnection(*server.server_address, timeout=5)
            with self.subTest(path=path):
                try:
                    client.request(method, path, '{}', {'Host': host, 'Origin': origin,
                                                        'Content-Type':'application/json'})
                    r = client.getresponse()
                    r.read()
                    return r.status
                finally:
                    client.close()
        self.assertEqual(call('/api/state'), 200)
        self.assertEqual(call('/api/state', host='other'), 403)
        self.assertEqual(call('/api/start', 'POST', origin='https://other'), 403)
        for p in ('/api/gp/create', '/api/gp/auto_token', '/api/gp/token', '/api/release'):
            self.assertEqual(call(p, 'POST'), 404)
        self.assertEqual(call('/api/stop', 'POST'), 200)


if __name__ == '__main__':
    unittest.main()
