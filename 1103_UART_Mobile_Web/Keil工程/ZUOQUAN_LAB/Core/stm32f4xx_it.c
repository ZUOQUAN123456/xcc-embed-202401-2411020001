/**
 * @file    stm32f4xx_it.c
 * @brief   最小中断入口：SysTick 与 USART1
 */
#include "main.h"
#include "protocol.h"

void NMI_Handler(void)        { while (1) { } }
void HardFault_Handler(void)  { while (1) { } }
void MemManage_Handler(void)  { while (1) { } }
void BusFault_Handler(void)   { while (1) { } }
void UsageFault_Handler(void) { while (1) { } }
void SVC_Handler(void)        { }
void DebugMon_Handler(void)   { }
void PendSV_Handler(void)     { }

void SysTick_Handler(void)
{
    HAL_IncTick();
    proto_tick_1ms();
}

void USART1_IRQHandler(void)
{
    HAL_UART_IRQHandler(&huart1);
}
