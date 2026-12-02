/**
 * @file    protocol.c
 * @brief   设备端协议实现：ENV / ERR / ACK / TIME 与七字节校时
 */
#include "protocol.h"
#include <string.h>

/* ------------------------------------------------------------------ 外部依赖
 * 只需要两个东西：一个发送函数、一个 1 ms 节拍。
 * 这里默认用 USART1 阻塞发送（每次只发 1 个字节，不会长时间阻塞）。
 * 如果你的工程有自己的 printf 重定向，把 proto_uart_write 换成它即可。
 */
extern void proto_uart_write(const uint8_t *data, uint16_t len);   /* 见 protocol_port.c */

void proto_uart_write(const uint8_t *data, uint16_t len);

/* 1 ms 节拍计数，用于软件时钟 */
static volatile uint32_t s_ms_tick = 0;

/* ------------------------------------------------------------------ 状态 */
proto_time_t            proto_clock = {26, 1, 1, 0, 0, 0, 4};
volatile uint8_t        proto_ack_counter = 0;
volatile proto_time_result_t proto_last_time_result = PROTO_TIME_NONE;

static uint8_t  s_rx_buf[7];        /* 7 字节日期包缓冲 */
static uint8_t  s_rx_len = 0;       /* 已收字节数：残留会导致边界错位，这正是要复现的现象 */
static uint8_t  s_tx_buf[512];      /* 发送环形缓冲 */
static volatile uint16_t s_tx_head = 0;
static volatile uint16_t s_tx_tail = 0;
static uint16_t s_env_seq = 0;      /* 采集序号 */

/* ------------------------------------------------------------------ 内部工具 */

static uint8_t is_leap(uint8_t yy)
{
    uint16_t y = (uint16_t)(2000 + yy);
    return (uint8_t)(((y % 4 == 0) && (y % 100 != 0)) || (y % 400 == 0));
}

static uint8_t days_in_month(uint8_t yy, uint8_t mm)
{
    static const uint8_t d[12] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
    if (mm == 2 && is_leap(yy)) {
        return 29;
    }
    if (mm >= 1 && mm <= 12) {
        return d[mm - 1];
    }
    return 0;
}

/* 把 n 按十进制写进 buf，返回写入长度 */
static uint8_t u2a(uint8_t *buf, uint32_t v)
{
    uint8_t tmp[10];
    uint8_t n = 0, i;
    do {
        tmp[n++] = (uint8_t)('0' + (v % 10));
        v /= 10;
    } while (v && n < sizeof(tmp));
    for (i = 0; i < n; i++) {
        buf[i] = tmp[n - 1 - i];
    }
    return n;
}

/* 十进制一位小数：236 -> "23.6"；-15 -> "-1.5" */
static uint8_t fixed1(uint8_t *buf, int32_t x10)
{
    uint8_t n = 0;
    if (x10 < 0) {
        buf[n++] = '-';
        x10 = -x10;
    }
    n += u2a(buf + n, (uint32_t)(x10 / 10));
    buf[n++] = '.';
    buf[n++] = (uint8_t)('0' + (x10 % 10));
    return n;
}

static void tx_push(const uint8_t *data, uint16_t len)
{
    uint16_t i;
    for (i = 0; i < len; i++) {
        uint16_t next = (uint16_t)((s_tx_head + 1) % sizeof(s_tx_buf));
        if (next == s_tx_tail) {          /* 缓冲满：丢新数据，保证不阻塞 */
            return;
        }
        s_tx_buf[s_tx_head] = data[i];
        s_tx_head = next;
    }
}

/* 拼一行并整行入队，避免多段入队被其他任务打断 */
static void tx_line(const uint8_t *body, uint16_t len)
{
    tx_push(body, len);
    tx_push((const uint8_t *)"\n", 1);
}

/* ------------------------------------------------------------------ 对外接口 */

void proto_init(void)
{
    s_rx_len = 0;
    s_tx_head = 0;
    s_tx_tail = 0;
    s_env_seq = 0;
    proto_ack_counter = 0;
    proto_last_time_result = PROTO_TIME_NONE;
    memset(s_rx_buf, 0, sizeof(s_rx_buf));
}

