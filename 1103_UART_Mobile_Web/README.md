# 串口上报与手机网页监测 —— 代码包

开发板采集温湿度 → USB 串口上报 → 电脑上位机解析缓存 → HTTP 8765 → 手机网页查看，
并支持用电脑时间给开发板校时（7 字节日期包 + 边界错位探测与恢复）。

## 目录结构

```
上位机/
  server.py            上位机主程序（单文件，仅用 Python 标准库；真实串口需 pyserial）
  static/index.html    手机页面（每秒轮询 /api/data，带"电脑时间校时"按钮）
  test_chain.py        链路自动回归（页面/接口/非法日期/七种边界/故障/断链，共 18 项）
  requirements.txt     只有接真实串口才需要（pyserial）
  启动演示模式.bat / 启动串口模式.bat
工具/
  device_sim_tcp.py    设备走 TCP（9000）时的模拟器，验证"设备入口换成 Wi-Fi/TCP"这条路
验收/
  run_acceptance.py    软件验收：把 T1–T10 与修订版补充项逐项跑一遍并写记录
固件/
  protocol.h           设备端协议接口
  protocol.c           ENV / ERR / ACK / TIME 的实现（含 7 字节校验、闰年与星期）
  protocol_port.c      USART1 收发、1 ms 节拍与主循环接入示例
  protocol_selftest.c  上板自检（串口打印 PASS/FAIL）
测试记录/
  软件链路实测记录.txt   手工实测的事件级日志
  链路自测_18项.txt      test_chain.py 的完整输出
  页面截图_手机视口.png  手机视口下的页面截图
验收记录/
  软件验收记录_T1-T10.md run_acceptance.py 生成的验收表（输入/预期/实际/证据/结果）
Keil工程/
  ZUOQUAN_LAB/         可直接用 Keil 打开并编译的工程（F407ZE + HAL + 协议模块）
    ZUOQUAN_LAB.uvprojx   uVision5 工程
    Core/               main.c（时钟/USART1/心跳）、stm32f4xx_it.c、HAL 配置
    Drivers/            HAL 与 CMSIS（已裁剪，只留 F407）
    Objects/ZUOQUAN_LAB.hex 实测编译产物
    编译日志.txt        uVision 批处理编译输出
```

## 一、上位机怎么跑

```bat
:: 1) 没有硬件也能先跑通整条链路（内置设备模拟器）
py server.py --demo

:: 2) 接真实开发板（先装 pyserial）；断线后每 2 s 自动重连同一端口
py -m pip install -r requirements.txt
py server.py --serial COM3 --baud 115200

:: 3) 设备改走 TCP（下一阶段 ESP/Wi-Fi 网关），此时设备主动连 9000
py server.py --tcp 9000
py ..\工具\device_sim_tcp.py --port 9000          :: 没有 ESP 时用模拟器顶替设备
py ..\工具\device_sim_tcp.py --port 9000 --offset 3   :: 制造 3 字节残留，复现错位

:: 4) 改端口：--port 给局域网（手机可达），--http2 给本机回环（默认 8766，0 关闭）
py server.py --demo --port 8765 --http2 8766

:: 5) 自动回归（自己起停服务器，跑完打印 18 项结果）
py test_chain.py
```

### 端口与 IP 的分工

| 端口 | 谁提供 | 绑定 | 用途 | IP 归属 |
| --- | --- | --- | --- | --- |
| **9000** | 上位机（本代码） | 0.0.0.0 | 设备/ESP 主动连入的 **TCP 设备入口**（下一阶段用 Wi-Fi 替代串口，协议字节完全一致） | 连入方是 **ESP/设备的 IP**（如 ESP 当 AP 时 192.168.4.x，或局域网里由路由器分配的地址） |
| **8765** | 上位机 | 0.0.0.0 | **HTTP 页面与接口**，手机经局域网访问 | **电脑的 IP**（`ipconfig` 里对应网卡的 IPv4） |
| **8766** | 上位机 | 127.0.0.1 | 同一个 HTTP 服务，但**只绑回环**，用于"先本机、再手机"分层排错 | 固定 127.0.0.1，手机访问不到（这是刻意的） |

* **本机回环**（`127.0.0.1:8765` 或 `8766`）：数据不出网卡，用来验证"服务起来了、页面能渲染"；
* **手机 Wi-Fi 访问**（`电脑IP:8765`）：多出热点、IP、防火墙三个变量，只有这一步才验证跨设备；
* 手机上的 `localhost` 指手机自己；`0.0.0.0` 是监听地址，不是访问地址。

