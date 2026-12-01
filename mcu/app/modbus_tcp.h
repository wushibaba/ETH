#ifndef MODBUS_TCP_H
#define MODBUS_TCP_H

#include <stdint.h>

/*
 * MCU 侧 ZHM22 Modbus TCP 服务接口。
 *
 * 主循环负责调用 ModbusSim_Process()；1 ms SysTick 只调用
 * ModbusSim_Tick1ms() 递增采样节拍，避免在中断中生成遥测数据。
 */
void ModbusTcp_Init(void);
void ModbusSim_Tick1ms(void);
void ModbusSim_Process(void);

/* 调试计数器：已处理的 Modbus PDU 数量和返回的协议异常数量。 */
extern volatile uint32_t g_modbus_request_count;
extern volatile uint32_t g_modbus_exception_count;

#endif

