#ifndef __MAIN_H
#define __MAIN_H

#ifdef __cplusplus
extern "C" {
#endif

#include "stm32f4xx_hal.h"

void Error_Handler(void);
void HAL_TIM_MspPostInit(TIM_HandleTypeDef *htim);
void HAL_TIM_PWM_MspInit(TIM_HandleTypeDef *htim);
void HAL_TIM_Base_MspInit(TIM_HandleTypeDef *htim);

extern TIM_HandleTypeDef htim6;      /* 1 ms 应用节拍 */
extern TIM_HandleTypeDef htim10;     /* PWM 输出，CH1 -> PF6 */

#ifdef __cplusplus
}
#endif

#endif
