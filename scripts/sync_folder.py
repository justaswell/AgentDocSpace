"""本地目录 → 文档空间部门：增量同步（纯标准库，不装依赖、不连数据库）。

两种认证方式，按有没有给同步密钥自动选择：

1. 同步密钥（推荐，脚本专用）：`--sync-key` 或环境变量 `DOCSPACE_SYNC_KEY`。
   走 `/api/sync/knowledge-bases`，不登录、不需要密码；密钥在后台「同步密钥」里可看可重置。
   该接口没有"删除单个文档"，改内容只能整库清空后重传（本脚本即执行清空重传）。

2. 后台账号（兼容旧用法）：`--user/--password`（或 `DOCSPACE_ADMIN_PASSWORD`）、`--token`。
   走 `/api/admin/*`，按路径逐条增删，能跳过未变化的文件。

用法:
  python3 scripts/sync_folder.py \\
      --server http://114.219.56.37:54932 \\
      --sync-key '后台复制的 64 位同步密钥' \\
      --dept 共享区 --src /home/TZagent/资料

  python3 scripts/sync_folder.py ... --watch 60          # 常驻，每 60 秒扫一次
  python3 scripts/sync_folder.py ... --dry-run           # 只打印不执行
  python3 scripts/sync_folder.py ... --dest-prefix 2026方案/   # 落到部门子目录

账号模式的同步规则（部门内路径唯一，改内容必须换文档 id）:
  1. 远端没有该路径            → 上传（新增）
  2. 远端有、内容或修改时间变了 → 先删旧文档再上传（更新，doc_id 会变，QA/资产随旧文档消失）
  3. 远端有且未变              → 跳过
  4. 本地已删除的文件          → 只有 --delete-remote 时才删远端，且必须配 --dest-prefix

密钥模式的同步规则：每一轮都是「清空整库 → 分批全量上传」，因此 delete/hash/full 等参数不生效。
密码与密钥都建议放环境变量，避免留在 shell 历史里。
"""
import argparse
import base64
import hashlib
import json
import os
import sys
import time
import uuid
from urllib import error as urlerror
from urllib import parse, request

JUNK_NAMES = {"thumbs.db", "desktop.ini", ".ds_store"}
STATE_DIR = ".docspace-sync"
SYNC_BASE = "/api/sync/knowledge-bases"


def _env_int(name, default):
    try:
        return int(os.environ.get(name) or default)
    except ValueError:
        return default


# 与服务端 DOCSPACE_KNOWLEDGE_BASE_SYNC_MAX_* 对齐；两边不一致时服务端会返回 400。
SYNC_MAX_FILES = _env_int("DOCSPACE_KNOWLEDGE_BASE_SYNC_MAX_FILES", 100)
SYNC_MAX_BATCH_MB = _env_int("DOCSPACE_KNOWLEDGE_BASE_SYNC_MAX_BATCH_MB", 50)


class ApiError(Exception):
    """接口调用失败（含 HTTP 非 2xx 与服务端 detail 文案）。"""


def _http(method, url, body=None, headers=None, timeout=60):
    req = request.Request(url, data=body, method=method)
    for key, val in (headers or {}).items():
        req.add_header(key, val)
    try:
        with request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urlerror.HTTPError as exc:
        return exc.code, exc.read()
    except urlerror.URLError as exc:
        raise ApiError("连接失败：%s（%s）" % (url, exc.reason))
    except OSError as exc:
        raise ApiError("连接失败：%s（%s）" % (url, exc))


def _parse(res):
    status, raw = res
    text = raw.decode("utf-8", "replace")
    try:
        data = json.loads(text) if text else None
    except ValueError:
        data = text
    if status == 401:
        raise ApiError("登录已失效（401）：请检查账号密码")
    if status >= 400:
        detail = data.get("detail") if isinstance(data, dict) else data
        raise ApiError("HTTP %s：%s" % (status, detail))
    return data


