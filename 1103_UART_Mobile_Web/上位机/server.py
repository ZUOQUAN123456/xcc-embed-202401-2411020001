#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
串口上报与手机网页监测 —— 上位机（单文件，只依赖标准库）

功能
----
1) 持续接收串口：按 LF 组包，处理半包 / 粘包
2) 解析 ENV / ERR / ACK / TIME / Hello，维护缓存与状态语义
3) HTTP 服务：页面、数据接口、校时接口
4) 校时事务：7 x 0xFF 探测边界 -> 补齐 -> 发送真实 7 字节日期包 -> 以 TIME,OK 作为成功证据

运行
----
    py server.py --demo                # 无硬件：内置设备模拟器，直接可跑
    py server.py --serial COM3         # 真实串口（需要 pip install pyserial）
    py server.py --demo --port 8765    # 指定 HTTP 端口

浏览器： http://127.0.0.1:8765/     手机： http://<电脑局域网IP>:8765/
"""

from __future__ import annotations

import argparse
import collections
import json
import math
import os
import random
import socket
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(HERE, 'static')

STALE_SECONDS = 7.0        # 超过该时间没有有效样本即视为过期
HISTORY_LIMIT = 180        # 历史样本上限（服务重启清空）
SYNC_DEADLINE = 3.0        # 整个校时事务（探测 + 补齐 + 真实包）的截止时间
ACK_WAIT = 1.2             # 单个阶段的等待上限

# --------------------------------------------------------------------------- 协议


class Protocol:
    """ENV / ERR / ACK / TIME 的解析与构造。"""

    @staticmethod
    def build_env(seq: int, temp_c: float, hum_pct: float) -> bytes:
        return f'ENV,{seq},{temp_c:.1f},{hum_pct:.1f},OK\n'.encode('ascii')

    @staticmethod
    def build_err(source: str, code: int) -> bytes:
        return f'ERR,{source},{code}\n'.encode('ascii')

    @staticmethod
    def build_ack(counter: int) -> bytes:
        return f'ACK,{counter}\n'.encode('ascii')

    @staticmethod
    def build_time(ok: bool) -> bytes:
        return ('TIME,OK\n' if ok else 'TIME,INVALID\n').encode('ascii')

    @staticmethod
    def build_date_packet(dt: datetime) -> bytes:
        """7 字节：年(2 位) 月 日 时 分 秒 星期(0=周日)"""
        wd = (dt.weekday() + 1) % 7
        return bytes([dt.year % 100, dt.month, dt.day, dt.hour, dt.minute, dt.second, wd])

    @staticmethod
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


# --------------------------------------------------------------------------- 设备侧模拟器


class DemoDevice:
    """无硬件时使用的设备模拟器：字节级 ACK、7 字节完成一次校验、可注入故障。

    与实板行为对齐的三点：
      * 每收到 1 个字节回一条 ACK,<累计计数>
      * 缓冲凑满 7 字节时做日期校验，回 TIME,OK / TIME,INVALID，然后清空
      * 因此"接收端残留字节"会让边界持续错位，与实板现象一致
    """

    def __init__(self, to_host, interval=2.0, seed=2026):
        self._to_host = to_host
        self.interval = interval
        self.rng = random.Random(seed)
        self._buf = bytearray()
        self._counter = 0
        self._seq = 0
        self._temp = 24.0
        self._hum = 55.0
        self.fault = False          # True 时上报 ERR
        self.closed = False
        self.lock = threading.Lock()
        self._thread = threading.Thread(target=self._env_loop, daemon=True)
        self._thread.start()

    # ---- 设备侧动作 -------------------------------------------------------
    def _env_loop(self):
        while not self.closed:
            time.sleep(self.interval)
            if self.closed:
                return
            if self.fault:
                self._write(Protocol.build_err('DHT11', 3))
                continue
            self._seq += 1
            self._temp = max(15.0, min(35.0, self._temp + self.rng.uniform(-0.4, 0.4)))
            self._hum = max(30.0, min(80.0, self._hum + self.rng.uniform(-1.0, 1.0)))
            self._write(Protocol.build_env(self._seq, self._temp, self._hum))

    def _write(self, data: bytes):
        self._to_host(data)

    def inject_offset(self, n: int):
        """模拟接收端残留 n 个字节（0..6），造成七字节边界错位。"""
        with self.lock:
            self._buf = bytearray([0x00] * (n % 7))

    def set_fault(self, on: bool):
        self.fault = bool(on)

    def close(self):
        self.closed = True

    # ---- 主机发来的字节 ---------------------------------------------------
    def feed(self, data: bytes):
        if self.closed:
            return
        for b in data:
            with self.lock:
                self._counter = (self._counter + 1) % 256
                self._write(Protocol.build_ack(self._counter))
                self._buf.append(b)
                if len(self._buf) >= 7:
                    pkt = bytes(self._buf[:7])
                    del self._buf[:7]
                    self._write(Protocol.build_time(Protocol.date_packet_valid(pkt)))


# --------------------------------------------------------------------------- 传输层


class DemoTransport:
    """内存传输：主机写 -> 设备 feed；设备写 -> 主机接收队列。"""

    def __init__(self, interval=2.0):
        self._rx = bytearray()
        self._cv = threading.Condition()
        self.device = DemoDevice(self._device_write, interval=interval)
        self._open = True

    def _device_write(self, data: bytes):
        with self._cv:
            self._rx.extend(data)
            self._cv.notify_all()

    def write(self, data: bytes):
        if self._open:
            self.device.feed(data)

    def read(self, timeout=0.2) -> bytes:
        with self._cv:
            if not self._rx:
                self._cv.wait(timeout)
            data = bytes(self._rx)
            self._rx.clear()
            return data

    def is_open(self) -> bool:
        return self._open and not self.device.closed

    def close(self):
        self._open = False
        self.device.close()

    # 演示控制
    def inject_offset(self, n):
        self.device.inject_offset(n)

    def set_fault(self, on):
        self.device.set_fault(on)

    def set_link(self, on):
        if on:
            self._open = True
            if self.device.closed:
                self.device = DemoDevice(self._device_write, interval=self.device.interval)
        else:
            self._open = False
            self.device.close()


class SerialTransport:
    """真实串口（需要 pyserial）。断线后自动重连同一端口；端口名变了要重启指定新端口。"""

    def __init__(self, port: str, baud=115200):
        self.port = port
        self.baud = baud
        self._ser = None
        self._log = None
        self._last_try = 0.0
        self._open()

    def set_log(self, fn):
        self._log = fn

    def _say(self, text):
        if self._log:
            self._log(text)

    def _open(self) -> bool:
        try:
            import serial  # 延迟导入，--demo 时不需要
            self._ser = serial.Serial(self.port, self.baud, timeout=0.2)
            self._say(f'串口已打开：{self.port} @ {self.baud}')
            return True
        except Exception as exc:
            self._ser = None
            self._say(f'串口打开失败：{exc}')
            return False

    def write(self, data: bytes):
        if self.is_open():
            try:
                self._ser.write(data)
            except Exception as exc:
                self._say(f'写入失败：{exc}（等待重连）')

    def read(self, timeout=0.2) -> bytes:
        if not self.is_open():
            # 每 2 s 尝试一次重连；端口名变化时不会自己改，需要重启并指定新端口
            now = time.monotonic()
            if now - self._last_try >= 2.0:
                self._last_try = now
                self._open()
            time.sleep(min(timeout, 0.1))
            return b''
        try:
            return self._ser.read(4096)
        except Exception as exc:
            self._say(f'读取失败：{exc}（串口可能被拔出）')
            try:
                self._ser.close()
            except Exception:
                pass
            self._ser = None
            return b''

    def is_open(self) -> bool:
        return self._ser is not None and self._ser.is_open

    def close(self):
        try:
            if self._ser:
                self._ser.close()
        except Exception:
            pass


class TcpDeviceTransport:
    """设备接入走 TCP（下一阶段：ESP8266/Wi-Fi 网关），端口默认 9000。

    设备（或其 Wi-Fi 网关）主动连上来后，收发与串口完全一致的字节流，
    因此上层的组包、解析、校时逻辑一行都不用改。
    """

    def __init__(self, host='0.0.0.0', port=9000):
        self.host = host
        self.port = port
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind((host, port))
        self._srv.listen(1)
        self._srv.settimeout(0.3)
        self._conn = None
        self._log = None
        self._running = True
        threading.Thread(target=self._accept_loop, daemon=True).start()

    def set_log(self, fn):
        self._log = fn

    def _say(self, text):
        if self._log:
            self._log(text)

    def _accept_loop(self):
        while self._running:
            if self._conn is not None:
                time.sleep(0.2)
                continue
            try:
                conn, addr = self._srv.accept()
                conn.settimeout(0.2)
                self._conn = conn
                self._say(f'设备已通过 TCP 接入：{addr[0]}:{addr[1]}')
            except socket.timeout:
                continue
            except OSError:
                break

    def write(self, data: bytes):
        conn = self._conn
        if conn is None:
            return
        try:
            conn.sendall(data)
        except OSError:
            self._drop()

    def read(self, timeout=0.2) -> bytes:
        conn = self._conn
        if conn is None:
            time.sleep(min(timeout, 0.1))
            return b''
        try:
            data = conn.recv(4096)
            if not data:
                self._drop()
                return b''
            return data
        except socket.timeout:
            return b''
        except OSError:
            self._drop()
            return b''

    def _drop(self):
        try:
            if self._conn:
                self._conn.close()
        except Exception:
            pass
        self._conn = None
        self._say('设备 TCP 连接已断开，等待重新接入')

    def is_open(self) -> bool:
        return self._conn is not None

    def close(self):
        self._running = False
        self._drop()
        try:
            self._srv.close()
        except Exception:
            pass


# --------------------------------------------------------------------------- 状态缓存


class Cache:
    def __init__(self):
        self.lock = threading.Lock()
        self.connected = True
        self.sensor_status = 'UNKNOWN'      # OK / ERR / UNKNOWN
        self.sample = None                  # {'seq','temp','hum'}
        self.last_update = None             # datetime：上位机收到该有效样本的时间
        self.history = collections.deque(maxlen=HISTORY_LIMIT)
        self.sync = {
            'state': 'idle',                # idle/probing/repairing/sending/done/failed
            'result': None,                 # OK / INVALID
            'message': '',
            'n': None,                      # 探测到的边界位置
            'pad': None,                    # 补齐字节数
            'ack': None,
            'at': None,
        }
        self.boots = 0
        self.demo = False                   # True 表示当前是模拟器数据，不是实板测量
        self.last_time = None               # 最近一次 TIME 应答（校时或探测）

    def snapshot(self):
        with self.lock:
            now = datetime.now()
            age = None if self.last_update is None else (now - self.last_update).total_seconds()
            stale = True if self.last_update is None else age > STALE_SECONDS
            return {
                'connected': self.connected,
                'sensor_status': self.sensor_status,
                'stale': stale,
                'demo': self.demo,
                'last_time': self.last_time,
                'age_s': None if age is None else round(age, 1),
                'last_update': None if self.last_update is None else self.last_update.strftime('%H:%M:%S'),
                'sample': self.sample,
                'history': [dict(x) for x in self.history],
                'sync': dict(self.sync),
                'boots': self.boots,
                'server_time': now.strftime('%H:%M:%S'),
            }


# --------------------------------------------------------------------------- 上位机核心


class Host:
    def __init__(self, transport, interval=2.0, demo=False):
        self.transport = transport
        self.cache = Cache()
        self.cache.demo = demo
        if hasattr(transport, 'set_log'):
            transport.set_log(self.log)
        self.cv = threading.Condition()
        self.acks = 0
        self.last_ack = None
        self.time_event = None
        self.running = True
        self.log_lines = collections.deque(maxlen=500)
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    # ---- 日志 -------------------------------------------------------------
    def log(self, text: str):
        line = f'[{datetime.now().strftime("%H:%M:%S.%f")[:-3]}] {text}'
        self.log_lines.append(line)
        print(line, flush=True)

    # ---- 接收 -------------------------------------------------------------
    def _read_loop(self):
        buf = bytearray()
        while self.running:
            try:
                data = self.transport.read(0.2)
            except Exception as exc:               # 串口被拔掉等
                self.log(f'读取异常：{exc}')
                with self.cache.lock:
                    self.cache.connected = False
                time.sleep(0.5)
                continue
            if not self.transport.is_open():
                with self.cache.lock:
                    if self.cache.connected:
                        self.cache.connected = False
                        self.log('连接状态：断开（connected=false）')
                time.sleep(0.2)
                continue
            with self.cache.lock:
                if not self.cache.connected:
                    self.cache.connected = True
                    self.log('连接状态：恢复（connected=true）')
            if not data:
                continue
            buf.extend(data)
            while True:
                idx = buf.find(b'\n')
                if idx < 0:
                    break
                raw = bytes(buf[:idx]).replace(b'\r', b'')
                del buf[:idx + 1]
                if raw:
                    self.log('RX ' + raw.decode('ascii', 'replace'))
                    self._handle_line(raw.decode('ascii', 'replace'))

    def _handle_line(self, line: str):
        parts = line.split(',')
        head = parts[0].strip()
        if head == 'ENV' and len(parts) >= 5:
            try:
                seq = int(parts[1])
                temp = float(parts[2])
                hum = float(parts[3])
                result = parts[4].strip()
            except ValueError:
                self.log('解析失败：字段不是数字 -> ' + line)
                return
            if not (math.isfinite(temp) and math.isfinite(hum)):
                self.log('拒绝：出现非有限数 -> ' + line)
                return
            if not (result == 'OK' and -40 <= temp <= 80 and 0 <= hum <= 100):
                self.log('拒绝：结果或范围不合法 -> ' + line)
                return
            with self.cache.lock:
                self.cache.sample = {'seq': seq, 'temp': temp, 'hum': hum}
                self.cache.last_update = datetime.now()
                self.cache.sensor_status = 'OK'
                self.cache.history.append({'t': self.cache.last_update.strftime('%H:%M:%S'),
                                           'temp': temp, 'hum': hum})
            return
        if head == 'ERR':
            with self.cache.lock:
                self.cache.sensor_status = 'ERR'      # 保留最后有效样本
            self.log('传感器异常：保留最后有效读数，不写入 0')
            return
        if head == 'ACK' and len(parts) >= 2:
            try:
                value = int(parts[1])
            except ValueError:
                return
            with self.cv:
                self.acks += 1
                self.last_ack = value
                self.cv.notify_all()
            return
        if head == 'TIME' and len(parts) >= 2:
            with self.cache.lock:
                self.cache.last_time = {'result': parts[1].strip(),
                                        'at': datetime.now().strftime('%H:%M:%S')}
            with self.cv:
                self.time_event = parts[1].strip()
                # 关键：把"收到 TIME 这一刻"的 ACK 计数一起记下来。
                # 若等线程被唤醒后再读 self.acks，同批到达的下一个字节的 ACK 会被多算 1 个，
                # 探测结果就会错误地变成 N=7，从而跳过补齐。
                self.time_event_acks = self.acks
                self.cv.notify_all()
            return
        if head.lower().startswith('hello'):
            with self.cache.lock:
                self.cache.boots += 1
                self.cache.sync.update({'state': 'idle', 'result': None,
                                        'message': '设备复位，旧校时状态已清除'})
            self.log('设备复位标识：' + line)
            return
        self.log('未知消息类型：' + line)

    # ---- 校时 -------------------------------------------------------------
    def _begin_phase(self):
        """清掉上一条 TIME 事件并记下当前 ACK 计数，必须在下发字节之前调用。"""
        with self.cv:
            self.time_event = None
            self.time_event_acks = self.acks
            return self.acks

    def _wait_time(self, deadline: float, base_ack: int):
        """等待一条 TIME 事件，返回 (result, 该事件对应的 ACK 消耗数)。"""
        with self.cv:
            while self.time_event is None:
                remain = deadline - time.monotonic()
                if remain <= 0:
                    return None, self.acks - base_ack
                self.cv.wait(min(remain, ACK_WAIT))
            return self.time_event, self.time_event_acks - base_ack

    def request_sync(self):
        threading.Thread(target=self._sync_worker, daemon=True).start()

    def _sync_worker(self):
        deadline = time.monotonic() + SYNC_DEADLINE
        with self.cache.lock:
            self.cache.sync.update({'state': 'probing', 'result': None, 'message': '',
                                    'n': None, 'pad': None, 'ack': None,
                                    'at': datetime.now().strftime('%H:%M:%S')})
        try:
            # ① 探测：7 个 0xFF，看 INVALID 落在第几个字节之后
            self.log('SYNC ① 探测：发送 7 x 0xFF')
            base = self._begin_phase()
            self.transport.write(b'\xff' * 7)
            event, n = self._wait_time(deadline, base)
            self.log(f'SYNC ① 结果：{event}，本次消耗 {n} 个 ACK')
            if event is None:
                raise RuntimeError('探测阶段没有收到 TIME 应答')

            # ② 补齐：再发 n mod 7 个 0xFF，把下一包边界对齐
            pad = n % 7
            if pad:
                with self.cache.lock:
                    self.cache.sync.update({'state': 'repairing', 'n': n, 'pad': pad})
                self.log(f'SYNC ② 补齐：补发 {pad} x 0xFF')
                base = self._begin_phase()
                self.transport.write(b'\xff' * pad)
                event2, n2 = self._wait_time(deadline, base)
                self.log(f'SYNC ② 结果：{event2}（探测阶段的 INVALID 属正常步骤），消耗 {n2} 个 ACK')
                if event2 is None:
                    raise RuntimeError('补齐阶段没有收到 TIME 应答')
            else:
                with self.cache.lock:
                    self.cache.sync.update({'state': 'sending', 'n': n, 'pad': 0})
                self.log('SYNC ② 无需补齐：边界已对齐')

            # ③ 校时：发送真实日期包，只认实际包的 TIME 结果
            packet = Protocol.build_date_packet(datetime.now())
            with self.cache.lock:
                self.cache.sync.update({'state': 'sending'})
            self.log('SYNC ③ 发送真实日期包：' + ' '.join(f'{b:02X}' for b in packet))
            base = self._begin_phase()
            self.transport.write(packet)
            event3, n3 = self._wait_time(deadline, base)
            self.log(f'SYNC ③ 结果：{event3}，消耗 {n3} 个 ACK')
            if event3 is None:
                raise RuntimeError('真实日期包没有收到 TIME 应答')

            ok = (event3 == 'OK')
            with self.cache.lock:
                self.cache.sync.update({
                    'state': 'done' if ok else 'failed',
                    'result': event3,
                    'ack': self.last_ack,
                    'message': '校时成功（实际日期包返回 TIME,OK）' if ok
                               else '校时失败：实际日期包返回 TIME,INVALID',
                })
            self.log('SYNC 完成：' + self.cache.sync['message'])
        except Exception as exc:
            with self.cache.lock:
                self.cache.sync.update({'state': 'failed', 'message': f'校时事务失败：{exc}'})
            self.log('SYNC 失败：' + str(exc))

    def stop(self):
        self.running = False
        try:
            self.transport.close()
        except Exception:
            pass


# --------------------------------------------------------------------------- HTTP


def make_handler(host: Host, demo: bool):
    class Handler(BaseHTTPRequestHandler):
        server_version = 'EnvMonitor/1.0'

        def log_message(self, fmt, *args):        # 降低噪声
            return

        def _send(self, code, body=b'', ctype='application/json; charset=utf-8'):
            self.send_response(code)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(body)

        def _json(self, code, obj):
            self._send(code, json.dumps(obj, ensure_ascii=False).encode('utf-8'))

        def do_GET(self):
            path = urlparse(self.path).path
            if path in ('/', '/index.html'):
                page = os.path.join(STATIC_DIR, 'index.html')
                try:
                    with open(page, 'rb') as f:
                        self._send(200, f.read(), 'text/html; charset=utf-8')
                except FileNotFoundError:
                    self._send(404, '页面不存在：static/index.html'.encode('utf-8'),
                               'text/plain; charset=utf-8')
                return
            if path == '/api/data':
                self._json(200, host.cache.snapshot())
                return
            if path == '/api/log':
                self._json(200, {'lines': list(host.log_lines)[-80:]})
                return
            self._send(404, b'not found', 'text/plain; charset=utf-8')

        def do_POST(self):
            url = urlparse(self.path)
            qs = parse_qs(url.query)
            if url.path == '/api/sync':
                host.request_sync()
                self._json(202, {'accepted': True,
                                 'message': '已排队，成功与否看 sync.result（实际日期包的 TIME）'})
                return
            if demo and url.path.startswith('/api/debug/'):
                act = url.path.rsplit('/', 1)[-1]
                if act == 'fault':
                    on = qs.get('on', ['1'])[0] == '1'
                    host.transport.set_fault(on)
                    self._json(200, {'fault': on})
                    return
                if act == 'offset':
                    n = int(qs.get('n', ['0'])[0])
                    host.transport.inject_offset(n)
                    self._json(200, {'offset': n})
                    return
                if act == 'link':
                    on = qs.get('on', ['1'])[0] == '1'
                    host.transport.set_link(on)
                    self._json(200, {'link': on})
                    return
                if act == 'badtime':
                    # T6：发送一个"完整但非法"的 7 字节日期包（月份 13），
                    # 期望开发板回 TIME,INVALID 且不改写原时钟
                    pkt = bytes([26, 13, 2, 14, 23, 45, 3])
                    host.transport.write(pkt)
                    host.log('T6 注入非法日期包：' + ' '.join(f'{b:02X}' for b in pkt))
                    self._json(200, {'sent': pkt.hex(' '), 'expect': 'TIME,INVALID'})
                    return
                if act == 'send':
                    # 下发任意字节（十六进制），用于"为什么不能用 0x00 探测"等对照实验
                    raw = qs.get('hex', [''])[0].replace(' ', '')
                    try:
                        data = bytes.fromhex(raw)
                    except ValueError:
                        self._json(400, {'error': 'hex 参数不合法'})
                        return
                    host.transport.write(data)
                    host.log('DEBUG 下发 ' + ' '.join(f'{b:02X}' for b in data))
                    self._json(200, {'sent': data.hex(' '), 'len': len(data)})
                    return
            self._send(404, b'not found', 'text/plain; charset=utf-8')

    return Handler


# --------------------------------------------------------------------------- 入口


def main():
    ap = argparse.ArgumentParser(description='串口上报与手机网页监测 · 上位机')
    ap.add_argument('--demo', action='store_true', help='使用内置设备模拟器（无需硬件）')
    ap.add_argument('--serial', metavar='COM', help='真实串口，例如 COM3')
    ap.add_argument('--baud', type=int, default=115200)
    ap.add_argument('--tcp', type=int, metavar='PORT',
                    help='设备改走 TCP 接入（下一阶段 Wi-Fi/ESP 网关），例如 9000')
    ap.add_argument('--port', type=int, default=8765, help='HTTP 端口（0.0.0.0，手机可访问）')
    ap.add_argument('--http2', type=int, default=8766,
                    help='第二个 HTTP 端口，仅绑定 127.0.0.1（分层排错用），0 表示关闭')
    ap.add_argument('--host', default='0.0.0.0')
    ap.add_argument('--interval', type=float, default=2.0, help='演示模式的上报周期（秒）')
    args = ap.parse_args()

    if args.tcp:
        transport = TcpDeviceTransport('0.0.0.0', args.tcp)
        demo = False
        print(f'TCP 设备接入模式：监听 0.0.0.0:{args.tcp}（设备或 Wi-Fi 网关主动连入）')
    elif args.serial:
        transport = SerialTransport(args.serial, args.baud)
        demo = False
        print(f'串口模式：{args.serial} @ {args.baud}（断线后每 2 s 自动重连同一端口）')
    elif args.demo:
        transport = DemoTransport(interval=args.interval)
        demo = True
        print('演示模式：内置设备模拟器（ENV 每 %.1f s，可注入 ERR / 边界错位）' % args.interval)
    else:
        ap.error('请指定 --demo、--serial COMx 或 --tcp 9000 之一')

    host = Host(transport, demo=demo)
    httpd = ThreadingHTTPServer((args.host, args.port), make_handler(host, demo))
    print(f'HTTP（局域网/手机）：http://{args.host}:{args.port}/   本机：http://127.0.0.1:{args.port}/')
    httpd2 = None
    if args.http2:
        httpd2 = ThreadingHTTPServer(('127.0.0.1', args.http2), make_handler(host, demo))
        threading.Thread(target=httpd2.serve_forever, daemon=True).start()
        print(f'HTTP（仅本机回环）：http://127.0.0.1:{args.http2}/')
    if demo:
        print('注意：当前是模拟器数据，页面会显示"演示数据"，不能作为实板验收证据')
    print('按 Ctrl+C 停止')
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print('\n停止中…')
    finally:
        httpd.server_close()
        if httpd2 is not None:
            httpd2.shutdown()
            httpd2.server_close()
        host.stop()


if __name__ == '__main__':
    main()
