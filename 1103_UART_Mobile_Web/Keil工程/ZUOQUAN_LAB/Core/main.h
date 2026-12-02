#ifndef __MAIN_H
#define __MAIN_H

#ifdef __cplusplus
extern "C" {
#endif

#include "stm32f4xx_hal.h"

void Error_Handler(void);
extern UART_HandleTypeDef huart1;

#ifdef __cplusplus
}
#endif

#endif
