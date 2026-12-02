/**
 * @file    app.c
 * @brief   PWM 调光 + 三模式灯效 + 按键消抖
 *
 * 结构分工（报告里要讲清楚）：
 *   EXTI0 中断      —— 只把"可能有按键"记成候选事件（一行代码）
 *   TIM6 更新中断   —— 只把应用时间 s_ms 加一（1 ms 节拍）
 *   主循环 app_loop —— 取走事件、按 1 ms 采样消抖、切换模式、按时间更新 CCR1
 *   TIM10 硬件      —— 按 PSC/ARR/CCR1 持续输出 PWM，CPU 不参与
 *
 * 呼吸周期 = 2 * (800 / BREATH_STEP) * BREATH_INTERVAL_MS
 *   基础版 STEP=4, 间隔 5 ms  ->  2.00 s
 *   改速版 STEP=2, 间隔 5 ms  ->  4.00 s   （PWM 频率与 CCR 范围都不变）
 */
#include "app.h"

/* ===== 2 s / 4 s 两种呼吸速度的切换开关 ===== */
#define BREATH_VERSION_2S   0          /* 1 = 基础版(2 s)，0 = 改速版(4 s) */
#if BREATH_VERSION_2S
  #define BREATH_STEP           4      /* 每次 +-4 */
#else
  #define BREATH_STEP           2      /* 每次 +-2 */
#endif
#define BREATH_INTERVAL_MS      5      /* 每 5 ms 更新一次 */
#define BREATH_MAX              800    /* CCR1 上限 = ARR+1 */

#define KEY_DEBOUNCE_MS         20     /* 连续 20 ms 低电平确认按下；高电平 20 ms 确认释放 */
#define BLINK_HALF_MS           500    /* 闪烁：每 500 ms 翻转，完整周期 1 s */

typedef enum {
    MODE_ON = 0,        /* 常亮：CCR1 = 800 */
    MODE_BLINK,         /* 闪烁：0/800 每 500 ms 切换 */
    MODE_BREATH,        /* 呼吸：每 5 ms 加减 BREATH_STEP */
    MODE_COUNT
} led_mode_t;

/* ---- 中断与主循环共享的状态 ---- */
static volatile uint8_t  s_key_edge = 0;      /* EXTI 置位：有候选边沿 */
static volatile uint32_t s_ms = 0;            /* TIM6 累加：应用时间 */

/* ---- 仅主循环访问 ---- */
static led_mode_t s_mode = MODE_ON;
static uint16_t   s_ccr = BREATH_MAX;
static int8_t     s_dir = -1;                 /* 呼吸方向：-1 变暗，+1 变亮 */
static uint32_t   s_last_breath = 0;
static uint32_t   s_last_blink = 0;
static uint32_t   s_last_sample = 0;
static uint16_t   s_low_ms = 0;
static uint16_t   s_high_ms = 0;
static uint8_t    s_pressed = 0;
static uint8_t    s_fixed = 0;                /* 1 = 任务1 固定占空比，灯效不接管 */

/* 取走候选事件：多步操作放进短临界区，避免读-清之间被中断打断 */
static uint8_t take_key_edge(void)
{
    uint8_t v;
    __disable_irq();
    v = s_key_edge;
    s_key_edge = 0;
    __enable_irq();
    return v;
}

void app_set_ccr(uint16_t ccr)
{
    if (ccr > BREATH_MAX) {
        ccr = BREATH_MAX;
    }
    s_ccr = ccr;
    __HAL_TIM_SET_COMPARE(&htim10, TIM_CHANNEL_1, ccr);
}

uint16_t app_get_ccr(void) { return s_ccr; }
uint8_t  app_get_mode(void) { return (uint8_t)s_mode; }

void app_set_ccr_fixed(uint16_t ccr)
{
    s_fixed = 1;
    app_set_ccr(ccr);
}

void app_on_tick_1ms(void)
{
    s_ms++;
}

