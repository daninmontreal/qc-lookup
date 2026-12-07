#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
CourtiaQC 地址查询服务（Cloudflare Workers + KV）— 数据准备。

读 ~/workspace/qc-final/qc-packs.zip（全省评估卷包 + 邮编包），生成：
  data/roll/NNN.txt    评估卷索引分块（全局按街键排序，按街边界切块，每块 ≤8MiB）
  data/postal/NNN.txt  邮编索引分块（按邮编排序，按邮编边界切块）
  src/roots.js         两套分块的根索引（每块的首键 → 块号）
  src/directory.js     1,105 市目录（代码→名称）+ 城区旧名别名表

分块内用二分查找定位（Worker 免费版 CPU 10ms，不能整块扫描建范围表）。
运行：python3 prep_data.py
"""
import io, json, os, re, sys, zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
SVC = os.path.dirname(HERE)
ZIP_PATH = os.path.expanduser(sys.argv[1]) if len(sys.argv) > 1 else os.path.expanduser('~/workspace/qc-final/qc-packs.zip')
TARGET = 8 * 1024 * 1024  # 每块目标 ≤8MiB（KV 单值上限 25MB，留足余量）

def load_directory():
    """市目录与别名表：直接读工程自带的 src/directory.js（由本脚本生成、随工程发布），
    工程因此自包含，不再依赖外部工程的 build_index_pack.py。"""
    path = os.path.join(SVC, 'src', 'directory.js')
    txt = io.open(path, encoding='utf-8').read()
    munis = json.loads(re.search(r'^export const MUNIS = (.*);$', txt, re.M).group(1))
    aliases = json.loads(re.search(r'^export const ALIASES = (.*);$', txt, re.M).group(1))
    return munis, aliases


def parse_packs():
    roll_texts, postal_texts = [], []
    units = addresses = 0
    with zipfile.ZipFile(ZIP_PATH) as z:
        for zn in sorted(z.namelist()):
            if not zn.endswith('.pack'):
                continue
            data = z.read(zn)
            i1 = data.index(b'\n')
            i2 = data.index(b'\n', i1 + 1)
            assert data[:i1] == b'QCROLLPACK1', zn
            manifest = json.loads(data[i1 + 1:i2].decode('utf-8'))
            off = i2 + 1
            for mc in manifest['cities']:
                roll_texts.append(data[off:off + mc['bytes']].decode('utf-8'))
                units += mc['units']
                off += mc['bytes']
            for mc in manifest.get('postal', []):
                postal_texts.append(data[off:off + mc['bytes']].decode('utf-8'))
                addresses += mc['units']
                off += mc['bytes']
    return roll_texts, postal_texts, units, addresses


def chunk_by_boundary(lines, key_of, out_dir, label):
    """lines 已排序；只在 key 变化处切块。返回根索引 [(首key, 块号)] 和统计。"""
    os.makedirs(out_dir, exist_ok=True)
    roots, idx, cur, cur_bytes, cur_last_key = [], -1, [], 0, None
    max_span, span_start = 0, 0
    stats = {'lines': 0, 'max_span_bytes': 0}

    def flush():
        nonlocal idx, cur, cur_bytes
        if not cur:
            return
        idx += 1
        path = os.path.join(out_dir, '%03d.txt' % idx)
        with io.open(path, 'w', encoding='utf-8', newline='\n') as fh:
            fh.write('\n'.join(cur) + '\n')
        roots.append([key_of(cur[0]), idx])
        cur, cur_bytes = [], 0

    prev_key, span_bytes = None, 0
    for ln in lines:
        k = key_of(ln)
        b = len(ln.encode('utf-8')) + 1
        if k != prev_key:
            stats['max_span_bytes'] = max(stats['max_span_bytes'], span_bytes)
            span_bytes = 0
            prev_key = k
        span_bytes += b
        if cur and cur_bytes + b > TARGET and k != cur_last_key:
            flush()
        cur.append(ln)
        cur_bytes += b
        cur_last_key = k
        stats['lines'] += 1
    stats['max_span_bytes'] = max(stats['max_span_bytes'], span_bytes)
    flush()
    print('%s: %d 行 → %d 块，最大单键跨度 %.1f KB' % (label, stats['lines'], idx + 1, stats['max_span_bytes'] / 1024))
    assert stats['max_span_bytes'] < 24 * 1024 * 1024, '单个街键/邮编跨度超过 KV 上限！'
    return roots


def main():
    roll_texts, postal_texts, units, addresses = parse_packs()
    print('包解析：评估卷 %d 户，邮编 %d 个地址' % (units, addresses))
    assert units == 2587674, units
    assert addresses == 5312677, addresses

    # ---- 评估卷：全局排序（街键, 门牌数, 市代码, 单元）后按街切块 ----
    roll_lines = []
    for t in roll_texts:
        roll_lines.extend(t.split('\n'))
    roll_lines = [l for l in roll_lines if len(l) > 10]
    del roll_texts

    def roll_sort_key(l):
        f = l.split('|')
        m = re.match(r'\d+', f[0])
        return (f[2], int(m.group()) if m else 0, f[16] if len(f) > 16 else '', f[3])
    roll_lines.sort(key=roll_sort_key)
    print('评估卷排序完成：%d 行' % len(roll_lines))
    roll_root = chunk_by_boundary(roll_lines, lambda l: l.split('|')[2],
                                  os.path.join(SVC, 'data', 'roll'), '评估卷')
    del roll_lines

    # ---- 邮编：排序（邮编, 街道, 门牌数, 门牌, 单元）后按邮编切块 ----
    postal_lines = []
    for t in postal_texts:
        postal_lines.extend(t.split('\n'))
    postal_lines = [l for l in postal_lines if '\t' in l]
    del postal_texts

    def postal_sort_key(l):
        f = l.split('\t')
        m = re.match(r'\d+', f[1])
        unit = f[3]
        ukey = (0, int(unit), '') if unit.isdigit() else (1, 0, unit)
        return (f[0], f[2], int(m.group()) if m else 0, f[1], ukey)
    postal_lines.sort(key=postal_sort_key)
    print('邮编排序完成：%d 行' % len(postal_lines))
    postal_root = chunk_by_boundary(postal_lines, lambda l: l.split('\t')[0],
                                    os.path.join(SVC, 'data', 'postal'), '邮编')
    del postal_lines

    # ---- 根索引 + 市目录（生成 JS 模块）----
    munis, city_alias = load_directory()
    with io.open(os.path.join(SVC, 'src', 'roots.js'), 'w', encoding='utf-8') as fh:
        fh.write('// 由 prep/prep_data.py 生成，勿手改\n')
        fh.write('export const ROLL_ROOT = %s;\n' % json.dumps(roll_root, ensure_ascii=False))
        fh.write('export const POSTAL_ROOT = %s;\n' % json.dumps(postal_root, ensure_ascii=False))
    with io.open(os.path.join(SVC, 'src', 'directory.js'), 'w', encoding='utf-8') as fh:
        fh.write('// 由 prep/prep_data.py 生成，勿手改\n')
        fh.write('export const MUNIS = %s;\n' % json.dumps(munis, ensure_ascii=False))
        fh.write('export const ALIASES = %s;\n' % json.dumps(city_alias, ensure_ascii=False))
    total = 0
    for d in ('roll', 'postal'):
        dd = os.path.join(SVC, 'data', d)
        total += sum(os.path.getsize(os.path.join(dd, f)) for f in os.listdir(dd))
    print('分块总大小 %.0f MB（KV 免费额度 1 GB）' % (total / 1048576))
    print('✓ 数据准备完成')


if __name__ == '__main__':
    main()
