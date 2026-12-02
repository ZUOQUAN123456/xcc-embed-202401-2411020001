/**
 * @file    protocol.h
 * @brief   串口上报与手机网页监测 —— 设备端协议模块（STM32 HAL）
 *
 * 设计要点
 *  --------
 *  1) 每收到 1 个字节回一条 ACK,<累计计数>（与原课程协议一致，计数 255 后回 0）
 *  2) 收满 7 个字节做一次日期校验，回 TIME,OK / TIME,INVALID，然后清空缓冲
 *  3) 发送全部走环形缓冲 + proto_poll()，不在中断里阻塞等待
 *  4) 0xFF 探测不需要设备端配合：0xFF 在哪个字段都非法，自然得到 TIME,INVALID
 *
 * 接线（与课程板一致）
 *  --------
 *  USART1：PA9(TX) / PA10(RX)，115200 8N1
 *  DHT11 ：PC13（单总线）
 *  LCD   ：FSMC 并行接口
 */
#ifndef __PROTOCOL_H
#define __PROTOCOL_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/** 设备侧时钟（也可以用 RTC 代替，见 proto_apply_time） */
typedef struct {
    uint8_t year;      /**< 0..99，表示 2000+year */
    uint8_t month;     /**< 1..12   */
    uint8_t day;       /**< 1..31   */
    uint8_t hour;      /**< 0..23   */
    uint8_t minute;    /**< 0..59   */
    uint8_t second;    /**< 0..59   */
    uint8_t weekday;   /**< 0=周日 .. 6=周六 */
} proto_time_t;

/** 校时结果，供 LCD / 调试观察 */
typedef enum {
    PROTO_TIME_NONE = 0,
    PROTO_TIME_OK,
    PROTO_TIME_INVALID
} proto_time_result_t;

extern volatile proto_time_result_t proto_last_time_result;
extern proto_time_t proto_clock;
extern volatile uint8_t proto_ack_counter;

/* 初始化：清缓冲、复位计数；在 main() 里 HAL 初始化完成后调用一次 */
void proto_init(void);

/* 毫秒节拍：1 ms 调一次（SysTick 或定时器），用于软件时钟走时 */
void proto_tick_1ms(void);

/* 周期任务：在主循环里反复调用，负责把发送缓冲里的数据送出去 */
void proto_poll(void);

/* 串口接收：在 HAL_UART_RxCpltCallback 里对每个收到的字节调用 */
void proto_on_rx_byte(uint8_t byte);

/**
 * @brief 上报一次温湿度
 * @param temp_x10  温度 x10（如 236 表示 23.6 ℃）
 * @param hum_x10   相对湿度 x10（如 553 表示 55.3 %）
 * @param ok        1=有效，0=本次采集失败
 * @note  失败时发送 ERR,DHT11,<code>，由上层决定是否调用 proto_report_err
 */
void proto_report_env(int16_t temp_x10, uint16_t hum_x10, uint8_t ok);

/** 上报异常：ERR,<source>,<code>，例如 ERR,DHT11,3 */
void proto_report_err(const char *source, uint8_t code);

/** 开机标识：Hello,ENV-1 —— 上位机据此识别复位并清除旧的校时提示 */
void proto_report_hello(void);

/** 当前 7 字节日期包的校验结果（供测试使用） */
uint8_t proto_date_packet_valid(const uint8_t *packet);

#ifdef __cplusplus
}
#endif

#endif /* __PROTOCOL_H */
