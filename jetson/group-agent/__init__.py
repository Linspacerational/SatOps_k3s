"""
SatOps Group Agent (L3) - 卫星群组管理 Agent

部署在选定卫星(kubeedge/Jetson)上，职责：
- 管理 3-5 颗 L4 Edge Agent 卫星
- 汇聚异常检测结果
- 本地 LLM (llama.cpp 3B) 推理决策
- 星地链路中断时离线自治
"""
