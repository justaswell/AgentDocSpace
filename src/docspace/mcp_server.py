from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from docspace import services
from docspace.auth import UserContext, current_user
from docspace.config import settings
from docspace.db import session_scope

import logging
_logger = logging.getLogger("docspace.qualification")

# ---- M15: Monkey-patch FastMCP 同步工具到线程池执行 ----
# FastMCP 1.29 对同步 def 工具直接在事件循环中调用（func_metadata.py:96），
# 任何慢 I/O（DB/LLM/文件）都会阻塞整个 uvicorn 事件循环导致全站 504。
# 此 patch 将同步工具函数包装为异步（通过 anyio.to_thread.run_sync 走线程池），
# 不阻塞事件循环。async 工具不受影响。ContextVar (current_user) 由 anyio 自动传播。
import anyio
import mcp.server.fastmcp.utilities.func_metadata as _fm

_orig_call_fn = _fm.FuncMetadata.call_fn_with_arg_validation


async def _patched_call_fn(self, fn, fn_is_async, arguments_to_validate,
                           arguments_to_pass_directly):
    """将同步工具函数包装为线程池执行，避免阻塞事件循环。"""
    if not fn_is_async:
        _orig_fn = fn

        async def _async_wrapped(**kwargs):
            return await anyio.to_thread.run_sync(lambda: _orig_fn(**kwargs))

        return await _orig_call_fn(self, _async_wrapped, True,
                                   arguments_to_validate,
                                   arguments_to_pass_directly)
    return await _orig_call_fn(self, fn, fn_is_async, arguments_to_validate,
                               arguments_to_pass_directly)


_fm.FuncMetadata.call_fn_with_arg_validation = _patched_call_fn

# ---- 改动 9 服务端上下文安全带：返回体积兜底 ----
# read/search 的行数/条数上限在 services/search 层已生效；这里是最后一道
# 防线——json 序列化超 max_return_bytes 时，递归截断最大的字符串字段
# （防超长单行/异常大页），并在 note 标注。list 不限制（单层目录天然安全）。
import functools
import json as _json


def _find_largest_str(node):
    """递归找最大的可截断字段：str 按字符数、list 按 json 序列化大小。

    返回 (容器, key/index, 大小, kind)；无则 None。list 整体截断
    （lines/matches 等由众多短元素组成，单元素截断无济于事）。
    """
    best = None

    def walk(container, key):
        nonlocal best
        v = container[key]
        if isinstance(v, dict):
            for k in v:
                walk(v, k)
        elif isinstance(v, list):
            try:
                size = len(_json.dumps(v, ensure_ascii=False))
            except Exception as e:
                _logger.debug("[MCP] 响应体积估算失败: %s", e)
                size = 0
            if best is None or size > best[2]:
                best = (container, key, size, "list")
            for i in range(len(v)):
                walk(v, i)
        elif isinstance(v, str) and (best is None or len(v) > best[2]):
            best = (container, key, len(v), "str")

    if isinstance(node, dict):
        for k in node:
            walk(node, k)
    return best