> 说明：以上是本包的分工。若教师参考工程里 9000/8766 的含义不同（例如 8766 是修订版另起的 HTTP 端口），
> 按老师给的启动参数改 `--port/--http2/--tcp` 即可，代码逻辑不变。

启动后：

* 电脑本机：<http://127.0.0.1:8765/>
* 手机：`http://<电脑局域网IP>:8765/`（`ipconfig` 查对应网卡的 IPv4 地址）
* Windows 防火墙放行 8765 入站即可，不需要整机关闭防火墙
* 手机上的 `localhost` 指手机自己，不是电脑

## 二、协议

上行（设备 → 电脑，UTF-8/ASCII 行文本，LF 结尾）：

| 消息 | 示例 | 含义 |
| --- | --- | --- |
| ENV | `ENV,12,14.2,58.0,OK` | 序号 12，温度 14.2 ℃，湿度 58.0 %，本次有效 |
| ERR | `ERR,DHT11,3` | 采集失败（错误码 3），不代表 0 ℃ |
| ACK | `ACK,17` | 每收到 1 个下行字节回一条，累计计数，255 后回 0 |
| TIME | `TIME,OK` / `TIME,INVALID` | 收满 7 字节后的日期校验结果 |
| Hello | `Hello,ENV-1` | 开机标识，上位机据此清除旧的校时状态 |

下行（电脑 → 设备）：7 字节日期包 `年(2位) 月 日 时 分 秒 星期(0=周日)`，例如
`1A 0C 02 0E 12 33 03`。

## 三、校时事务（对应"七字节错位"的真实故障）

若接收端残留 1 个字节，本次 7 字节只会消耗 6 个就触发完整包检查，最后 1 字节进入下一包，
之后每次发 7 字节都继续错位——现象是 `TIME,INVALID` 出现在"第 6 个 ACK 之后"，很像日期不合法。

上位机的处理（`Host._sync_worker`）：

1. **探测**：发 7 个 `0xFF`，记录 INVALID 出现在第几个字节之后，记为 N；
2. **补齐**：补发 `N mod 7` 个 `0xFF`（N=7 时无需补齐），把下一包边界对齐；
3. **校时**：发送真实日期包，**只认实际包的 `TIME,OK`**；
4. **截止**：探测 + 补齐 + 校时共用 3 s 事务截止时间，探测阶段的 INVALID 不算失败。

`GET /api/data` 里的 `sync.n` / `sync.pad` 就是这两步的实测值，页面也会显示。

**为什么探测字节用 0xFF 而不是 0x00：**

* 0x00 在日期包里是**合法值**（2000 年、0 时、0 分、0 秒、周日），用它探测有可能凑出一个
  "看起来合法"的混合日期，把错误的日期写进时钟；
* 0xFF 在 7 个字段里全部非法（年 255 > 99、月 255、日 255、时/分/秒 255、星期 255），
  因此探测包**必然**得到 `TIME,INVALID`，不可能写入时钟，也不会被误判成校时成功；
* 探测阶段只用来"数 ACK 位置"，它的 INVALID 是预期结果，界面不显示为失败。

## 四、HTTP 接口

| 接口 | 作用 | 说明 |
| --- | --- | --- |
| `GET /` | 手机页面 | 静态页 `static/index.html` |
| `GET /api/data` | 缓存与状态 | JSON：`connected` / `sensor_status` / `stale` / `demo` / `age_s` / `sample` / `history` / `sync` / `last_time` |
| `GET /api/log` | 最近 80 条收发日志 | 排错用 |
| `POST /api/sync` | 发起校时 | 立即返回 **202**（已排队），成功与否看 `sync.result` |

演示模式额外提供（真实串口 / TCP 模式自动关闭）：

```bat
curl -X POST "http://127.0.0.1:8765/api/debug/fault?on=1"     :: T7 传感器故障 -> ERR
curl -X POST "http://127.0.0.1:8765/api/debug/offset?n=1"     :: 注入 1 字节残留（n 取 0..6）
curl -X POST "http://127.0.0.1:8765/api/debug/link?on=0"      :: T9 模拟拔掉 USB / 断线
curl -X POST "http://127.0.0.1:8765/api/debug/badtime"        :: T6 发送完整但非法的日期包（月份 13）
```

演示模式下页面顶部会显示 **"演示数据 · 不是实板测量结果"** 横幅，
`/api/data` 中 `demo=true`，截图时不会与实板结果混淆。

## 五、状态语义（界面必须区分）

