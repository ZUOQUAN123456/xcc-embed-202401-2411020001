#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
软件验收：用内置设备模拟器把 T1–T10 与修订版补充验收逐项跑一遍，
输出一张"输入 / 预期 / 实际 / 证据 / 结果"的记录表（Markdown）。

说明：这是**软件链路**的验收。凡是必须实板/手机才能确认的项目，标为"软件通过·实板待测"，
     不把模拟结果当成实板通过。

用法：
    py run_acceptance.py                 # 默认 8765/8766
    py run_acceptance.py --out ..\\验收记录\\软件验收记录_T1-T10.md
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SERVER = os.path.join(ROOT, '上位机', 'server.py')

rows = []          # (编号, 输入/操作, 预期, 实际, 证据, 结果, 备注)


def add(no, action, expect, actual, evidence, ok, note=''):
    rows.append((no, action, expect, actual, evidence, '通过' if ok else '未通过', note))
    print(f'{"PASS" if ok else "FAIL"}  {no}  {actual}', flush=True)


def get(port, path, timeout=5):
    with urllib.request.urlopen(f'http://127.0.0.1:{port}{path}', timeout=timeout) as r:
        return r.status, r.read()


def post(port, path, timeout=5):
    req = urllib.request.Request(f'http://127.0.0.1:{port}{path}', method='POST', data=b'')
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read()


