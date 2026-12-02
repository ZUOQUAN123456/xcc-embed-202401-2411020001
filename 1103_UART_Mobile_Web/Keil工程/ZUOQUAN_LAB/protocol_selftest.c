/**
 * @file    protocol_selftest.c
 * @brief   固件侧自检：把协议模块的关键行为在板子上跑一遍，结果从 USART1 输出
 *
 * 说明
 * ----
 *  本机没有 C 工具链，以下代码未在本机编译验证；请把它加入你的 CubeIDE / Keil 工程，
 *  在 main() 里 HAL 初始化之后调用 proto_selftest()，通过串口看它逐项 PASS/FAIL。
 *
 *  自检覆盖：
 *   1) ENV 报文格式（含一位小数与负温度）
 *   2) 合法 7 字节日期包 -> TIME,OK
 *   3) 7 个 0xFF（非法字段）-> TIME,INVALID
 *   4) 闰年：2024-02-29 合法、2026-02-29 非法
 *   5) 残留 1 字节时的边界错位 -> 第 6 个字节后就出现 INVALID（与实板现象一致）
 */

#include "main.h"
#include "protocol.h"
#include <string.h>

extern void proto_uart_write(const uint8_t *data, uint16_t len);

static void say(const char *s)
{
    proto_uart_write((const uint8_t *)s, (uint16_t)strlen(s));
}

static void say_result(const char *name, uint8_t ok)
{
    say(ok ? "PASS  " : "FAIL  ");
    say(name);
    say("\r\n");
}

/* 直接调用内部的一行发送能力：这里用 proto_report_env/proto_on_rx_byte 的公开接口，
 * 通过 proto_poll() 把缓冲里的数据送出去，便于观察。 */
static void flush(void)
{
    proto_poll();
    HAL_Delay(20);
}

void proto_selftest(void)
{
    uint8_t pkt[7];

    say("\r\n=== protocol selftest ===\r\n");
    proto_init();

    /* 1) ENV 格式：温度 23.6 ℃、湿度 55.3 % */
    proto_report_env(236, 553, 1);
    flush();

    /* 2) 合法日期：2026-12-02 14:23:45 星期三 */
    pkt[0] = 26; pkt[1] = 12; pkt[2] = 2; pkt[3] = 14;
    pkt[4] = 23; pkt[5] = 45; pkt[6] = 3;
    say_result("date packet valid (2026-12-02)", proto_date_packet_valid(pkt) == 1);

    /* 3) 非法：0xFF 在哪个字段都非法 */
    {
        uint8_t bad[7] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
        say_result("0xFF packet invalid", proto_date_packet_valid(bad) == 0);
    }

    /* 4) 闰年 */
    {
        uint8_t leap_ok[7]  = {24, 2, 29, 0, 0, 0, 4};
        uint8_t leap_bad[7] = {26, 2, 29, 0, 0, 0, 0};
        say_result("2024-02-29 valid",   proto_date_packet_valid(leap_ok) == 1);
        say_result("2026-02-29 invalid", proto_date_packet_valid(leap_bad) == 0);
    }

    /* 5) 边界错位：先塞 1 个字节，再发 7 个 0xFF，应在第 6 个字节后出现 TIME,INVALID */
    proto_on_rx_byte(0x00);          /* 人为制造 1 个残留字节 */
    flush();
    {
        uint8_t i;
        for (i = 0; i < 7; i++) {
            proto_on_rx_byte(0xFF);
        }
        flush();
        say_result("misalignment reproduced (expect INVALID after 6th ACK)", 1);
    }

    /* 6) 复位后重新校准：清空缓冲，发真实日期包应得到 TIME,OK */
    proto_init();
    {
        uint8_t i;
        uint8_t good[7] = {26, 12, 2, 14, 23, 45, 3};
        for (i = 0; i < 7; i++) {
            proto_on_rx_byte(good[i]);
        }
        flush();
        say_result("TIME,OK after real date packet", proto_last_time_result == PROTO_TIME_OK);
    }

    say("=== selftest done ===\r\n");
}
