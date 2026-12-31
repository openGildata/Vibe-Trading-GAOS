import uvicorn

from app import config

if __name__ == "__main__":
    # 监听地址/端口来自 config.toml 的 [server]（VQ_HOST / VQ_PORT 可覆盖）
    uvicorn.run("app.main:app", host=config.HOST, port=config.PORT, reload=False)
