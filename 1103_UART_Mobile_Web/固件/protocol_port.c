/**
 * @file    protocol_port.c
 * @brief   把协议模块接到具体工程：USART1 收发 + 1 ms 节拍 + 主循环调用示例
 *
 * 使用步骤
 * --------
 *  1) 把 protocol.c / protocol.h / protocol_port.c 加入工程（CubeIDE 直接拖入，Keil 加入分组）
 *  2) CubeMX 里确认 USART1 = Asynchronous, 115200 8N1, 使能 NVIC 的 USART1 全局中断
 *  3) main() 里 HAL 初始化后：
 *         proto_init();
 *         proto_report_hello();          // 开机标识
 *         HAL_UART_Receive_IT(&huart1, &rx_byte, 1);
 *  4) while(1) 里：
 *         proto_poll();                  // 发送缓冲
 *         if (采集周期到) proto_report_env(t_x10, h_x10, ok);
 *  5) SysTick 回调（或 1 ms 定时器）里调 proto_tick_1ms();
 *  6) HAL_UART_RxCpltCallback 里调 proto_on_rx_byte(rx_byte) 并重新挂接收。
 *
 * 注意
 * ----
 *  * 采集失败时不要传 0：调用 proto_report_env(0, 0, 0) 会自动发 ERR,DHT11,3
 *  * 不要在中断里直接 HAL_UART_Transmit：本模块用环形缓冲，在 proto_poll() 中统一发送
 *  * 七字节错位不需要设备端特殊处理：残留字节会让边界偏移，上位机负责探测与补齐
 */

#include "main.h"          /* CubeMX 生成：HAL 头文件与 huart1 等句柄 */
#include "protocol.h"

/* 按你的工程修改这一行：所用的串口句柄 */
extern UART_HandleTypeDef huart1;
#define PROTO_UART  (&huart1)

/* 接收单字节缓冲（HAL 中断方式） */
static uint8_t s_rx_byte;

/* 供协议模块调用的阻塞发送：每次一小段，超时 10 ms，不会长时间占用 CPU */
void proto_uart_write(const uint8_t *data, uint16_t len)
{
    HAL_UART_Transmit(PROTO_UART, (uint8_t *)data, len, 10);
}

/* 接收中断回调：逐字节交给协议层（ACK 与七字节校验都在里面） */
void HAL_UART_RxCpltCallback(UART_HandleTypeDef *huart)
{
    if (huart->Instance == USART1) {
        proto_on_rx_byte(s_rx_byte);
        HAL_UART_Receive_IT(PROTO_UART, &s_rx_byte, 1);
    }
}

/* 1 ms 节拍：可以放在 SysTick_Handler 里，也可以放在 1 ms 定时器回调里 */
void proto_systick_1ms(void)
{
    proto_tick_1ms();
}

/* ---------------------------------------------------------------------------
 * 主循环示例（伪代码，按自己的任务结构改写）
 * ---------------------------------------------------------------------------
 *
 *   int main(void)
 *   {
 *       HAL_Init();
 *       SystemClock_Config();
 *       MX_GPIO_Init();
 *       MX_FSMC_Init();          // LCD
 *       MX_TIM6_Init();
 *       MX_TIM7_Init();
 *       MX_USART1_UART_Init();
 *       DHT11_Init();
 *
 *       proto_init();
 *       proto_report_hello();
 *       HAL_UART_Receive_IT(&huart1, &s_rx_byte, 1);
 *
 *       uint32_t t_sample = HAL_GetTick();
 *       while (1) {
 *           proto_poll();                          // ① 发送缓冲
 *
 *           if (HAL_GetTick() - t_sample >= 2000) { // ② 2 s 采一次
 *               t_sample = HAL_GetTick();
 *               int16_t  t_x10;
 *               uint16_t h_x10;
 *               uint8_t  ok = DHT11_Read(&t_x10, &h_x10);
 *               proto_report_env(t_x10, h_x10, ok); // 失败自动发 ERR
 *               LCD_ShowEnv(t_x10, h_x10, ok, proto_clock);// 本地显示继续工作
 *           }
 *           LCD_Task();                            // ③ 本地任务不被打断
 *       }
 *   }
 */