def _multipart(fields, filename, payload):
    """手搓 multipart：filename 原样写 UTF-8 字节，服务端按 UTF-8 解出中文路径。"""
    boundary = "----docspace" + uuid.uuid4().hex
    parts = []
    for key, val in fields.items():
        parts.append(("--%s\r\n" % boundary).encode())
        parts.append(('Content-Disposition: form-data; name="%s"\r\n\r\n' % key).encode())
        parts.append(val.encode("utf-8"))
        parts.append(b"\r\n")
    parts.append(("--%s\r\n" % boundary).encode())
    safe = filename.replace('"', "%22").replace("\r", "").replace("\n", "")
    parts.append(
        ('Content-Disposition: form-data; name="file"; filename="%s"\r\n' % safe).encode("utf-8"))
    parts.append(b"Content-Type: application/octet-stream\r\n\r\n")
    parts.append(payload)
    parts.append(b"\r\n")
    parts.append(("--%s--\r\n" % boundary).encode())
    return b"".join(parts), "multipart/form-data; boundary=" + boundary


class Client(object):
    """管理后台 API 客户端（token 过期自动重登一次）。"""

    def __init__(self, server, user, password, token, timeout):
        self.base = server.rstrip("/") + "/api/admin"
        self.user = user
        self.password = password
        self.timeout = timeout
        self.token = token

    def _login(self):
        body = json.dumps({"username": self.user, "password": self.password}).encode()
        data = _parse(_http("POST", self.base + "/login", body,
                            {"Content-Type": "application/json"}, 30))
        token = (data or {}).get("token")
        if not token:
            raise ApiError("登录失败：%r" % (data,))
        return token

    def _auth(self):
        if not self.token:
            self.token = self._login()
        return {"Authorization": "Bearer " + self.token}

    def json(self, method, path, body=None, headers=None, timeout=None):
        extra = dict(headers or {})
        extra.update(self._auth())
        res = _http(method, self.base + path, body, extra, timeout or self.timeout)
        if res[0] == 401 and self.user and self.password:
            self.token = None
            extra.update(self._auth())
            res = _http(method, self.base + path, body, extra, timeout or self.timeout)
        return _parse(res)

    def list_docs(self, dept):
        docs, page = {}, 1
        while True:
            query = parse.urlencode({"dept": dept, "page": page, "page_size": 200})
            data = self.json("GET", "/docs?" + query)
            items = (data or {}).get("items") or []
            for item in items:
                docs[item["path"]] = {"id": item["id"],
                                      "size": item.get("size_bytes") or 0,
                                      "status": item.get("status")}
            total = (data or {}).get("total") or 0
            if not items or page * 200 >= total:
                break
            page += 1
        return docs

    def upload(self, dept, rel, full):
        with open(full, "rb") as handle:
            payload = handle.read()
        body, ctype = _multipart({"dept": dept}, rel, payload)
        try:
            out = self.json("POST", "/upload", body, {"Content-Type": ctype})
        except ApiError as exc:
            return {"error": str(exc)}
        if isinstance(out, list) and out:
            return out[0]
        return {"error": "响应格式异常：%r" % (out,)}

    def delete(self, doc_id):
        return self.json("DELETE", "/docs/%d" % doc_id)


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def walk_local(src, ext_filter):
    src = os.path.abspath(src)
    found = []
    for root, dirs, files in os.walk(src):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(files):
            full = os.path.join(root, name)
            rel = os.path.relpath(full, src).replace(os.sep, "/")
            if any(part.startswith(".") for part in rel.split("/")):
                continue
            if name.lower() in JUNK_NAMES or name.startswith("~$"):
                continue
            if ext_filter and name.rsplit(".", 1)[-1].lower() not in ext_filter:
                continue
            try:
                info = os.stat(full)
            except OSError:
                continue
            found.append({"rel": rel, "full": full,
                          "size": info.st_size, "mtime": int(info.st_mtime)})
    return found


def load_state(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, dict) and isinstance(data.get("files"), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"files": {}}


def save_state(path, state):
    folder = os.path.dirname(os.path.abspath(path))
    if folder and not os.path.isdir(folder):
        os.makedirs(folder)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, path)