void app_on_exti(uint16_t pin)
{
    if (pin == GPIO_PIN_0) {
        s_key_edge = 1;          /* 只记候选事件，不做任何处理 */
    }
}

/* 模式切换：重置亮度/方向/计时基准，保证每次进入都稳定可重复 */
static void app_enter_mode(led_mode_t mode)
{
    s_mode = mode;
    switch (mode) {
    case MODE_ON:
        s_ccr = BREATH_MAX;
        s_dir = -1;
        break;
    case MODE_BLINK:
        s_ccr = BREATH_MAX;      /* 从"亮"开始 */
        s_last_blink = s_ms;
        break;
    case MODE_BREATH:
        s_ccr = 0;               /* 从最暗开始，先变亮 */
        s_dir = +1;
        s_last_breath = s_ms;
        break;
    default:
        break;
    }
    app_set_ccr(s_ccr);
}

static void app_next_mode(void)
{
    if (s_fixed) {
        return;
    }
    app_enter_mode((led_mode_t)(((uint8_t)s_mode + 1) % MODE_COUNT));
}

/* 按时间条件推进灯效；全部是非阻塞判断 */
static void app_update_effect(void)
{
    if (s_fixed) {
        return;
    }
    switch (s_mode) {
    case MODE_ON:
        break;

    case MODE_BLINK:
        if ((uint32_t)(s_ms - s_last_blink) >= BLINK_HALF_MS) {
            s_last_blink += BLINK_HALF_MS;
            app_set_ccr(s_ccr ? 0 : BREATH_MAX);
        }
        break;

    case MODE_BREATH: {
        if ((uint32_t)(s_ms - s_last_breath) >= BREATH_INTERVAL_MS) {
            int32_t v;
            s_last_breath += BREATH_INTERVAL_MS;
            v = (int32_t)s_ccr + (int32_t)s_dir * BREATH_STEP;
            if (v >= BREATH_MAX) {
                v = BREATH_MAX;
                s_dir = -1;
            } else if (v <= 0) {
                v = 0;
                s_dir = +1;
            }
            app_set_ccr((uint16_t)v);
        }
        break;
    }

    default:
        break;
    }
}

/* 每 1 ms 采样一次按键，做 20 ms 消抖 */
static void app_key_sample(void)
{
    uint8_t low;

    if (s_ms == s_last_sample) {
        return;                                  /* 还没到下一个 1 ms */
    }
    s_last_sample = s_ms;

    low = (HAL_GPIO_ReadPin(GPIOE, GPIO_PIN_0) == GPIO_PIN_RESET) ? 1 : 0;

    if (low) {
        if (s_low_ms < 1000) {
            s_low_ms++;
        }
        s_high_ms = 0;
    } else {
        if (s_high_ms < 1000) {
            s_high_ms++;
        }
        s_low_ms = 0;
    }

    if (!s_pressed && s_low_ms >= KEY_DEBOUNCE_MS) {   /* 连续低电平：确认按下 */
        s_pressed = 1;
        s_high_ms = 0;
        app_next_mode();                              /* 按住不放只会走这一次 */
    } else if (s_pressed && s_high_ms >= KEY_DEBOUNCE_MS) { /* 连续高电平：确认释放 */
        s_pressed = 0;
        s_low_ms = 0;
    }
}

void app_init(void)
{
    s_mode = MODE_ON;
    s_ccr = BREATH_MAX;
    s_dir = -1;
    s_ms = 0;
    s_key_edge = 0;
    s_last_sample = 0;
    s_low_ms = 0;
    s_high_ms = 0;
    s_pressed = 0;
    s_fixed = 0;
    app_set_ccr(BREATH_MAX);          /* 上电默认常亮 */
}

void app_loop(void)
{
    if (take_key_edge() && !s_pressed) {
        s_low_ms = 0;                 /* 有候选边沿，重新开始计低电平时长 */
    }
    app_key_sample();
    app_update_effect();
}
