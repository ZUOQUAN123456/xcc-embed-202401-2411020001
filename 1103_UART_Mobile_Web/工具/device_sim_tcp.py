#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TCP 设备模拟器（下一阶段 Wi-Fi/ESP 网关路径）

用途：在没有 ESP8266/实板的情况下，验证上位机 --tcp 9000 这条设备入口，
      收发字节与串口完全一致，因此协议、校时、错位恢复的逻辑完全相同。

用法：
    1) 先起上位机：  py server.py --tcp 9000 --port 8765
    2) 再起模拟器：  py device_sim_tcp.py --host 127.0.0.1 --port 9000

模拟器会：
  * 每 2 s 上报一条 ENV,<seq>,<temp>,<hum>,OK
  * 对每个收到的字节回 ACK,<累计计数>（255 回 0）
  * 收满 7 字节做日期校验，回 TIME,OK / TIME,INVALID
  * --offset N 可制造 N 字节残留，用来复现七字节错位
"""

from __future__ import annotations

import argparse
import random
import socket
import threading
import time
from datetime import datetime


def date_packet_valid(pkt: bytes) -> bool:
    if len(pkt) != 7:
        return False
    yy, mm, dd, hh, mi, ss, wd = pkt
    if not (0 <= yy <= 99 and 1 <= mm <= 12 and 0 <= hh <= 23 and 0 <= mi <= 59 and 0 <= ss <= 59):
        return False
    if not (0 <= wd <= 6):
        return False
    try:
        datetime(2000 + yy, mm, dd, hh, mi, ss)
    except ValueError:
        return False
    return True


def main():
    ap = argparse.ArgumentParser(description='TCP 设备模拟器')
    ap.add_argument('--host', default='127.0.0.1')
    ap.add_argument('--port', type=int, default=9000)
    ap.add_argument('--interval', type=float, default=2.0)
    ap.add_argument('--offset', type=int, default=0, help='启动时残留的字节数（0..6）')
    ap.add_argument('--fault-after', type=float, default=0, help='运行多少秒后开始报 ERR，0 表示不注入')
    args = ap.parse_args()

    rng = random.Random(2026)
    sock = socket.create_connection((args.host, args.port), timeout=5)
    sock.settimeout(0.2)
    print(f'已连接上位机 {args.host}:{args.port}')

    buf = bytearray([0x00] * (args.offset % 7))
    counter = 0
    seq = 0
    temp, hum = 24.0, 55.0
    t0 = time.time()
    next_env = time.time()

    try:
        while True:
            # ---- 周期上报 ----
            now = time.time()
            if now >= next_env:
                next_env = now + args.interval
                seq += 1
                if args.fault_after and now - t0 >= args.fault_after:
                    line = b'ERR,DHT11,3\n'
                else:
                    temp = max(15.0, min(35.0, temp + rng.uniform(-0.4, 0.4)))
                    hum = max(30.0, min(80.0, hum + rng.uniform(-1.0, 1.0)))
                    line = f'ENV,{seq},{temp:.1f},{hum:.1f},OK\n'.encode('ascii')
                sock.sendall(line)
                print('TX', line.decode('ascii').strip())

            # ---- 接收下行字节 ----
            try:
                data = sock.recv(4096)
            except socket.timeout:
                continue
            if not data:
                print('上位机断开')
                return
            for b in data:
                counter = (counter + 1) % 256
                sock.sendall(f'ACK,{counter}\n'.encode('ascii'))
                buf.append(b)
                if len(buf) >= 7:
                    pkt = bytes(buf[:7])
                    del buf[:7]
                    ok = date_packet_valid(pkt)
                    sock.sendall(b'TIME,OK\n' if ok else b'TIME,INVALID\n')
                    print('RX 7B', ' '.join(f'{x:02X}' for x in pkt), '->', 'TIME,OK' if ok else 'TIME,INVALID')
    except KeyboardInterrupt:
        pass
    finally:
        sock.close()


if __name__ == '__main__':
    main()