def decide(args, item, remote_doc, entry):
    """返回 new / replace / skip。"""
    if remote_doc is None:
        return "new"
    if args.full:
        return "replace"
    if (entry and entry.get("doc_id") == remote_doc["id"]
            and entry.get("size") == item["size"] and entry.get("mtime") == item["mtime"]):
        return "skip"
    if entry is None and remote_doc["size"] == item["size"]:
        # 无本地记录但远端同尺寸：大概率就是同一份，先跳过避免无谓的删+传
        return "skip"
    if args.hash:
        current = sha256_of(item["full"])
        item["sha256"] = current
        if entry and entry.get("sha256") == current:
            return "skip"
    return "replace"


def run_pass(args, client, state, prefix):
    remote = client.list_docs(args.dept)
    local = walk_local(args.src, args.ext_filter)
    local_rels = set()
    stats = {"new": 0, "upd": 0, "skip": 0, "del": 0, "fail": 0}
    failed = []

    for item in local:
        rel = prefix + item["rel"]
        local_rels.add(rel)
        doc = remote.get(rel)
        entry = state["files"].get(rel)
        action = decide(args, item, doc, entry)

        if action == "skip":
            stats["skip"] += 1
            if args.verbose:
                print("  [跳过] %s" % rel)
            continue

        if action == "replace" and args.no_replace:
            print("  [保留] %s（内容有变化，但指定了 --no-replace）" % rel)
            stats["skip"] += 1
            continue

        tag = "[新增]" if action == "new" else "[更新]"
        print("  %s %s" % (tag, rel))
        if args.dry_run:
            stats["new" if action == "new" else "upd"] += 1
            continue

        if action == "replace":
            try:
                client.delete(doc["id"])
            except ApiError as exc:
                print("      删除旧文档失败：%s" % exc)
                stats["fail"] += 1
                failed.append((rel, str(exc)))
                continue

        result = client.upload(args.dept, rel, item["full"])
        if result.get("error"):
            print("      上传失败：%s" % result["error"])
            stats["fail"] += 1
            failed.append((rel, result["error"]))
            continue

        stats["upd" if action == "replace" else "new"] += 1
        record = {"size": item["size"], "mtime": item["mtime"],
                  "doc_id": result.get("id"), "status": result.get("status")}
        if "sha256" in item:
            record["sha256"] = item["sha256"]
        state["files"][rel] = record

    if args.delete_remote:
        for rel in sorted(remote):
            if not rel.startswith(prefix) or rel in local_rels:
                continue
            print("  [删除] %s" % rel)
            if args.dry_run:
                stats["del"] += 1
                continue
            try:
                client.delete(remote[rel]["id"])
                stats["del"] += 1
                state["files"].pop(rel, None)
            except ApiError as exc:
                print("      删除失败：%s" % exc)
                stats["fail"] += 1
                failed.append((rel, str(exc)))

    return stats, failed


class SyncKeyClient(object):
    """同步密钥客户端：只走 `/api/sync/*`，不登录、不碰账号密码。"""

    def __init__(self, server, key, timeout, max_files, max_batch_mb):
        self.base = server.rstrip("/") + SYNC_BASE
        self.key = key
        self.timeout = timeout
        self.max_files = max_files
        self.max_bytes = max_batch_mb * 1024 * 1024

    def _call(self, method, path, payload=None):
        headers = {"Authorization": "Bearer " + self.key}
        body = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        status, raw = _http(method, self.base + path, body, headers, self.timeout)
        text = raw.decode("utf-8", "replace")
        try:
            data = json.loads(text) if text else None
        except ValueError:
            data = text
        if status == 401:
            raise ApiError("同步密钥无效或已停用（401）：请在后台「同步密钥」重新获取")
        if status >= 400:
            detail = data.get("detail") if isinstance(data, dict) else data
            if isinstance(detail, dict):
                detail = detail.get("message") or detail.get("code") or detail
            raise ApiError("HTTP %s：%s" % (status, detail))
        return data

    def list_bases(self):
        return self._call("GET", "") or {"items": []}

    def clear(self, kb_id):
        return self._call("POST", "/%d/clear" % kb_id) or {}

    def upload(self, kb_id, documents):
        return self._call("POST", "/%d/documents" % kb_id, {"documents": documents}) or {}


