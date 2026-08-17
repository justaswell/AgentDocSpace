from mcp.server.fastmcp import FastMCP

from docspace import services
from docspace.auth import UserContext, current_user
from docspace.db import session_scope

# json_response=True：streamable-HTTP 用 JSON 响应（MCP 规范合法模式），
# 对真实 agent 客户端（Claude Code 等）兼容，也便于测试与调试
mcp = FastMCP("docspace", json_response=True)


def _user() -> UserContext:
    user = current_user.get()
    if user is None:
        raise PermissionError("未认证：请提供有效的 API key")
    return user


@mcp.tool(name="list", description="列出文档空间目录树：部门空间 → 文件夹 → 文档。路径如 \"技术部/项目\"")
def list_docs(path: str = "") -> dict:
    user = _user()
    with session_scope() as session:
        return services.list_docs(session, user, path)


@mcp.tool(name="stat", description="查看文档元数据：格式/大小/状态/页数/来源类型/置信度")
def stat_doc(path: str) -> dict:
    user = _user()
    with session_scope() as session:
        return services.stat_doc(session, user, path)


@mcp.tool(name="read", description="按段读取文档内容：page 参数按页读；或用 offset/limit 按行读。返回内容附带来源元数据 source_type/confidence（P5）")
def read_doc(path: str, page: int | None = None,
             offset: int | None = None, limit: int | None = None) -> dict:
    user = _user()
    with session_scope() as session:
        return services.read_doc(session, user, path, page=page, offset=offset, limit=limit)


@mcp.tool(name="search", description="全文搜索：关键词（默认）或 regex 正则；支持 dept/path 限定范围；返回 路径:行号 命中 + 上下文行 + 页码 + 来源元数据")
def search_docs(query: str, regex: bool = False, dept: str | None = None,
                path: str | None = None, context: int = 2) -> dict:
    user = _user()
    with session_scope() as session:
        from docspace.search import search_docs as run
        from docspace.search_cache import get, put

        scope = user.allowed_department_ids or []
        cached = get(user.tenant_id, query, regex, scope)
        if cached is not None:
            return cached
        result = run(session, user, query, regex=regex, dept=dept, path=path, context=context)
        put(user.tenant_id, query, regex, scope, result)
        return result