def _bounded(result: dict) -> dict:
    """返回前统一体积检查：超限时逐轮截断最大的字段（str 截半 / list 截半元素数）。"""
    for _ in range(4):
        try:
            size = len(_json.dumps(result, ensure_ascii=False, default=str))
        except Exception as e:
            _logger.warning("[MCP] 响应序列化失败，返回未裁剪结果: %s", e)
            return result
        if size <= settings.max_return_bytes:
            return result
        found = _find_largest_str(result)
        if found is None:
            return result
        container, key, ln, kind = found
        if kind == "list":
            container[key] = container[key][:max(1, len(container[key]) // 2)]
        else:
            keep = max(64, ln // 2)
            container[key] = container[key][:keep] + "…（返回体积超限，已截断，请分段读取）"
        result.setdefault("note", "返回体积超限，已截断部分内容（服务端安全带）")
    return result


def _bounded_result(func):
    """工具装饰器：返回值统一过 _bounded 体积检查。"""
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        return _bounded(func(*args, **kwargs))
    return wrapper

# json_response=True：streamable-HTTP 用 JSON 响应（MCP 规范合法模式），
# 对真实 agent 客户端（Claude Code 等）兼容，也便于测试与调试
# stateless_http=True：无状态模式，每次请求创建临时 transport，不追踪 session。
# 解决服务端重启后客户端持有旧 session ID 导致 404 "Session not found" 的问题。
# 代价：不支持 SSE 流式响应（本项目全部同步工具，不需要流式）。
# transport_security：默认仅放行 127.0.0.1/localhost（DNS rebinding 保护），
# 个人调试环境需支持局域网 IP 直接访问，故关闭 Host 校验；
# 生产部署建议恢复白名单（enable_dns_rebinding_protection=True + 显式 allowed_hosts）
mcp = FastMCP(
    "docspace",
    json_response=True,
    stateless_http=True,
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


def reset_session_manager() -> None:
    """测试辅助：重置 streamable-HTTP session manager。

    mcp 1.29 的 StreamableHTTPSessionManager 每实例只能 run() 一次（lifespan
    里启动），而 FastMCP 的 manager 是实例级懒缓存（streamable_http_app 首次
    调用时创建）。多测试模块各自进 lifespan 需独立实例——置 None 让下次
    streamable_http_app() 重建。生产 uvicorn 只调用一次 lifespan，无需此函数。

    stateless 模式下 session manager 不追踪 session（每次请求独立 transport），
    但 run() 仍需执行一次以初始化 task group。
    """
    mcp._session_manager = None


@mcp.tool(name="list", description="列出文档空间目录树：部门空间 → 文件夹 → 文档。路径如 \"技术部/项目\"")
@_bounded_result
def list_docs(path: str = "") -> dict:
    user = _user()
    with session_scope() as session:
        return services.list_docs(session, user, path)


@mcp.tool(name="stat", description="查看文档元数据：格式/大小/状态/页数/来源类型/置信度")
@_bounded_result
def stat_doc(path: str) -> dict:
    user = _user()
    with session_scope() as session:
        return services.stat_doc(session, user, path)


@mcp.tool(name="read", description="按段读取文档内容：page 参数按页读；或用 offset/limit 按行读。返回内容附带来源元数据 source_type/confidence（P5）；单次硬上限 1000 行，超限返回 truncated/note/next_offset")
@_bounded_result
def read_doc(path: str, page: int | None = None,
             offset: int | None = None, limit: int | None = None) -> dict:
    user = _user()
    with session_scope() as session:
        return services.read_doc(session, user, path, page=page, offset=offset, limit=limit)


@mcp.tool(name="search", description="全文搜索：关键词（默认）或 regex 正则；支持 dept/path 限定范围；返回 路径:行号 命中 + 上下文行 + 页码 + 来源元数据；单次硬上限 50 条，超限返回 total/note")
@_bounded_result
def search_docs(query: str, regex: bool = False, dept: str | None = None,
                path: str | None = None, context: int = 2) -> dict:
    user = _user()
    with session_scope() as session:
        from docspace.search import search_docs as run
        from docspace.search_cache import get, put

        scope = user.allowed_department_ids or []
        cached = get(user.tenant_id, query, regex, scope, dept=dept, path=path)
        if cached is not None:
            return cached
        result = run(session, user, query, regex=regex, dept=dept, path=path, context=context)
        put(user.tenant_id, query, regex, scope, result, dept=dept, path=path)
        return result


@mcp.tool(name="record_qa", description="沉淀问答对：agent 生成文档后记录 问题→引用文档IDs+回答摘要；引用的文档须在可见范围")
@_bounded_result
def record_qa(question: str, doc_ids: list[int],
              answer_summary: str = "", snippet: str = "") -> dict:
    user = _user()
    with session_scope() as session:
        from docspace.qa import record_qa as run
        return run(session, user, question, doc_ids, answer_summary, snippet)


@mcp.tool(name="find_qa", description="问答对库词法匹配（零 LLM 成本）：问题 → 已有问答对 + 文档引用 + 片段 + 命中次数")
@_bounded_result
def find_qa(question: str) -> dict:
    user = _user()
    with session_scope() as session:
        from docspace.qa import find_qa as run
        return run(session, user, question)


@mcp.tool(name="describe", description="云端视觉理解：prompt 由 agent 传入（不写死），对该页图像调用视觉 API；返回明确标注为视觉模型解读非原文；结果按 (页, prompt) 缓存")
@_bounded_result
def describe(page: int, prompt: str, path: str) -> dict:
    user = _user()
    with session_scope() as session:
        from docspace.vision import describe_page
        return describe_page(session, user, path, page, prompt)


@mcp.tool(name="get_images", description="获取文档的原始图片资源清单：图片文档直取原文件，PDF/OOXML 提取内嵌图；每张图附带短时效访问 URL（10 分钟，过期重新调用）；refresh=false 返回已登记资产（不触发重建），refresh=true 强制重新提取（对齐既有重建语义）")
@_bounded_result
def get_images(path: str, refresh: bool = False) -> dict:
    user = _user()
    with session_scope() as session:
        if refresh:
            return services.extract_images(session, user, path)  # 强制重建
        return services.list_images(session, user, path)  # 只读已登记资产


@mcp.tool(name="collect_qualifications",
           description="资质归集：从资质库读取已归集资质清单（含分类/领域/有效期，可按类别/领域过滤；每条附来源文档路径与图片访问 URL（10 分钟时效）；无资质库权限返回空清单+note")
@_bounded_result
def collect_qualifications(department: str | None = None, path: str | None = None,
                           category: str | None = None, domain: str | None = None,
                           refresh: bool = False) -> dict:
    """M17: MCP 只读资质库，不再支持 refresh 触发归集。归集由前端手动触发。"""
    from docspace.qualifications import list_qualifications as services_list_qualifications

    user = _user()
    if refresh:
        return {"qualifications": [], "note": "资质归集请通过管理后台手动触发，MCP 不再支持 refresh 归集"}
    with session_scope() as session:
        return services_list_qualifications(session, user, category, domain,
                                            department, path)


def _audit_write_doc(user: UserContext, path: str, doc_id: int | None,
                     result: str) -> None:
    """write_doc 审计留痕（ok/denied/failed，与 upload 同款口径）。"""
    from docspace.audit import log

    with session_scope() as session:
        log(session, user.tenant_id, user.user_id, "write_doc", "document",
            doc_id, detail=path, result=result)
        session.commit()


@mcp.tool(name="write_doc", description="知识库写回（llmwiki）：向部门 _wiki/ 目录写入/覆盖 md/txt 文档。path 必须以 _wiki/ 开头（知识库专用通道），部门原始文档不可写；返回 document_id/created")
@_bounded_result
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
