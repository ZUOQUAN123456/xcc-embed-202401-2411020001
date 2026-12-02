# 08-10_02_PWM_BreathingLED —— 工程说明

STM32F407ZET6 + HAL：TIM10_CH1 输出 10 kHz PWM 驱动 PF6(L7)，K1(PE0) 经 EXTI0 记录候选边沿，
主循环 1 ms 采样消抖后循环切换 **常亮 / 闪烁 / 呼吸** 三种灯效。

## 一、目录

```
08-10_02_PWM_BreathingLED/
├─ README.md                本文件
├─ 参数计算.md               时钟、PWM、占空比、呼吸周期的代入过程
├─ CubeMX/配置清单.md        在 CubeMX 里应设置的项（引脚/定时器/NVIC）
└─ Keil工程/PWM_BreathingLED/
    ├─ PWM_BreathingLED.uvprojx   uVision5 工程（打开即可 Build）
    ├─ Core/
    │   ├─ main.c              时钟/GPIO/TIM6/TIM10 初始化 + MSP
    │   ├─ app.c / app.h       灯效状态机 + 按键消抖（核心逻辑）
    │   ├─ stm32f4xx_it.c       SysTick / TIM6_DAC / EXTI0 入口
    │   ├─ main.h, stm32f4xx_hal_conf.h
    ├─ Drivers/                精简 HAL + CMSIS（只保留 F407，自包含不依赖 pack）
    ├─ Objects/PWM_BreathingLED.hex   实测编译产物
    └─ 编译日志.txt             0 Error(s), 0 Warning(s)
```

实测编译（uVision 批处理，AC5）：

```
Program Size: Code=5344 RO-data=440 RW-data=44 ZI-data=1156
".\Objects\PWM_BreathingLED.axf" - 0 Error(s), 0 Warning(s).
```

复现命令：

```bat
"D:\Keil_v5\UV4\UV4.exe" -b "…\Keil工程\PWM_BreathingLED\PWM_BreathingLED.uvprojx" -o build.log
```

## 二、关键配置（与参数计算对应）

| 项 | 本工程取值 | 说明 |
| --- | --- | --- |
| 系统时钟 | HSE 8 MHz → PLL(8,336,2,7) → 168 MHz | APB1=42 MHz、APB2=84 MHz |
| TIM6 | PSC=83，ARR=999，更新中断 | 84 MHz → 1 kHz → **1 ms 节拍**；NVIC TIM6_DAC |
| TIM10 | PSC=20，ARR=799，PWM1，**低极性**，CCR1 预装载 | 168 MHz → **10 kHz**；CH1 → PF6(AF3) |
| PF6 | `GPIO_MODE_AF_PP` + `GPIO_AF3_TIM10` | 不再是普通 GPIO 输出 |
| PE0 | `GPIO_MODE_IT_FALLING` + 上拉，NVIC EXTI0 | K1 按下为低，下降沿进中断 |
| HAL 时基 | 保持 SysTick | 不与 TIM6 的应用节拍混用 |

## 三、程序结构（分工）

| 部分 | 职责 | 代码位置 |
| --- | --- | --- |
| EXTI0 中断 | 只置 `s_key_edge = 1`（候选事件），不消抖、不延时、不跑灯效 | `app.c: app_on_exti()` |
| TIM6 更新中断 | 只把 `s_ms++`（1 ms 应用时间） | `app.c: app_on_tick_1ms()` |
| 主循环 | 取事件（短临界区）、每 1 ms 采样 PE0、20 ms 消抖、切模式、按时间更新 CCR1 | `app.c: app_loop()` |
| TIM10 硬件 | 按 PSC/ARR/CCR1 持续输出 PWM，CPU 不参与 | `main.c: MX_TIM10_Init()` |

要点：

* `take_key_edge()` 用 `__disable_irq()/__enable_irq()` 包住"读+清"，避免读和清之间被 EXTI 打断丢事件；
* 事件标志只能表示"有候选事件"，不记录次数——这是本实验刻意保留的"中断捕获 + 主循环轮询"结构；
* 消抖在 1 ms 采样上累计：连续 20 ms 低电平确认按下，连续 20 ms 高电平确认释放，按住只切一次；
* 主循环里没有任何 `HAL_Delay`，灯效全部按"时间差"推进，呼吸/闪烁期间按键也能立即响应。

## 四、任务对应

