"""本地目录 → 文档空间部门：增量同步（纯标准库，不装依赖、不连数据库）。

走管理后台 HTTP 接口（`/api/admin/login` + `/api/admin/upload`），因此脚本可以跑在
任意能访问管理后台的机器上：服务器本机、办公电脑都行，不依赖 MySQL/MinIO 连通性。

用法:
  python3 scripts/sync_folder.py \\
      --server http://114.219.56.37:54932 \\
      --user ry19 --password '后台密码' \\
      --dept 共享区 --src /home/TZagent/资料

  python3 scripts/sync_folder.py ... --watch 60          # 常驻，每 60 秒扫一次
  python3 scripts/sync_folder.py ... --dry-run           # 只打印不执行
  python3 scripts/sync_folder.py ... --dest-prefix 2026方案/   # 落到部门子目录

同步规则（部门内路径唯一，改内容必须换文档 id）:
  1. 远端没有该路径            → 上传（新增）
  2. 远端有、内容或修改时间变了 → 先删旧文档再上传（更新，doc_id 会变，QA/资产随旧文档消失）
  3. 远端有且未变              → 跳过
  4. 本地已删除的文件          → 只有 --delete-remote 时才删远端，且必须配 --dest-prefix

密码建议放环境变量 DOCSPACE_ADMIN_PASSWORD，避免留在 shell 历史里。
"""
import argparse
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


def build_parser():
    parser = argparse.ArgumentParser(
        description="把本地目录增量同步到文档空间某个部门（纯标准库，无需数据库）")
    parser.add_argument("--server", required=True, help="管理后台地址，如 http://1.2.3.4:54932")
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
    if not args.token and not args.user:
        sys.exit("缺少 --user/--password（或用 --token）")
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
    client = Client(args.server, args.user, args.password, args.token, args.timeout)

    while True:
        print("[%s] 同步 %s → %s%s" % (time.strftime("%F %T"), args.src,
                                     args.dept, "/" + prefix.rstrip("/") if prefix else ""))
        state = load_state(state_path)
        try:
            stats, failed = run_pass(args, client, state, prefix)
        except ApiError as exc:
            print("同步中断：%s" % exc)
            stats, failed = {}, [(("-"), str(exc))]
        if not args.dry_run and stats:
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