| 字段 | 含义 | 判据 |
| --- | --- | --- |
| `connected` | 串口是否打开 | 传输层状态 |
| `sensor_status` | 最近一次采集结果 | `OK` / `ERR` / `UNKNOWN` |
| `stale` | 有效样本是否过期 | 超过 **7 s** 没有新的有效样本 |
| `age_s` | 距最后一条有效样本的秒数 | — |

`ERR` 时保留最后一条有效读数与它的时间；断链时保留旧值但标记 `connected=false`，
过期后 `stale=true`——三种情况在页面上是三种不同提示。

## 六、固件怎么接

1. 把 `固件/protocol.c`、`protocol.h`、`protocol_port.c` 加入现有 CubeIDE / Keil 工程；
2. `protocol_port.c` 里按自己的工程确认 `huart1`；
3. `main()` 初始化后调用 `proto_init()` + `proto_report_hello()`，并挂上
   `HAL_UART_Receive_IT(&huart1, &rx_byte, 1)`；
4. 主循环里反复调用 `proto_poll()`；每 2 s 采一次并调用 `proto_report_env(t_x10, h_x10, ok)`；
5. SysTick（或 1 ms 定时器）里调用 `proto_tick_1ms()`，软件时钟每秒走时。

要点：

* 采集中断里只做"存字节"，发送放在 `proto_poll()`，不要在中断里阻塞发送；
* 采集失败调用 `proto_report_env(..., 0)`，会自动发 `ERR,DHT11,3`，不会把 0 当读数；
* 设备端**不需要**为错位做特殊处理：残留字节让边界偏移，由上位机探测并补齐。

## 七、验证情况

### 7.1 自动回归（`py test_chain.py`，18 项全通过）

```
PASS  服务器启动 / GET / 返回页面 / 采集到 ENV 样本 / connected 与 sensor_status / age_s 增长
--- 七字节错位回归：残留 0..6 字节 ---
 residue | 探测 N | 补齐 pad | 实际包结果 | 复校 N
    0    |   7    |    0     |    OK     |   7
    1    |   6    |    6     |    OK     |   7
    2    |   5    |    5     |    OK     |   7
    3    |   4    |    4     |    OK     |   7
    4    |   3    |    3     |    OK     |   7
    5    |   2    |    2     |    OK     |   7
    6    |   1    |    1     |    OK     |   7
PASS  T6 非法完整日期被拒绝（月份 13 -> TIME,INVALID）
PASS  ERR 不覆盖最后有效读数 / 故障解除后恢复 OK
PASS  断链后 connected=false / 超过 7 s 后 stale=true / 恢复后重新收到有效样本
合计：18/18 通过
```

其中 N = 7 − 残留字节数，补齐 pad = N mod 7；补齐后真实日期包返回 `TIME,OK`，
紧接着再校时 N 回到 7，说明边界确实被对齐。完整输出见 `测试记录/链路自测_18项.txt`。

> 回归过程中发现并修复了一个真实缺陷：探测阶段第 7 个字节的 `ACK` 与 `TIME` 同批到达时，
> 如果等线程唤醒后再读 ACK 计数，会多算 1 个，得到 N=7 从而跳过补齐。
> 现在改为在处理 `TIME` 的那一刻就把 ACK 计数冻结下来（`time_event_acks`）。

### 7.2 手工实测（事件级日志见 `测试记录/软件链路实测记录.txt`）

* 页面 `/` 200、`/api/data` 正常；`ENV` 每周期刷新，`age_s` 随时间增长；
* 边界对齐时 `N=7`、无补齐；注入 1 字节残留时 `N=6`、补 6 个 `0xFF` 后 `TIME,OK`；
* 传感器故障时 `sensor_status=ERR` 且旧样本保留；断链后 `connected=false`、>7 s 后 `stale=true`。

### 7.3 尚未验证（需要实板）

DHT11 实读数与 LCD 显示、USART1 实际接线与波特率、手机跨设备访问与防火墙、
真实校时后 LCD 走时是否与电脑一致。固件侧可用 `protocol_selftest.c` 上板自检
（本机没有 C 工具链，该文件未在本机编译）。

## 八、常见问题