| 任务 | 实现 |
| --- | --- |
| 任务1 固定占空比 | `Core/main.c` 顶部 `#define FIXED_CCR 0xFFFF`，改成 `0/200/400/800` 重新编译即可定格亮度（此时灯效不接管 CCR）；测完改回 `0xFFFF` |
| 任务2 三种灯效 | `app.c`: `MODE_ON` / `MODE_BLINK`（500 ms 翻转）/ `MODE_BREATH`（5 ms ±4）；上电默认常亮 |
| 任务3 按键循环 | EXTI0 记录 + 主循环 20 ms 消抖，顺序 常亮→闪烁→呼吸→常亮 |
| 任务4 呼吸改速 | `app.c` 顶部 `#define BREATH_VERSION_2S`：`1`=2 s，`0`=4 s（见 `参数计算.md`） |

## 五、测试记录表（可直接填进报告）

| 测试项 | 预测/预期 | 实测（自己填） | 判定 |
| --- | --- | --- | --- |
| 上电运行 | 默认常亮，CCR1=800 恒定低电平 | | |
| CCR1=0 | 有效低电平占空比 0%，LED 熄灭 | | |
| CCR1=200 | 25%，较暗 | | |
| CCR1=400 | 50%，中等亮度 | | |
| CCR1=800 | 100%，最亮 | | |
| 模式循环 | 每次按下依次 常亮→闪烁→呼吸，两轮稳定 | | |
| 长按 2 s | 只切换一次；松开稳定后可再次切换 | | |
| 闪烁周期 | 亮/灭各 500 ms，完整 1 s | | |
| 基础呼吸 | 完整周期约 2 s，变亮变暗对称 | | |
| 改速验证 | 只改 `BREATH_VERSION_2S`，PWM 仍 10 kHz，周期约 4 s | | |
| 运行响应 | 呼吸/闪烁过程中按键立即切换，不等待灯效结束 | | |

> 周期建议用视频统计多个完整周期取平均；有示波器时在 CCR1=200/400 测周期与占空比，
> 并注明仪器显示的是**高电平**占空比（与有效低电平占空比互补，50% 时相同）。
> 不要把按配置算出的理论值写成"仪器实测"。

## 六、思考题要点（可整理进报告）

1. **TIM6 与 TIM10 输入时钟为什么不同**：TIM6 挂在 APB1（42 MHz，定时器时钟 ×2 = 84 MHz），
   TIM10 挂在 APB2（84 MHz，×2 = 168 MHz）。核对位置：CubeMX Clock Configuration 里
   APB1/APB2 Timer clocks，或 RCC 寄存器 `RCC_CFGR.PPRE1/PPRE2` 与 `HAL_RCC_GetPCLK1Freq()`。
2. **PWM 频率与呼吸周期由谁决定**：PWM 频率 = TIM10 输入时钟/((PSC+1)(ARR+1))；
   呼吸周期 = 2 × (800/STEP) × 更新间隔，由软件节奏决定。二者独立，所以只改 STEP 就能改呼吸速度。
3. **低有效为什么 CCR1 越大越亮**：PWM1 + 低极性时，CNT<CCR1 期间输出低电平，LED 点亮，
   低电平占比 = CCR1/800；仪器若按高电平测，读数是 1 − 该值（50% 时两者相同）。
4. **`HAL_GPIO_EXTI_IRQHandler(GPIO_PIN_0)` 没有端口参数**：EXTI 的 0 号线固定对应 PIN0，
   GPIOA/B/C… 的 0 号脚共用 EXTI0，同一时刻只能有一个端口映射到 EXTI0（本实验是 PE0，
   SYSCFG 里 `EXTI0` 选 GPIOE）。所以处理函数只需给引脚号。
5. **是否还有轮询**：有。中断只把"发生过边沿"记成标志，真正判断仍靠主循环每 1 ms 采样。
   好处是中断极短、不阻塞；限制是标志只表示"有事件"，不计数，且主循环被长时间阻塞时会漏采样。
6. **主循环加 1 s 阻塞延时**：1 ms 采样停止，20 ms 消抖无法完成，按键确认延迟甚至丢失；
   呼吸/闪烁更新停摆（TIM6 仍中断，但 CCR1 没人改），表现为灯效卡住。
   依据：所有灯效与消抖都依赖主循环里的时间差判断。

## 七、与 CubeMX 的关系

工程里的初始化代码与 CubeMX 生成的一致（可直接在 CubeMX 里按 `CubeMX/配置清单.md` 重建并生成
`.ioc`）。本目录没有附 `.ioc`：`D:\ZUOQUAN\ZUOQUAN.ioc` 只是空白模板（仅 SWD + PF0 + SysTick），
需要按清单补齐 TIM6/TIM10/EXTI0 后另存为本工程的 `.ioc`。