def api(port, path):
    return json.loads(get(port, path)[1].decode('utf-8'))


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(('8.8.8.8', 80))
        return s.getsockname()[0]
    except Exception:
        return None
    finally:
        s.close()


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
    code, body = post(port, '/api/sync')
    accepted = json.loads(body.decode('utf-8')).get('accepted')
    t0 = time.time()
    while time.time() - t0 < timeout:
        d = api(port, '/api/data')
        if d['sync']['state'] in ('done', 'failed'):
            return code, accepted, d['sync']
        time.sleep(0.1)
    return code, accepted, api(port, '/api/data')['sync']


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--port', type=int, default=8765)
    ap.add_argument('--http2', type=int, default=8766)
    ap.add_argument('--out', default=os.path.join(ROOT, '验收记录', '软件验收记录_T1-T10.md'))
    args = ap.parse_args()
    port, port2 = args.port, args.http2

    proc = subprocess.Popen(
        [sys.executable, SERVER, '--demo', '--port', str(port), '--http2', str(port2),
         '--interval', '0.5'],
        cwd=os.path.join(ROOT, '上位机'), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        if not wait_ready(port):
            print('服务器未能在 20 s 内启动')
            return 1
        time.sleep(1.2)

        # ---------- T1：运行起来后采集链路持续工作（实板对应 LCD/时钟/采集） ----------
        d1 = api(port, '/api/data')
        time.sleep(2.0)
        d2 = api(port, '/api/data')
        continuous = (d2['sample'] is not None and d2['sample']['seq'] > d1['sample']['seq']
                      and not d2['stale'])
        add('T1', '上位机 + 模拟设备连续运行 2 s',
            '采集链路不中断，序号递增，本地功能等价物持续工作',
            f"seq {d1['sample']['seq']} -> {d2['sample']['seq']}，stale={d2['stale']}",
            'GET /api/data 前后两次快照', continuous,
            'LCD/软件时钟/按键为实板项，本机无法验证，需现场复测')

        # ---------- T2：每条 ENV 是完整消息 ----------
        lines = [ln for ln in api(port, '/api/log')['lines'] if 'RX ENV' in ln]
        ok_lines = [ln for ln in lines if ln.rstrip().endswith('OK')]
        complete = len(lines) >= 3 and len(ok_lines) == len(lines)
        add('T2', '观察上位机收到的原始行（等价于串口助手）',
            '每次有效采样形成一条完整 ENV（5 字段、以 OK 结尾）',
            f'最近 {len(lines)} 条 ENV 全部完整，最后一条：{lines[-1].split("RX ")[-1] if lines else "无"}',
            'GET /api/log', complete)

        # ---------- T3：本机访问网页 ----------
        code, body = get(port, '/')
        html = body.decode('utf-8', 'replace')
        t3 = code == 200 and '温湿度监测' in html and '[data]' not in html
        t3 = t3 and api(port, '/api/data')['sample'] is not None
        add('T3', '本机 http://127.0.0.1:%d/ 并每秒轮询 /api/data' % port,
            '页面返回 200，数据持续更新，不因页面访问重新打开设备',
            f'页面 {len(body)} 字节；/api/data 有样本 seq={api(port, "/api/data")["sample"]["seq"]}',
            'GET / 与 GET /api/data', t3,
            '页面每 1 s 只读缓存；串口读取始终在后台线程，未重复打开')

        # ---------- T4：手机访问（软件可验证部分 + 实板待测） ----------
        ip = lan_ip()
        lan_ok = False
        lan_detail = '未取得局域网 IP'
        if ip:
            try:
                with urllib.request.urlopen(f'http://{ip}:{port}/api/data', timeout=5) as r:
                    lan_ok = r.status == 200
                lan_detail = f'通过局域网地址 {ip}:{port} 取到数据'
            except Exception as exc:
                lan_detail = f'局域网地址 {ip}:{port} 访问失败：{exc}'
        add('T4', f'用电脑局域网地址 {ip}:{port} 访问（等价于手机走 Wi-Fi）',
            '与 127.0.0.1 看到同一份数据（说明服务监听 0.0.0.0）',
            lan_detail, 'urllib 访问 http://<LAN IP>:8765/api/data',
            lan_ok, '手机真机访问、热点与防火墙仍需现场验证（本机无法代测）')

        # ---------- T5：校时成功 ----------
        code, accepted, sync = run_sync(port)
        add('T5', 'POST /api/sync（模拟点击校时）',
            '先返回 202，随后实际日期包返回 TIME,OK 才算成功',
            f'HTTP {code} accepted={accepted}；state={sync["state"]} result={sync["result"]} '
            f'N={sync["n"]} pad={sync["pad"]}',
            'GET /api/data .sync', code == 202 and sync['result'] == 'OK')

        # ---------- T6：非法完整日期被拒绝 ----------
        before = api(port, '/api/data')['last_time']
        post(port, '/api/debug/badtime')
        time.sleep(0.5)
        after = api(port, '/api/data')['last_time']
        add('T6', '下发完整但非法的 7 字节日期（月份=13）',
            '返回 TIME,INVALID，不更新时钟',
            f'TIME={after["result"]}（前一次为 {before["result"]}）',
            'GET /api/data .last_time', after['result'] == 'INVALID')

        # ---------- 修订版 R2：为什么用 0xFF 而不是 0x00 ----------
        post(port, '/api/debug/send?hex=000C0200000000')
        time.sleep(0.4)
        zero_result = api(port, '/api/data')['last_time']
        add('R2', '下发 7 个"含 0x00 的合法组合"：00 0C 02 00 00 00 00',
            '0x00 在日期里是合法值，会被当作有效日期接受（说明 0x00 不能用来探测）',
            f'TIME={zero_result["result"]}（2000-12-02 00:00:00 属合法日期）',
            'GET /api/data .last_time', zero_result['result'] == 'OK',
            '正因如此，探测字节选 0xFF：它在年/月/日/时/分/秒/星期全部非法，必然 INVALID 且不会写入时钟')

        post(port, '/api/debug/send?hex=FFFFFFFFFFFFFF')
        time.sleep(0.4)
        ff_result = api(port, '/api/data')['last_time']
        add('R2b', '下发 7 个 0xFF',
            'TIME,INVALID（每个字段都非法）',
            f'TIME={ff_result["result"]}', 'GET /api/data .last_time',
            ff_result['result'] == 'INVALID')

        # ---------- T7：传感器错误保留旧值 ----------
        base = api(port, '/api/data')
        post(port, '/api/debug/fault?on=1')
        time.sleep(1.2)
        a = api(port, '/api/data')
        time.sleep(1.2)
        b = api(port, '/api/data')
        t7 = (b['sensor_status'] == 'ERR' and a['sample']['seq'] == b['sample']['seq'] == base['sample']['seq'])
        add('T7', '注入采集失败（ERR,DHT11,3）',
            '保留上次读数与时间，界面标记异常，不写 0',
            f"sensor_status={b['sensor_status']}，样本序号保持 {b['sample']['seq']}，"
            f"last_update 未刷新（{b['last_update']}）",
            'GET /api/data 连续两次快照', t7)
        post(port, '/api/debug/fault?on=0')
        time.sleep(1.0)

        # ---------- T8：超过 7 s 无有效样本 -> 过期 ----------
        post(port, '/api/debug/link?on=0')
        time.sleep(1.0)
        soon = api(port, '/api/data')
        time.sleep(7.5)
        later = api(port, '/api/data')
        add('T8', '停止有效数据 8.5 s',
            '7 s 内不判过期；超过后 stale=true',
            f"1 s 时 stale={soon['stale']}（age={soon['age_s']}s）；8.5 s 时 stale={later['stale']}"
            f"（age={later['age_s']}s）",
            'GET /api/data', soon['stale'] is False and later['stale'] is True)

        # ---------- T9：断开 -> 恢复 ----------
        disconnected = api(port, '/api/data')
        post(port, '/api/debug/link?on=1')
        time.sleep(1.5)
        recovered = api(port, '/api/data')
        add('T9', '断开后再连（等价于拔插 USB 到同一端口）',
            '断开时 connected=false 且不显示"正常"；恢复后重新收到有效样本',
            f"断开 connected={disconnected['connected']}；恢复 connected={recovered['connected']} "
            f"stale={recovered['stale']} seq={recovered['sample']['seq']}",
            'GET /api/data', disconnected['connected'] is False and recovered['connected'] is True,
            '真实串口模式由 SerialTransport 每 2 s 自动重连同一端口；端口名变化需重启并指定新端口')

        # ---------- R3：端口分工 ----------
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{port2}/api/data', timeout=5) as r:
                loop_ok = r.status == 200
        except Exception:
            loop_ok = False
        add('R3', f'访问回环端口 127.0.0.1:{port2}',
            '同一份数据；该端口只绑回环，用于分层排错',
            f'{port2} 返回 200={loop_ok}', f'GET http://127.0.0.1:{port2}/api/data', loop_ok,
            '9000 为 TCP 设备入口（设备/ESP 主动连入），见 README 端口表')

        # ---------- R4：网页接收时间 vs 设备软件时钟 ----------
        d = api(port, '/api/data')
        add('R4', '对比 last_update（电脑收到样本的时间）与设备软件时钟',
            '网页时间来自电脑；设备时钟复位回初值、不跨日、不持久化，两者不是一回事',
            f"网页最后有效样本时间 {d['last_update']}；boots={d['boots']}（设备复位次数）",
            'GET /api/data', d['last_update'] is not None,
            'LCD 上的软件时钟需实拍对比；本机只能证明上位机时间来源')

        # ---------- T10：服务停止 ----------
        proc.terminate()
        proc.wait(timeout=5)
        stopped_ok = False
        try:
            get(port, '/api/data', timeout=3)
        except Exception:
            stopped_ok = True
        add('T10', '停止上位机服务后再次请求',
            '连接失败（页面此时应提示服务不可用，不能伪造成功）',
            '请求被拒绝，符合预期' if stopped_ok else '仍能取到数据（异常）',
            'urllib 请求 127.0.0.1:%d' % port, stopped_ok,
            '页面侧在 fetch 异常分支会显示"无法连接上位机服务"，不会沿用旧值冒充成功')

    finally:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            proc.kill()

    # ---------------- 输出记录 ----------------
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    passed = sum(1 for r in rows if r[5] == '通过')
    stamp = time.strftime('%Y-%m-%d %H:%M:%S')
    with open(args.out, 'w', encoding='utf-8') as f:
        f.write('# 软件验收记录（T1–T10 + 修订版补充验收）\n\n')
        f.write(f'- 生成时间：{stamp}\n')
        f.write('- 运行方式：`py run_acceptance.py`（内置设备模拟器，Python '
                f'{sys.version.split()[0]}，端口 {port}/{port2}）\n')
        f.write('- 数据来源：**软件模拟**。凡标注"实板待测"的项目，模拟结果不能代替现场验收。\n\n')
        f.write(f'- 结果：**{passed}/{len(rows)} 项软件通过**\n\n')
        f.write('| 编号 | 操作/输入 | 预期 | 实际 | 证据 | 结果 | 备注 |\n')
        f.write('| --- | --- | --- | --- | --- | --- | --- |\n')
        for no, action, expect, actual, evidence, result, note in rows:
            f.write(f'| {no} | {action} | {expect} | {actual} | {evidence} | {result} | {note} |\n')
        f.write('\n## 待实板/实机补充的项目\n\n')
        f.write('- T1：LCD、软件时钟、按键调时、TIM6/TIM7 的实际运行；下载后退出调试再运行\n')
        f.write('- T4：手机真机通过热点/路由器访问 `电脑IP:8765`，含防火墙入站规则\n')
        f.write('- T7：真实拔插/遮挡 DHT11 或测试副本注入失败返回值（不得带电拆线）\n')
        f.write('- T9：真实 USB 拔插；串口模式断开后自动重连同一端口\n')
        f.write('- R4：LCD 软件时钟与网页接收时间的现场对比照片、复位后重新校时\n')
    print(f'\n已写入：{args.out}')
    print(f'合计：{passed}/{len(rows)} 项软件通过')
    return 0 if passed == len(rows) else 1


if __name__ == '__main__':
    sys.exit(main())
