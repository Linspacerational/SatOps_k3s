"""启动 Group Agent"""

import uvicorn

if __name__ == "__main__":
    uvicorn.run(
        "group_agent.main:app",
        host="0.0.0.0",
        port=8081,
        log_level="info",
    )
