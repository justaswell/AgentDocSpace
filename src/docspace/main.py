from docspace.auth import AuthMiddleware
from docspace.mcp_server import mcp

app = mcp.streamable_http_app()
app.add_middleware(AuthMiddleware)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
