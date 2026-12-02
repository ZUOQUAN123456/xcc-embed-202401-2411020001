/**
 * @file    app.h
 * @brief   灯效与按键逻辑（不直接操作寄存器，只调用 HAL）
 */
#ifndef __APP_H
#define __APP_H

#include "main.h"

/** 初始化：上电进入常亮模式 */
void app_init(void);

/** 主循环里反复调用：取按键事件、消抖、按时间条件更新灯效 */
void app_loop(void);

/** EXTI 回调里调用：只记录"有候选边沿"，不做消抖、延时或灯效 */
void app_on_exti(uint16_t pin);

/** TIM6 1 ms 回调里调用：只推进应用时间 */
void app_on_tick_1ms(void);

/** 直接设定比较值（任务1 固定占空比用），会同时停掉灯效对 CCR 的接管 */
void app_set_ccr_fixed(uint16_t ccr);

/** 当前比较值，便于调试 */
uint16_t app_get_ccr(void);

/** 当前模式编号 0/1/2，便于调试 */
uint8_t app_get_mode(void);

#endif
