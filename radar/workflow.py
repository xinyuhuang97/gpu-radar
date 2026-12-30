"""Plan and result checks for the local desk. No solver or generated code runs here."""
import argparse
import csv
import hashlib
import json
import re
from pathlib import Path


def digest(path):
    with path.open('rb') as stream:
        sha = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            sha.update(block)
    return sha.hexdigest()


def files_in(root):
    for item in root.rglob('*'):
        if item.is_symlink():
            raise ValueError('不接受符号链接')
        if item.is_file() and item.relative_to(root).as_posix() != 'SHA256SUMS.txt':
            yield item


def verify(root, required, pin=None):
    """Check exact inventory for a run or the frozen set for a plan."""
    manifest = root / 'SHA256SUMS.txt'
    if manifest.is_symlink() or not manifest.is_file():
        raise ValueError('缺少校验清单')
    if pin and digest(manifest) != pin:
        raise ValueError('计划清单指纹已改变')
    seen = set()
    for line in manifest.read_text(encoding='utf-8').splitlines():
        match = re.fullmatch(r'([0-9a-f]{64}) [ *](.+)', line)
        if not match:
            raise ValueError('校验清单格式错误')
        expected, name = match.groups()
        path = root / name
        if (name in seen or name == manifest.name or Path(name).is_absolute()
                or '..' in Path(name).parts or Path(name).as_posix() != name
                or path.resolve() != path or not path.is_file()):
            raise ValueError('校验清单包含重复、缺失或不安全的路径')
        if digest(path) != expected:
            raise ValueError('文件 SHA-256 不符')
        seen.add(name)
    if not seen or not set(required).issubset(seen):
        raise ValueError('校验清单未覆盖全部账本')
    if not pin and seen != {p.relative_to(root).as_posix() for p in files_in(root)}:
        raise ValueError('结果目录存在未列入清单的文件')
    return len(seen)


def records(path, keys):
    with path.open(encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f, strict=True)
        header = reader.fieldnames or []
        if not set(keys).issubset(header) or len(set(header)) != len(header):
            raise ValueError('账本字段不符')
        for row in reader:
            if None in row or any(not (row[k] or '').strip() for k in keys):
                raise ValueError('账本缺少必填字段')
            yield row


def key(row, stage):
    return tuple(row[k] for k in stage['keys'])


def expected_keys(folder, stage):
    where = stage.get('where', {})
    keys = [key(row, stage) for row in records(folder / stage['plan'], stage['keys'] + list(where))
            if all(row[k] == v for k, v in where.items())]
    if len(keys) != stage['count'] or len(set(keys)) != len(keys):
        raise ValueError('计划行数或唯一键不符')
    return set(keys)


def progress(root, stage, expected):
    counts = dict(done=0, skipped=0, error=0)
    ledger = root / stage['ledger'] if root else None
    if ledger and (ledger.is_symlink() or ledger.parent.is_symlink()):
        raise ValueError('不接受账本链接')
    if ledger and ledger.exists():
        seen = set()
        for row in records(ledger, stage['keys'] + ['status']):
            k = key(row, stage)
            if k not in expected or k in seen:
                raise ValueError('出现重复或计划外的键')
            seen.add(k)
            status = row['status']
            if status not in counts:
                raise ValueError('账本状态未知')
            if status != 'done' and not (row.get('reason') or '').strip():
                raise ValueError('异常或跳过需要原因')
            counts[status] += 1
    return dict(label=stage['label'], device=stage['device'], total=len(expected),
                recorded=sum(counts.values()), **counts)


class Workflow:
    def __init__(self, config):
        self.base = Path(config).resolve().parent
        self.cfg = json.loads(Path(config).read_text(encoding='utf-8'))
        self.plan = (self.base / self.cfg['plan_dir']).resolve()
        self.stages = self.cfg['stages']
        if not self.stages or not self.cfg['plan_manifest_sha256']:
            raise ValueError('缺少实验计划或指纹')

    def runs(self):
        pattern = Path(self.cfg['result_glob'])
        root = (self.base / pattern.parent).resolve()
        return {p.name: p for p in sorted(root.glob(pattern.name), reverse=True)
                if p.is_dir() and not p.is_symlink()}

    def inspect(self, run=None, check=False):
        runs = self.runs()
        if run and run not in runs:
            raise ValueError('找不到所选批次')
        root = runs.get(run) if run or len(runs) != 1 else next(iter(runs.values()))
        verified = verify(self.plan, [s['plan'] for s in self.stages], self.cfg['plan_manifest_sha256'])
        stages = [progress(root, s, expected_keys(self.plan, s)) for s in self.stages]
        result = dict(title=self.cfg['title'], plan_files=verified, stages=stages,
                      runs=list(runs), run=root.name if root else '', checked=0)
        if check:
            if not root or any(s['recorded'] != s['total'] for s in stages):
                raise ValueError('请先选定批次并补齐全部账本')
            result['checked'] = verify(root, [s['ledger'] for s in self.stages])
            result['exceptions'] = sum(s['error'] + s['skipped'] for s in stages)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('config')
    parser.add_argument('--run')
    parser.add_argument('--verify', action='store_true')
    args = parser.parse_args()
    try:
        result = Workflow(args.config).inspect(args.run, args.verify)
    except (OSError, ValueError, csv.Error) as e:
        parser.error(str(e))
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if result.get('exceptions'):
        raise SystemExit(2)


if __name__ == '__main__':
    main()