void proto_tick_1ms(void)
{
    s_ms_tick++;
    if (s_ms_tick % 1000 != 0) {
        return;
    }
    /* 软件时钟走时：每秒进 1 秒，级联到分、时、日（含闰年与星期） */
    proto_clock.second++;
    if (proto_clock.second < 60) {
        return;
    }
    proto_clock.second = 0;
    proto_clock.minute++;
    if (proto_clock.minute < 60) {
        return;
    }
    proto_clock.minute = 0;
    proto_clock.hour++;
    if (proto_clock.hour < 24) {
        return;
    }
    proto_clock.hour = 0;
    proto_clock.day++;
    proto_clock.weekday = (uint8_t)((proto_clock.weekday + 1) % 7);
    if (proto_clock.day <= days_in_month(proto_clock.year, proto_clock.month)) {
        return;
    }
    proto_clock.day = 1;
    proto_clock.month++;
    if (proto_clock.month <= 12) {
        return;
    }
    proto_clock.month = 1;
    proto_clock.year = (uint8_t)((proto_clock.year + 1) % 100);
}

void proto_poll(void)
{
    static uint8_t chunk[64];
    uint16_t n = 0;
    while (s_tx_tail != s_tx_head && n < sizeof(chunk)) {
        chunk[n++] = s_tx_buf[s_tx_tail];
        s_tx_tail = (uint16_t)((s_tx_tail + 1) % sizeof(s_tx_buf));
    }
    if (n) {
        proto_uart_write(chunk, n);       /* 阻塞发送一小段，通常 < 1 ms */
    }
}

uint8_t proto_date_packet_valid(const uint8_t *packet)
{
    uint8_t yy = packet[0], mm = packet[1], dd = packet[2];
    uint8_t hh = packet[3], mi = packet[4], ss = packet[5], wd = packet[6];

    if (yy > 99 || mm < 1 || mm > 12) {
        return 0;
    }
    if (dd < 1 || dd > days_in_month(yy, mm)) {
        return 0;
    }
    if (hh > 23 || mi > 59 || ss > 59) {
        return 0;
    }
    if (wd > 6) {
        return 0;
    }
    return 1;
}

void proto_on_rx_byte(uint8_t byte)
{
    uint8_t line[16];
    uint8_t n = 0;

    /* ① 每收到一个字节回一条 ACK,<累计计数>：计数 255 后回 0 */
    proto_ack_counter++;
    n = (uint8_t)(n + 3);
    memcpy(line, "ACK", 3);
    n = (uint8_t)(3 + u2a(line + 3, proto_ack_counter));
    tx_line(line, n);

    /* ② 收满 7 字节校验一次日期 */
    s_rx_buf[s_rx_len++] = byte;
    if (s_rx_len < 7) {
        return;
    }
    s_rx_len = 0;

    if (proto_date_packet_valid(s_rx_buf)) {
        proto_clock.year    = s_rx_buf[0];
        proto_clock.month   = s_rx_buf[1];
        proto_clock.day     = s_rx_buf[2];
        proto_clock.hour    = s_rx_buf[3];
        proto_clock.minute  = s_rx_buf[4];
        proto_clock.second  = s_rx_buf[5];
        proto_clock.weekday = s_rx_buf[6];
        proto_last_time_result = PROTO_TIME_OK;
        tx_line((const uint8_t *)"TIME,OK", 7);
    } else {
        proto_last_time_result = PROTO_TIME_INVALID;
        tx_line((const uint8_t *)"TIME,INVALID", 12);
    }
}

void proto_report_env(int16_t temp_x10, uint16_t hum_x10, uint8_t ok)
{
    uint8_t body[48];
    uint8_t n = 0;

    if (!ok) {
        proto_report_err("DHT11", 3);
        return;
    }

    s_env_seq++;
    memcpy(body, "ENV,", 4);
    n = 4;
    n = (uint8_t)(n + u2a(body + n, s_env_seq));
    body[n++] = ',';
    n = (uint8_t)(n + fixed1(body + n, temp_x10));
    body[n++] = ',';
    n = (uint8_t)(n + fixed1(body + n, (int32_t)hum_x10));
    memcpy(body + n, ",OK", 3);
    n = (uint8_t)(n + 3);
    tx_line(body, n);
}

void proto_report_err(const char *source, uint8_t code)
{
    uint8_t body[48];
    uint8_t n = 0;
    uint8_t sl = (uint8_t)strlen(source);
    if (sl > 20) {
        sl = 20;
    }
    memcpy(body, "ERR,", 4);
    n = 4;
    memcpy(body + n, source, sl);
    n = (uint8_t)(n + sl);
    body[n++] = ',';
    n = (uint8_t)(n + u2a(body + n, code));
    tx_line(body, n);
}

void proto_report_hello(void)
{
    tx_line((const uint8_t *)"Hello,ENV-1", 11);
}
