from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from docspace import services
from docspace.auth import UserContext, current_user
from docspace.db import session_scope

# json_response=True：streamable-HTTP 用 JSON 响应（MCP 规范合法模式），
# 对真实 agent 客户端（Claude Code 等）兼容，也便于测试与调试
# transport_security：默认仅放行 127.0.0.1/localhost（DNS rebinding 保护），
# 个人调试环境需支持局域网 IP 直接访问，故关闭 Host 校验；
# 生产部署建议恢复白名单（enable_dns_rebinding_protection=True + 显式 allowed_hosts）
mcp = FastMCP(
    "docspace",
    json_response=True,
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=False,
        allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*"],
        allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"],
    ),
)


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


@mcp.tool(name="record_qa", description="沉淀问答对：agent 生成文档后记录 问题→引用文档IDs+回答摘要；引用的文档须在可见范围")
def record_qa(question: str, doc_ids: list[int],
              answer_summary: str = "", snippet: str = "") -> dict:
    user = _user()
    with session_scope() as session:
        from docspace.qa import record_qa as run
        return run(session, user, question, doc_ids, answer_summary, snippet)


@mcp.tool(name="find_qa", description="问答对库词法匹配（零 LLM 成本）：问题 → 已有问答对 + 文档引用 + 片段 + 命中次数")
def find_qa(question: str) -> dict:
    user = _user()
    with session_scope() as session:
        from docspace.qa import find_qa as run
        return run(session, user, question)


@mcp.tool(name="describe", description="云端视觉理解：prompt 由 agent 传入（不写死），对该页图像调用视觉 API；返回明确标注为视觉模型解读非原文；结果按 (页, prompt) 缓存")
def describe(page: int, prompt: str, path: str) -> dict:
    user = _user()
    with session_scope() as session:
        from docspace.vision import describe_page
        return describe_page(session, user, path, page, prompt)


def _audit_write_doc(user: UserContext, path: str, doc_id: int | None,
                     result: str) -> None:
    """write_doc 审计留痕（ok/denied/failed，与 upload 同款口径）。"""
    from docspace.audit import log

    with session_scope() as session:
        log(session, user.tenant_id, user.user_id, "write_doc", "document",
            doc_id, detail=path, result=result)
        session.commit()


@mcp.tool(name="write_doc", description="知识库写回（llmwiki）：向部门 _wiki/ 目录写入/覆盖 md/txt 文档。path 必须以 _wiki/ 开头（知识库专用通道），部门原始文档不可写；返回 document_id/created")
def write_doc(department: str, path: str, content: str) -> dict:
    user = _user()
    try:
        with session_scope() as session:
            result = services.write_doc(session, user, department, path, content)
        _audit_write_doc(user, path, result["document_id"], "ok")
        return result
    except PermissionError:
        _audit_write_doc(user, path, None, "denied")
        raise
    except Exception:
        _audit_write_doc(user, path, None, "failed")
        raise