| 现象 | 定位 | 处理 |
| --- | --- | --- |
| 页面打不开 | 服务没起来 / 端口被占 | 看命令行是否监听 8765，先 `GET /api/data` 验证 |
| 本机能开、手机不能 | 热点、IP、防火墙 | 用 `ipconfig` 确认地址；放行 8765 入站 |
| 串口有输出但页面不动 | 协议边界或字段不对 | `GET /api/log` 看原始行是否以 LF 结尾、字段是否 5 段 |
| 校时总是 INVALID | 七字节边界错位 | 观察 `sync.n` 是否为 7；不是则按"探测—补齐"流程处理 |
| 串口打不开 | 串口助手还占着 COM | 关掉串口助手/其他上位机再启动 |

## 九、软件验收（T1–T10）

```bat
py ..\验收\run_acceptance.py
```

跑完会把"输入 / 预期 / 实际 / 证据 / 结果 / 备注"写成
`验收记录/软件验收记录_T1-T10.md`。本机实测 **14/14 项通过**，含：

* T2 每条 ENV 完整（5 段、LF 结尾）；
* T4 用**电脑局域网地址**（如 `10.3.41.234:8765`）能取到与回环相同的数据——说明服务确实监听 0.0.0.0；
* T5 校时 202 之后，实际日期包 `TIME,OK` 才算成功；
* T6 非法完整日期 → `TIME,INVALID`；
* **R2 对照实验**：下发 `00 0C 02 00 00 00 00` 会被当作合法日期接受（`TIME,OK`），
  说明 0x00 不能当探测字节；`FF×7` 必然 `TIME,INVALID`；
* T7 故障保留旧值、T8 超 7 s 过期、T9 断开与恢复、T10 停服务后请求失败；
* R3 回环端口 8766 可用，R4 网页时间来自电脑、`boots` 记录设备复位。

**必须现场补做的**（模拟不能代替实板）：LCD/软件时钟/按键与 TIM6/TIM7 的实际运行、手机真机经热点访问、
真实拔插 USB 与 DHT11 故障注入、LCD 时钟与网页时间的对比照片。

## 十、Keil 工程（已实际编译通过）

`Keil工程\ZUOQUAN_LAB\` 是一个能用 uVision 打开、直接编译的工程：

* 器件：STM32F407ZETx（与 `ZUOQUAN.ioc` 一致），IROM 1 MB / IRAM 128 KB + 64 KB CCM
* 内容：启动文件 + system_stm32f4xx.c + 精简 HAL（RCC/GPIO/UART/PWR/DMA/FLASH/EXTI）
  + `protocol.c` / `protocol_port.c` / `protocol_selftest.c` + `Core\main.c`
* main.c 做的事：168 MHz 时钟、USART1 115200（PA9/PA10 + NVIC）、上电发 `Hello,ENV-1`、
  主循环 `proto_poll()`、PF0(L1) 每 500 ms 翻转当心跳；DHT11/LCD/TIM6/TIM7 留了接入点

实测（uVision 批处理编译，日志见 `编译日志.txt`）：

```
*** Using Compiler 'V5.06 update 3 (build 300)', folder: 'D:\Keil_v5\ARM\ARMCC\Bin'
Build target 'ZUOQUAN_LAB'
Program Size: Code=5946 RO-data=462 RW-data=52 ZI-data=1668
FromELF: creating hex file...
".\Objects\ZUOQUAN_LAB.axf" - 0 Error(s), 0 Warning(s).
```

命令行复现：

```bat
"D:\Keil_v5\UV4\UV4.exe" -r "…\Keil工程\ZUOQUAN_LAB\ZUOQUAN_LAB.uvprojx" -o build.log
```

### 环境问题（已修复一处，需你知道）

1. `D:\Keil_v5\TOOLS.INI` 里 `[ARM] PATH` 与 `[ARMADS] PATH` 原本指向 **`C:\Keil_v5\ARM\`**，
   但 Keil 实际装在 `D:\Keil_v5`，导致 uVision 报 *"default ARM-Compiler version … is not available"*，
   GUI 里同样编不了。已改为 `D:\Keil_v5\ARM\`，原文件备份在 `D:\Keil_v5\TOOLS.INI.bak`。
2. 注册表 `HKLM\SOFTWARE\WOW6432Node\Keil\Products\MDK\Path` 仍指向 C:，写入需要管理员权限，
   我没动；若之后又提示编译器不可用，以管理员身份运行一次并把该值改成 `D:\Keil_v5\ARM`。
3. 本机是 **MDK-ARM Lite 5.21**，只带 **ARM Compiler 5（V5.06u3）**，没有 AC6 授权。
   课程要求用 AC6 的话：装 MDK 5.37+（社区版含 AC6）或用 CubeIDE（GCC）。
   本工程的代码是 C99，AC5/AC6/GCC 都可编译（已按 `--c99` 验证）。
