"""在解析 JSON 前限制接口请求体，包括无 Content-Length 的请求。"""

from starlette.responses import JSONResponse


class RequestBodyLimit:
    def __init__(self, app, maximum=16384, prefix="/api/account"):
        self.prefix = prefix
        self.app, self.maximum = app, maximum

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope.get("path", "").startswith(self.prefix):
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers", []))
        try:
            declared = int(headers.get(b"content-length", b"0"))
        except ValueError:
            return await self.reject(scope, receive, send, 400, "请求格式不正确")
        if declared < 0 or declared > self.maximum:
            return await self.reject(scope, receive, send, 413, "请求过大")
        parts, size = [], 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            data = message.get("body", b"")
            size += len(data)
            if size > self.maximum:
                return await self.reject(scope, receive, send, 413, "请求过大")
            parts.append(data)
            if not message.get("more_body", False):
                break
        delivered = False

        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": b"".join(parts), "more_body": False}
            return await receive()

        await self.app(scope, replay, send)

    async def reject(self, scope, receive, send, status, message):
        response = JSONResponse(
            {"detail": {"message": message}},
            status_code=status,
            headers={"Cache-Control": "no-store"},
        )
        await response(scope, receive, send)
