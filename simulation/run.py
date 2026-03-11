"""启动 Basilisk 仿真服务"""

import uvicorn

if __name__ == "__main__":
    uvicorn.run(
        "simulation.server:app",
        host="0.0.0.0",
        port=8800,
        log_level="info",
    )
