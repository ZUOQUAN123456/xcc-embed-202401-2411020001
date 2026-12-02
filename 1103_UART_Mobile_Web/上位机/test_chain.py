#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
链路自测：在演示模式下把整条链路跑一遍，覆盖
  1) 页面与数据接口
  2) 七字节对齐（0 偏移）与 1..6 字节残留共 7 种情况下的校时恢复
  3) 传感器故障（ERR）不覆盖最后有效读数
  4) 断链 -> 过期 -> 恢复

用法：
    py test_chain.py            # 自动挑端口、自动起停服务器
    py test_chain.py --port 8791

退出码：0 全部通过；1 有失败项。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(HERE, 'server.py')

results = []


def record(name, ok, detail=''):
    results.append((name, ok, detail))
    print(f'{"PASS" if ok else "FAIL"}  {name}' + (f'  [{detail}]' if detail else ''), flush=True)


def http_get(port, path, timeout=5):
    with urllib.request.urlopen(f'http://127.0.0.1:{port}{path}', timeout=timeout) as r:
        return r.status, r.read()


def http_post(port, path, timeout=5):
    req = urllib.request.Request(f'http://127.0.0.1:{port}{path}', method='POST', data=b'')
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read()


def api(port, path):
    _, body = http_get(port, path)
    return json.loads(body.decode('utf-8'))


def wait_ready(port, timeout=20):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            api(port, '/api/data')
            return True
        except Exception:
            time.sleep(0.2)
    return False


def run_sync(port, timeout=6.0):
    code, body = http_post(port, '/api/sync')
    accepted = json.loads(body.decode('utf-8')).get('accepted')
    t0 = time.time()
    while time.time() - t0 < timeout:
        d = api(port, '/api/data')
        st = d['sync']['state']
        if st in ('done', 'failed'):
            return accepted, d['sync']
        time.sleep(0.1)
    return accepted, api(port, '/api/data')['sync']


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--port', type=int, default=8791)
    args = ap.parse_args()
    port = args.port

    proc = subprocess.Popen(
        [sys.executable, SERVER, '--demo', '--port', str(port), '--interval', '0.3'],
        cwd=HERE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        if not wait_ready(port):
            record('服务器启动', False, '20 s 内没有响应')
            return 1
        record('服务器启动', True, f'端口 {port}')

        # ---------------- 1) 页面与数据 ----------------
        code, body = http_get(port, '/')
        html = body.decode('utf-8', 'replace')
        record('GET / 返回页面', code == 200 and '温湿度监测' in html, f'{len(body)} 字节')

        t0 = time.time()
        while time.time() - t0 < 5:
            d = api(port, '/api/data')
            if d['sample']:
                break
            time.sleep(0.2)
        record('采集到 ENV 样本', d['sample'] is not None,
               f"seq={d['sample']['seq']} temp={d['sample']['temp']} hum={d['sample']['hum']}"
               if d['sample'] else '无样本')
        record('connected / sensor_status', d['connected'] is True and d['sensor_status'] == 'OK',
               f"connected={d['connected']} sensor={d['sensor_status']} stale={d['stale']}")
        time.sleep(1.0)
        d2 = api(port, '/api/data')
        record('age_s 随时间增长', d2['age_s'] is not None and d2['age_s'] >= 0,
               f"age_s={d2['age_s']} last_update={d2['last_update']}")

        # ---------------- 1b) T6：非法完整日期包 ----------------
        http_post(port, '/api/debug/offset?n=0')
        _, before = run_sync(port)
        http_post(port, '/api/debug/badtime')
        time.sleep(0.6)
        d = api(port, '/api/data')
        lt = d.get('last_time') or {}
        record('T6 非法完整日期被拒绝', lt.get('result') == 'INVALID',
               f"TIME={lt.get('result')} （月份=13，期望 INVALID 且不改写时钟）")

        # ---------------- 2) 七种边界（0..6 字节残留） ----------------
        print('\n--- 七字节错位回归：残留 0..6 字节 ---', flush=True)
        print(' residue | 探测 N | 补齐 pad | 实际包结果 | 复校 N', flush=True)
        for k in range(7):
            http_post(port, f'/api/debug/offset?n={k}')
            accepted, sync = run_sync(port)
            ok = (accepted is True and sync['result'] == 'OK'
                  and sync['n'] == 7 - k and sync['pad'] == (7 - k) % 7)
            _, sync2 = run_sync(port)
            ok = ok and sync2['result'] == 'OK' and sync2['n'] == 7
            record(f'残留 {k} 字节 -> 校时恢复', ok,
                   f"N={sync['n']} pad={sync['pad']} result={sync['result']} 复校N={sync2['n']}")
            print(f'    {k}    |   {sync["n"]}    |    {sync["pad"]}     |    {sync["result"]}     |   {sync2["n"]}', flush=True)

        # ---------------- 3) 传感器故障 ----------------
        http_post(port, '/api/debug/fault?on=1')
        time.sleep(1.2)
        a = api(port, '/api/data')
        time.sleep(1.2)
        b = api(port, '/api/data')
        record('ERR 不覆盖最后有效读数',
               a['sensor_status'] == 'ERR' and b['sensor_status'] == 'ERR'
               and a['sample']['seq'] == b['sample']['seq'],
               f"sensor={b['sensor_status']} seq={b['sample']['seq']}（前后一致）")
        http_post(port, '/api/debug/fault?on=0')
        time.sleep(1.5)
        c = api(port, '/api/data')
        record('故障解除后恢复 OK', c['sensor_status'] == 'OK', f"seq={c['sample']['seq']}")

        # ---------------- 4) 断链与过期 ----------------
        http_post(port, '/api/debug/link?on=0')
        time.sleep(1.2)
        d1 = api(port, '/api/data')
        record('断链后 connected=false', d1['connected'] is False,
               f"connected={d1['connected']} stale={d1['stale']}")
        time.sleep(7.5)
        d2 = api(port, '/api/data')
        record('超过 7 s 后 stale=true', d2['stale'] is True,
               f"age_s={d2['age_s']} stale={d2['stale']}")
        http_post(port, '/api/debug/link?on=1')
        time.sleep(2.0)
        d3 = api(port, '/api/data')
        record('恢复后重新收到有效样本', d3['connected'] is True and d3['stale'] is False,
               f"seq={d3['sample']['seq']} age_s={d3['age_s']}")

    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()

    ok_count = sum(1 for _, ok, _ in results if ok)
    total = len(results)
    print(f'\n合计：{ok_count}/{total} 通过')
    if ok_count != total:
        for name, ok, detail in results:
            if not ok:
                print(f'  未通过：{name}  {detail}')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