def find_base(bases, name):
    for item in bases:
        if item.get("name") == name:
            return item
    visible = "、".join(i.get("name") or "" for i in bases) or "（无）"
    raise ApiError("找不到名为 %r 的知识库；当前密钥可见：%s" % (name, visible))


def flatten_paths(nodes, out):
    for node in nodes or []:
        if node.get("type") == "directory":
            flatten_paths(node.get("children"), out)
        else:
            out.append(node.get("path"))


def batches(items, max_files, max_bytes):
    """按文件数与原始字节数切批；Base64 膨胀由服务端另行校验。"""
    batch, size = [], 0
    for path, data in items:
        if batch and (len(batch) >= max_files or size + len(data) > max_bytes):
            yield batch
            batch, size = [], 0
        batch.append((path, data))
        size += len(data)
    if batch:
        yield batch


def run_sync_pass(args, client, prefix):
    """清空重传：同步接口不提供单文档删除，内容变化只能整库重来。"""
    base = find_base((client.list_bases() or {}).get("items") or [], args.dept)
    local = walk_local(args.src, args.ext_filter)
    remote_paths = []
    flatten_paths(base.get("children"), remote_paths)
    print("  远端 %d 个文档，本地 %d 个文件；本轮将清空后全量重传" % (
        len(remote_paths), len(local)))

    if args.dry_run:
        for item in local:
            print("  [将上传] %s%s" % (prefix, item["rel"]))
        stats = {"new": len(local), "upd": 0, "skip": 0, "del": len(remote_paths), "fail": 0}
        return stats, []

    cleared = client.clear(base["id"])
    print("  已清空：删除 %s 个，剩余 %s 个" % (cleared.get("deleted"), cleared.get("remaining")))

    payload = []
    for item in local:
        try:
            with open(item["full"], "rb") as handle:
                payload.append((prefix + item["rel"], handle.read()))
        except OSError as exc:
            print("  [读取失败] %s：%s" % (item["rel"], exc))

    uploaded, failed, skipped = 0, 0, 0
    failures = []
    for batch in batches(payload, client.max_files, client.max_bytes):
        documents = [{"path": path, "content_base64": base64.b64encode(data).decode()}
                     for path, data in batch]
        try:
            out = client.upload(base["id"], documents)
        except ApiError as exc:
            failed += len(batch)
            failures.extend((path, str(exc)) for path, _ in batch)
            continue
        rows = out.get("results") or []
        for row in rows:
            if row.get("error"):
                failed += 1
                failures.append((row.get("path"), row["error"]))
            elif row.get("skipped"):
                skipped += 1
            else:
                uploaded += 1
        if not rows and out.get("failed"):
            failed += len(batch)
            failures.append(("（整批）", "服务端返回失败但未给出明细"))

    stats = {"new": uploaded, "upd": 0, "skip": skipped,
             "del": int(cleared.get("deleted") or 0), "fail": failed}
    return stats, failures


def build_parser():
    parser = argparse.ArgumentParser(
        description="把本地目录增量同步到文档空间某个部门（纯标准库，无需数据库）")
    parser.add_argument("--server", required=True, help="服务地址，如 http://1.2.3.4:54932")
    parser.add_argument("--sync-key",
                        help="同步密钥（64 位十六进制）；不传则读环境变量 DOCSPACE_SYNC_KEY")
    parser.add_argument("--user", help="后台账号（admin/dept_admin）")
    parser.add_argument("--password", help="后台密码；不传则读环境变量 DOCSPACE_ADMIN_PASSWORD")
    parser.add_argument("--token", help="直接给 JWT，跳过登录")
    parser.add_argument("--dept", required=True, help="目标部门名称，如 共享区")
    parser.add_argument("--src", required=True, help="本地源目录")
    parser.add_argument("--dest-prefix", default="", help="部门内前缀目录，如 2026方案/")
    parser.add_argument("--watch", type=int, default=0, help="常驻：每 N 秒扫描一次（0=只跑一次）")
    parser.add_argument("--state", help="状态文件路径（默认 <src>/.docspace-sync/state.json）")
    parser.add_argument("--ext", help="只同步这些扩展名，逗号分隔，如 md,docx,pdf")
    parser.add_argument("--hash", action="store_true", help="用 sha256 判定内容变化（更准但更慢）")
    parser.add_argument("--full", action="store_true", help="忽略状态，全部重新上传")
    parser.add_argument("--dry-run", action="store_true", help="只打印将执行的动作")
    parser.add_argument("--delete-remote", action="store_true",
                        help="本地已删除的文件同步删远端（必须配 --dest-prefix）")
    parser.add_argument("--no-replace", action="store_true", help="内容有变化的文件只告警不替换")
    parser.add_argument("--timeout", type=int, default=300, help="单次请求超时秒数")
    parser.add_argument("--verbose", action="store_true", help="打印跳过的文件")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if not os.path.isdir(args.src):
        sys.exit("源目录不存在：%s" % args.src)

    sync_key = (args.sync_key or os.environ.get("DOCSPACE_SYNC_KEY") or "").strip()
    if sync_key:
        if len(sync_key) != 64 or any(c not in "0123456789abcdef" for c in sync_key):
            sys.exit("同步密钥格式不对：应为 64 位小写十六进制，从后台「同步密钥」复制")
        if args.delete_remote:
            sys.exit("密钥模式本身就是整库清空重传，--delete-remote 无意义，请去掉")
    else:
        if not args.token and not args.user:
            sys.exit("缺少同步密钥（--sync-key 或 DOCSPACE_SYNC_KEY），或改用 --user/--password")
        args.password = args.password or os.environ.get("DOCSPACE_ADMIN_PASSWORD")
        if not args.token and not args.password:
            sys.exit("缺少密码：用 --password 或环境变量 DOCSPACE_ADMIN_PASSWORD")

    prefix = args.dest_prefix
    if prefix and not prefix.endswith("/"):
        prefix += "/"
    if args.delete_remote and not prefix:
        sys.exit("拒绝执行：--delete-remote 会作用于整个部门，必须用 --dest-prefix 限定范围")

    args.ext_filter = set()
    if args.ext:
        args.ext_filter = {e.strip().lower().lstrip(".")
                           for e in args.ext.split(",") if e.strip()}

    state_path = args.state or os.path.join(args.src, STATE_DIR, "state.json")
    client = (
        SyncKeyClient(args.server, sync_key, args.timeout, SYNC_MAX_FILES, SYNC_MAX_BATCH_MB)
        if sync_key
        else Client(args.server, args.user, args.password, args.token, args.timeout)
    )
    mode = "同步密钥（清空重传）" if sync_key else "后台账号（逐条增量）"
    print("认证方式：%s" % mode)

    while True:
        print("[%s] 同步 %s → %s%s" % (time.strftime("%F %T"), args.src,
                                     args.dept, "/" + prefix.rstrip("/") if prefix else ""))
        state = load_state(state_path)
        try:
            if sync_key:
                stats, failed = run_sync_pass(args, client, prefix)
            else:
                stats, failed = run_pass(args, client, state, prefix)
        except ApiError as exc:
            print("同步中断：%s" % exc)
            stats, failed = {}, [(("-"), str(exc))]
        if not args.dry_run and stats and not sync_key:
            save_state(state_path, state)
        if stats:
            print("[%s] 新增 %d / 更新 %d / 跳过 %d / 删除 %d / 失败 %d" % (
                time.strftime("%F %T"), stats["new"], stats["upd"],
                stats["skip"], stats["del"], stats["fail"]))
        if failed:
            print("  失败明细：")
            for rel, err in failed:
                print("    - %s：%s" % (rel, err))
        if not args.watch:
            return 1 if (failed or not stats) else 0
        try:
            time.sleep(args.watch)
        except KeyboardInterrupt:
            print("\n已退出。")
            return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已退出。")
        sys.exit(0)
